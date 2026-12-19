from datetime import datetime, timedelta, timezone
from http import HTTPStatus
import json
import sqlite3
from threading import Event

import pytest

from test_chat_requests import app, csrf, sign_in, submit, wait_for_request
from homehub.rss_scheduler import refresh_feed_now


def instant(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


def article(app, key, first_seen, owner=2):
    scope = 'personal' if owner else 'household'
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute(
            'INSERT INTO rss_feeds(normalized_url,title,scope,owner_user_id,created_by) '
            'VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING',
            (f'https://example.com/{owner}', 'Source', scope, owner, owner or 1),
        )
        feed = db.execute('SELECT id FROM rss_feeds WHERE normalized_url=?',
                          (f'https://example.com/{owner}',)).fetchone()[0]
        db.execute(
            'INSERT INTO rss_articles(feed_id,article_key,title,url,summary,published,'
            'first_seen_at,content_bytes) VALUES(?,?,?,?,?,?,?,?)',
            (feed, str(key).zfill(64), f'Article {key}', f'https://example.com/entry/{key}',
             f'Cached excerpt {key}', '', first_seen.isoformat(), 100),
        )


def preferences(client, mode='since_last', **extra):
    return client.post('/chat/digest-settings', data={
        '_csrf': csrf(client), 'enabled': '1', 'time': '10:00', 'window': mode, **extra,
    })


def tick(app, now):
    app.extensions['homehub_rss_digest_tick'](now)
    assert app.extensions['homehub_chat_queue'].wait_idle(5)


@pytest.mark.parametrize('window', ['since_last', 'today'])
def test_digest_uses_local_time_and_owned_cached_articles(app, window, monkeypatch):
    monkeypatch.setattr('homehub.rss_digest.ZoneInfo', lambda _name: timezone(timedelta(hours=-5)))
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    calls = []

    def complete(provider, model, messages):
        assert model == 'rss-specialist'
        assert provider.think is False
        assert provider.options == {'num_predict': 480}
        assert [message['role'] for message in messages] == ['system', 'user']
        calls.append(messages[1]['content'])
        return 'Private digest text'

    monkeypatch.setattr('homehub.chat.OllamaProvider.complete', complete)
    app.config.pop('CHAT_COMPLETION')
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','America/Toronto')")
        db.execute("INSERT INTO app_settings VALUES('chat_rss_model','rss-specialist')")
        db.execute("INSERT INTO app_settings VALUES('chat_rss_think','0')")
        db.execute("INSERT INTO app_settings VALUES('chat_rss_num_predict','480')")
    article(app, 1, instant(13, 16))
    article(app, 2, instant(14, 6))
    article(app, 3, instant(14, 7), owner=3)
    article(app, 4, instant(14, 7), owner=None)
    article(app, 5, instant(14, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    admin = sign_in(app, 'admin', 'admin chat password')
    house = sign_in(app, 'house', 'house chat password')
    assert preferences(house).status_code == HTTPStatus.FORBIDDEN
    assert preferences(alice, time='24:15').status_code == HTTPStatus.BAD_REQUEST
    assert preferences(alice, window).status_code == HTTPStatus.FOUND
    tick(app, instant(14, 14, 59))
    assert not calls
    tick(app, instant(14, 15))
    tick(app, instant(14, 17))
    assert len(calls) == 1
    assert 'Cached excerpt 2' in calls[0]
    assert ('Cached excerpt 1' in calls[0]) == (window == 'since_last')
    assert all(f'Cached excerpt {key}' not in calls[0] for key in (3, 4, 5))
    page = alice.get('/chat').data
    assert b'Private digest text' in page and b'https://example.com/entry/2' in page
    assert b'Private digest text' not in bob.get('/chat').data
    assert b'Private digest text' not in admin.get('/chat/1').data
    tick(app, instant(15, 15))
    assert len(calls) == (2 if window == 'since_last' else 1)
    if window == 'since_last':
        assert 'Cached excerpt 5' in calls[1] and 'Cached excerpt 2' not in calls[1]


def test_one_interactive_request_waits_while_digests_run_sequentially(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    started, release = Event(), Event()
    calls = []

    def complete(_model, messages):
        payload = messages[-1]['content']
        calls.append(payload)
        if 'Cached excerpt 1' in payload:
            started.set()
            assert release.wait(5)
        return 'Answer'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
        db.execute("INSERT INTO chat_conversations(owner_user_id,created_at,updated_at) VALUES(2,'now','now')")
    article(app, 1, instant(14, 9))
    article(app, 2, instant(14, 9), owner=3)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert preferences(alice).status_code == HTTPStatus.FOUND
    assert preferences(bob).status_code == HTTPStatus.FOUND
    app.extensions['homehub_rss_digest_tick'](instant(14, 10))
    try:
        assert started.wait(5)
        accepted = submit(alice, 'Waiting question')
        assert accepted.status_code == HTTPStatus.ACCEPTED
        request_url = '/chat/requests/' + accepted.get_json()['request_id']
        waiting = alice.get(request_url).get_json()
        assert waiting['status'] == 'queued' and waiting['queue_position'] == 1
        assert waiting['waiting_for_digest'] is True
        full = alice.post('/chat/2/send', data={'_csrf': csrf(alice), 'prompt': 'Second question'},
                          headers={'X-Requested-With': 'XMLHttpRequest'})
        assert full.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert len(calls) == 1
    finally:
        release.set()
    wait_for_request(alice, accepted.get_json()['request_id'])
    assert 'Cached excerpt 2' in calls[1]
    assert calls[2:] == ['Waiting question']


def test_failed_digest_does_not_advance_its_cursor_or_stop_other_users(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    attempts = []

    def complete(_model, messages):
        payload = messages[-1]['content']
        attempts.append(payload)
        if 'Cached excerpt 1' in payload and len(attempts) == 1:
            raise ValueError('Provider unavailable')
        return 'Done'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
    article(app, 1, instant(14, 9))
    article(app, 2, instant(14, 9), owner=3)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert preferences(alice).status_code == HTTPStatus.FOUND
    assert preferences(bob).status_code == HTTPStatus.FOUND
    tick(app, instant(14, 10))
    tick(app, instant(14, 10, 5))
    assert len(attempts) == 2
    tick(app, instant(14, 10, 11))
    assert len(attempts) == 3 and 'Cached excerpt 1' in attempts[-1]
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT user_id FROM rss_digests ORDER BY user_id').fetchall() == [(2,), (3,)]


def test_full_incremental_digest_leaves_unprocessed_articles_for_next_run(app, monkeypatch):
    monkeypatch.setattr('homehub.rss_digest.MAX_ARTICLES', 2)
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    calls = []

    def complete(_model, messages):
        calls.append(messages[-1]['content'])
        return 'Done'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
    for key in range(1, 4):
        article(app, key, instant(14, 9))
    alice = sign_in(app, 'alice', 'alice chat password')
    preferences(alice)
    tick(app, instant(14, 10))
    tick(app, instant(15, 10))
    assert len(calls) == 2
    assert 'Cached excerpt 2' in calls[0] and 'Cached excerpt 3' not in calls[0]
    assert 'Cached excerpt 3' in calls[1] and 'Cached excerpt 2' not in calls[1]


def test_disabling_a_digest_during_generation_discards_the_result(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    started, release = Event(), Event()

    def complete(_model, _messages):
        started.set()
        assert release.wait(5)
        return 'Discarded digest'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
    article(app, 1, instant(14, 9))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert preferences(alice).status_code == HTTPStatus.FOUND
    app.extensions['homehub_rss_digest_tick'](instant(14, 10))
    try:
        assert started.wait(5)
        assert preferences(alice, enabled='0').status_code == HTTPStatus.FOUND
    finally:
        release.set()
    tick(app, instant(14, 11))
    assert b'Discarded digest' not in alice.get('/chat').data
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM rss_digests').fetchone() == (0,)


def test_digest_retention_uses_calendar_days_even_without_a_due_digest(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(19, 10)
    article(app, 1, instant(19, 9))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert preferences(alice, enabled='0').status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
        db.executemany(
            "INSERT INTO rss_digests VALUES(2,?,?,0,'model',?,0)",
            [(instant(day, 10).date().isoformat(), instant(day, 10).isoformat(),
              json.dumps([{'text': label, 'sources': []}]))
             for day, label in ((5, 'Outside fourteen'), (6, 'Fourteen-day boundary'),
                                (14, 'Outside five'), (15, 'Five-day boundary'), (19, 'Newest'))],
        )
    default_page = alice.get('/chat').data
    assert b'value="5" selected' in default_page
    assert b'Five-day boundary' in default_page and b'Outside five' not in default_page
    assert preferences(alice, enabled='0', retention_days='14').status_code == HTTPStatus.FOUND
    page = alice.get('/chat').data
    assert b'value="14" selected' in page
    assert b'Fourteen-day boundary' in page and b'Outside fourteen' not in page
    app.config['INFERENCE_ENABLED'] = False
    tick(app, instant(20, 10))
    with sqlite3.connect(app.config['DATABASE']) as db:
        dates = db.execute('SELECT local_date FROM rss_digests ORDER BY local_date').fetchall()
        assert dates == [('2026-12-14',), ('2026-12-15',), ('2026-12-19',)]


def test_latest_only_is_private_and_keeps_the_latest_summary_through_empty_runs(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    calls = []

    def complete(_model, messages):
        calls.append(messages[-1]['content'])
        return f'Summary {len(calls)}'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
    for key in (14, 15, 17):
        article(app, key, instant(key, 9))
    article(app, 1, instant(14, 9), owner=3)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert preferences(alice).status_code == HTTPStatus.FOUND
    assert preferences(bob).status_code == HTTPStatus.FOUND
    tick(app, instant(14, 10))
    tick(app, instant(15, 10))
    assert len(calls) == 3
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(15, 10)

    for invalid in ('-1', '15', '1.5', '', '9' * 5000):
        assert preferences(alice, retention_days=invalid).status_code == HTTPStatus.BAD_REQUEST
    assert preferences(alice, retention_days='0', _csrf='bad').status_code == HTTPStatus.BAD_REQUEST
    assert preferences(alice, retention_days='0', user_id='3').status_code == HTTPStatus.FOUND
    page = alice.get('/chat').data
    assert b'value="0" selected' in page
    assert b'Summary 3' in page and b'Summary 1' not in page
    assert b'Summary 2' in bob.get('/chat').data and b'Summary 3' not in bob.get('/chat').data
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT local_date FROM rss_digests WHERE user_id=2').fetchall() == [('2026-12-15',)]

    tick(app, instant(16, 10))
    assert len(calls) == 3 and b'Summary 3' in alice.get('/chat').data
    tick(app, instant(17, 10))
    assert len(calls) == 4
    assert 'Cached excerpt 17' in calls[-1] and 'Cached excerpt 15' not in calls[-1]
    page = alice.get('/chat').data
    assert b'Summary 4' in page and b'Summary 3' not in page


def test_expired_digest_does_not_reset_the_article_window(app):
    app.config['RSS_DIGEST_CLOCK'] = lambda: instant(13, 15)
    calls = []

    def complete(_model, messages):
        calls.append(messages[-1]['content'])
        return 'Summary'

    app.config['CHAT_COMPLETION'] = complete
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('weather_timezone','UTC')")
    article(app, 14, instant(14, 9))
    article(app, 20, instant(20, 9))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert preferences(alice).status_code == HTTPStatus.FOUND
    tick(app, instant(14, 10))
    tick(app, instant(20, 9))
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM rss_digests').fetchone() == (0,)
    tick(app, instant(20, 10))
    tick(app, instant(20, 11))
    assert len(calls) == 2
    assert 'Cached excerpt 20' in calls[-1] and 'Cached excerpt 14' not in calls[-1]


def test_first_seen_time_is_when_a_slow_fetch_reaches_storage(app, monkeypatch):
    moments = iter([instant(14, 9, 59), instant(14, 10, 1)])
    monkeypatch.setattr('homehub.rss_scheduler._utc', lambda _now: next(moments))
    article(app, 1, instant(14, 9))
    document = '<rss><channel><title>Feed</title><item><title>Late arrival</title></item></channel></rss>'
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.row_factory = sqlite3.Row
        result = refresh_feed_now(db, 1, fetcher=lambda url, **_: (document, url))
        assert result['status'] == 'refreshed'
        assert db.execute("SELECT first_seen_at FROM rss_articles WHERE title='Late arrival'").fetchone()[0] \
            == instant(14, 10, 1).isoformat()
