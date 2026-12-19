from http import HTTPStatus
from html.parser import HTMLParser
import re
import sqlite3
import time

import pytest

from homehub.app import PH, create_app


@pytest.fixture
def app(tmp_path):
    app = create_app({'TESTING': True, 'SECRET_KEY': 'test-secret',
                      'DATABASE': str(tmp_path / 'hub.sqlite3')})
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('INSERT INTO users(username,display_name,password_hash,role) VALUES(?,?,?,?)',
                   ('alex', 'Alex', PH.hash('correct horse battery'), 'admin'))
        db.execute('INSERT INTO users(username,display_name,password_hash,role) VALUES(?,?,?,?)',
                   ('sam', 'Sam', PH.hash('another long password'), 'user'))
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session['csrf_token']


def sign_in(client, username='alex', password='correct horse battery'):
    client.get('/login')
    return client.post('/login', data={'username': username, 'password': password,
                                       '_csrf': csrf(client)})


def post(client, path, **data):
    return client.post(path, data={**data, '_csrf': csrf(client)})


def db_rows(app, query, parameters=()):
    with sqlite3.connect(app.config['DATABASE']) as db:
        return db.execute(query, parameters).fetchall()


def test_account_buttons_keep_complete_browser_handlers(app):
    class ButtonParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.handlers = []

        def handle_starttag(self, tag, attrs):
            if tag == 'button':
                self.handlers.append(dict(attrs).get('onclick'))

    admin = app.test_client()
    sign_in(admin)
    parser = ButtonParser()
    parser.feed(admin.get('/admin/accounts').data.decode())

    assert 'openReset(2, "sam")' in parser.handlers
    assert any(handler and handler.startswith('openRemove(2, "sam", ') and
               handler.endswith(')') for handler in parser.handlers)


def test_accounts_are_admin_only(app):
    client = app.test_client()
    assert client.get('/admin/accounts').status_code == HTTPStatus.FOUND
    assert sign_in(client, 'sam', 'another long password').status_code == HTTPStatus.FOUND
    assert client.get('/admin/accounts').status_code == HTTPStatus.FORBIDDEN
    assert post(client, '/admin/accounts', username='new', display_name='New').status_code == HTTPStatus.FORBIDDEN


def test_admin_can_reorder_feature_tabs_without_moving_home_or_admin(app):
    admin = app.test_client()
    sign_in(admin)
    response = admin.get('/admin/accounts')
    assert b'Feature tab order' in response.data
    assert b'href="/sticky-notes"' in admin.get('/').data

    order_form = response.data.split(b'id="tab-order-section"', 1)[1].split(b'</form>', 1)[0]
    order = re.findall(rb'name="feature_order" value="([^"]+)"', order_form)
    assert [tab.decode() for tab in order] == [
        'lists', 'flyers', 'recipes', 'calendar', 'documents', 'wizard', 'weather', 'rss', 'games', 'chat', 'sticky_notes',
        'contacts',
    ]
    changed = post(admin, '/admin/tab-order', feature_order=order, move='documents:up')
    assert changed.status_code == HTTPStatus.FOUND
    nav = admin.get('/').data.decode().split('<nav class="site-nav"', 1)[1].split('</nav>', 1)[0]
    assert nav.index('href="/documents"') < nav.index('href="/calendar"')
    assert nav.index('>Home</a>') < nav.index('href="/games"')
    assert nav.index('href="/sticky-notes"') < nav.index('>Admin</a>')


def test_tab_order_preserves_previously_saved_relative_order(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('INSERT INTO app_settings(key,value) VALUES(?,?)',
                   ('feature_tab_order', '["games","sticky_notes","chat","rss","weather"]'))
    admin = app.test_client()
    sign_in(admin)
    page = admin.get('/admin/accounts').data
    tabs = re.findall(rb'data-order-tab="([^"]+)"', page)
    assert tabs == [
        b'lists', b'flyers', b'recipes', b'calendar', b'documents', b'wizard',
        b'games', b'sticky_notes', b'chat', b'rss', b'weather', b'contacts',
    ]


def test_shared_shell_has_collapsible_navigation_and_breadcrumb(app):
    client = app.test_client()
    sign_in(client)
    page = client.get('/recipes').data
    assert b'aria-controls="site-menu"' in page
    assert b'aria-label="Breadcrumb"' not in page
    assert b'aria-current="page">Recipes</a>' in page
    nested = client.get('/events/new').data
    assert b'aria-label="Breadcrumb"' in nested
    assert b'>Home Hub</a>' in nested
    assert b'>Calendar</a>' in nested
    assert b'app-shell.js' in page


@pytest.mark.parametrize(('username', 'chat_enabled', 'expected'), [
    ('alex', True, [b'/chat', b'/games', b'/calendar']),
    ('alex', False, [b'/games', b'/calendar', b'/lists']),
    ('display', True, [b'/games', b'/calendar', b'/lists']),
])
def test_quick_navigation_prefers_first_visible_tabs_in_configured_order(
        app, username, chat_enabled, expected):
    app.config['INFERENCE_ENABLED'] = chat_enabled
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO users(username,display_name,password_hash,role,account_kind) "
                   "VALUES('display','Display',?,'user','house')", (PH.hash('correct horse battery'),))
        db.executemany('INSERT OR REPLACE INTO app_settings(key,value) VALUES(?,?)', [
            ('feature_tab_order', '["chat","games","calendar","lists","flyers","recipes",'
                                  '"documents","weather","rss","sticky_notes","contacts"]'),
            ('chat_enabled', '1'),
        ])
    client = app.test_client()
    sign_in(client, username)
    page = client.get('/calendar').data
    quick = page.split(b'aria-label="Quick navigation"', 1)[1].split(b'</nav>', 1)[0]
    assert re.findall(rb'href="([^"]+)"', quick) == expected
    assert b'href="/calendar" aria-current="page"' in quick
    main = page.split(b'aria-label="Main navigation"', 1)[1].split(b'</nav>', 1)[0]
    assert (b'href="/admin/accounts"' in main) == (username == 'alex')
    assert (b'href="/chat"' in main) == (chat_enabled and username != 'display')


def test_admin_settings_index_groups_tasks_and_preserves_section_links(app):
    client = app.test_client()
    sign_in(client)
    page = client.get('/admin/accounts').data
    index = page.split(b'aria-label="Admin settings"', 1)[1].split(b'</nav>', 1)[0]
    groups = re.findall(rb'<h2>([^<]+)</h2>(.*?)</ul>', index, re.S)
    assert [(heading, re.findall(rb'href="#([^"]+)"', links)) for heading, links in groups] == [
        (b'People &amp; access', [b'accounts-section', b'access-section', b'house-wide-section']),
        (b'Features', [b'tab-order-section', b'calendar-limits-section', b'calendar-retention-section',
                       b'weather-settings-section', b'rss-settings-section', b'llm-settings-section', b'chat-settings-section',
                       b'wizard-settings-section']),
        (b'System &amp; data', [b'system-status-settings-section', b'backup-restore-section']),
    ]
    for _, links in groups:
        for target in re.findall(rb'href="#([^"]+)"', links):
            assert b'id="' + target + b'"' in page


def test_shared_shell_marks_user_scope_for_card_layout(app):
    client = app.test_client()
    sign_in(client)
    page = client.get('/').data
    main_tag = page.split(b'<main ', 1)[1].split(b'>', 1)[0]
    assert b'data-user-id="1"' in main_tag
    shell = client.get('/static/app-shell.js').data
    assert b'homehub-card-layout:${main.dataset.userId}:${location.pathname}' in shell
    assert b'layout.__orders' in shell


def test_calendar_tab_does_not_mark_home_active(app):
    client = app.test_client()
    sign_in(client)
    page = client.get('/calendar').data
    assert b'href="/" aria-current="page"' not in page
    assert b'href="/calendar" aria-current="page"' in page


def test_feature_tab_order_rejects_invalid_order_and_non_admins(app):
    admin = app.test_client()
    sign_in(admin)
    invalid = post(admin, '/admin/tab-order',
                   feature_order=['weather', 'rss', 'games', 'chat', 'chat'],
                   move='games:up')
    assert invalid.status_code == HTTPStatus.BAD_REQUEST

    member = app.test_client()
    sign_in(member, 'sam', 'another long password')
    assert post(member, '/admin/tab-order', feature_order=[], move='games:up').status_code == HTTPStatus.FORBIDDEN


def test_create_and_force_password_change(app):
    admin = app.test_client()
    sign_in(admin)
    response = post(admin, '/admin/accounts', username='morgan', display_name='Morgan', role='user')
    assert response.status_code == HTTPStatus.OK
    assert response.headers['Cache-Control'] == 'no-store'
    assert b'Temporary password' in response.data
    password = re.search(rb'<code>([^<]+)</code>', response.data).group(1).decode()
    assert db_rows(app, 'SELECT must_change_password FROM users WHERE username=?', ('morgan',)) == [(1,)]
    member = app.test_client()
    assert sign_in(member, 'morgan', password).headers['Location'].endswith('/account/password')
    assert member.get('/').headers['Location'].endswith('/account/password')
    changed = post(member, '/account/password', current_password=password,
                   new_password='a replacement password', confirm_password='a replacement password')
    assert changed.status_code == HTTPStatus.FOUND
    assert sign_in(member, 'morgan', 'a replacement password').headers['Location'].endswith('/')


def test_reset_revokes_sessions(app):
    member = app.test_client()
    sign_in(member, 'sam', 'another long password')
    admin = app.test_client()
    sign_in(admin)
    user_id = db_rows(app, 'SELECT id FROM users WHERE username=?', ('sam',))[0][0]
    response = post(admin, f'/admin/accounts/{user_id}/reset-password')
    assert response.status_code == HTTPStatus.OK
    assert member.get('/').status_code == HTTPStatus.FOUND
    assert db_rows(app, 'SELECT must_change_password FROM users WHERE id=?', (user_id,)) == [(1,)]


def test_reset_forces_house_wide_account_to_change_password(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('INSERT INTO users(username,display_name,password_hash,role,account_kind) '
                   'VALUES(?,?,?,?,?)',
                   ('house', 'House-wide', PH.hash('old house password'), 'user', 'house'))
        house_id = db.execute("SELECT id FROM users WHERE username='house'").fetchone()[0]

    admin = app.test_client()
    sign_in(admin)
    response = post(admin, f'/admin/accounts/{house_id}/reset-password')
    assert response.status_code == HTTPStatus.OK
    temporary = re.search(rb'<code>([^<]+)</code>', response.data).group(1).decode()
    assert b'asked to choose a new password' in response.data

    house = app.test_client()
    assert sign_in(house, 'house', temporary).headers['Location'].endswith('/account/password')
    assert house.get('/').headers['Location'].endswith('/account/password')


@pytest.mark.parametrize('choice', ['transfer', 'delete'])
def test_removal_handles_owned_content(app, choice):
    with sqlite3.connect(app.config['DATABASE']) as db:
        sam = db.execute("SELECT id FROM users WHERE username='sam'").fetchone()[0]
        alex = db.execute("SELECT id FROM users WHERE username='alex'").fetchone()[0]
        db.execute('INSERT INTO shopping_items(text,created_by) VALUES(?,?)', ('Milk', sam))
        db.execute('INSERT INTO recipes(title,created_by) VALUES(?,?)', ('Soup', sam))
        db.execute('INSERT INTO events(title,event_date,created_by) VALUES(?,?,?)',
                   ('Dinner', '2026-10-21', sam))
    client = app.test_client()
    sign_in(client)
    assert post(client, f'/admin/accounts/{sam}/delete', content_choice=choice,
                transfer_to=alex, confirm_username='wrong').status_code == HTTPStatus.BAD_REQUEST
    response = post(client, f'/admin/accounts/{sam}/delete', content_choice=choice,
                    transfer_to=alex, confirm_username='sam')
    assert response.status_code == HTTPStatus.FOUND
    assert not db_rows(app, 'SELECT id FROM users WHERE id=?', (sam,))
    for table in ('shopping_items', 'recipes', 'events'):
        rows = db_rows(app, f'SELECT created_by FROM {table}')
        assert rows == ([(alex,)] if choice == 'transfer' else [])


def test_account_transfer_preserves_shared_household_content(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        sam = db.execute("SELECT id FROM users WHERE username='sam'").fetchone()[0]
        alex = db.execute("SELECT id FROM users WHERE username='alex'").fetchone()[0]
        db.execute('INSERT INTO contacts(owner_user_id,name,visibility) VALUES(?,?,?)',
                   (sam, 'Family doctor', 'shared'))
        db.execute('INSERT INTO sticky_notes(author_user_id,text,color,everyone,created_at) '
                   'VALUES(?,?,?,?,?)', (sam, 'Pick up keys', 'yellow', 1, '2026-10-28'))
        db.execute('INSERT INTO chores(weekday,text,created_by,assignee_id,assigned_everyone) '
                   'VALUES(?,?,?,?,?)', (1, 'Water plants', sam, sam, 0))
        db.execute('INSERT INTO rss_feeds(normalized_url,title,scope,created_by) '
                   'VALUES(?,?,?,?)', ('https://house.example/feed', 'House news', 'household', sam))
        db.execute('INSERT INTO household_lists(kind,title,visibility,created_by) '
                   'VALUES(?,?,?,?)', ('todo', 'Private chores', 'private', sam))

    client = app.test_client()
    sign_in(client)
    response = post(client, f'/admin/accounts/{sam}/delete', content_choice='transfer',
                    transfer_to=alex, confirm_username='sam')

    assert response.status_code == HTTPStatus.FOUND
    assert db_rows(app, 'SELECT owner_user_id,name FROM contacts') == [(alex, 'Family doctor')]
    assert db_rows(app, 'SELECT author_user_id,text FROM sticky_notes') == [(alex, 'Pick up keys')]
    assert db_rows(app, 'SELECT created_by,assignee_id,text FROM chores') == [
        (alex, alex, 'Water plants')]
    assert db_rows(app, 'SELECT created_by,title FROM rss_feeds') == [(alex, 'House news')]
    assert db_rows(app, 'SELECT created_by,title FROM household_lists WHERE title=?',
                   ('Private chores',)) == [(alex, 'Private chores')]


def test_account_deletion_removes_owned_chores_and_lists(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        sam = db.execute("SELECT id FROM users WHERE username='sam'").fetchone()[0]
        db.execute('INSERT INTO chores(weekday,text,created_by,assignee_id,assigned_everyone) '
                   'VALUES(?,?,?,?,?)', (1, 'Water plants', sam, sam, 0))
        db.execute('INSERT INTO household_lists(kind,title,visibility,created_by) '
                   'VALUES(?,?,?,?)', ('todo', 'Sam list', 'private', sam))

    client = app.test_client()
    sign_in(client)
    response = post(client, f'/admin/accounts/{sam}/delete', content_choice='delete',
                    confirm_username='sam')

    assert response.status_code == HTTPStatus.FOUND
    assert db_rows(app, 'SELECT text FROM chores WHERE text=?', ('Water plants',)) == []
    assert db_rows(app, 'SELECT title FROM household_lists WHERE title=?', ('Sam list',)) == []


def test_house_account_is_read_only(app):
    admin = app.test_client()
    sign_in(admin)
    response = post(admin, '/admin/accounts', username='house', display_name='House-wide',
                    role='user', account_kind='house')
    password = re.search(rb'<code>([^<]+)</code>', response.data).group(1).decode()
    house = app.test_client()
    sign_in(house, 'house', password)
    assert house.get('/').status_code == HTTPStatus.OK
    assert post(house, '/shopping', text='No').status_code == HTTPStatus.FORBIDDEN


def test_removal_requires_valid_transfer_and_keeps_admin(app):
    client = app.test_client()
    sign_in(client)
    alex = db_rows(app, 'SELECT id FROM users WHERE username=?', ('alex',))[0][0]
    sam = db_rows(app, 'SELECT id FROM users WHERE username=?', ('sam',))[0][0]
    assert post(client, f'/admin/accounts/{sam}/delete', content_choice='transfer',
                transfer_to=sam, confirm_username='sam').status_code == HTTPStatus.BAD_REQUEST
    assert post(client, f'/admin/accounts/{alex}/delete', content_choice='delete',
                confirm_username='alex').status_code == HTTPStatus.BAD_REQUEST
    assert db_rows(app, 'SELECT COUNT(*) FROM users WHERE role=?', ('admin',)) == [(1,)]


def test_session_expiry_and_settings(app):
    client = app.test_client()
    sign_in(client)
    assert post(client, '/admin/session-settings', idle_hours='0', absolute_days='7').status_code == HTTPStatus.BAD_REQUEST
    saved = post(client, '/admin/session-settings', idle_hours='2', absolute_days='3')
    assert saved.status_code == HTTPStatus.FOUND
    assert saved.headers['Location'].endswith('/admin/accounts#access-section')
    with client.session_transaction() as session:
        session['last_seen'] = int(time.time()) - 3 * 3600
    assert client.get('/admin/accounts').status_code == HTTPStatus.FOUND


def test_login_rate_limit_is_persisted_hashed_and_expires(app, monkeypatch):
    now = [1_800_000_000]
    monkeypatch.setattr('homehub.app.time.time', lambda: now[0])
    client = app.test_client()
    client.get('/login')
    for _ in range(5):
        response = post(client, '/login', username='alex', password='wrong')
        assert response.status_code == HTTPStatus.OK
    blocked = post(client, '/login', username='alex', password='correct horse battery')
    assert blocked.status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert b'Too many sign-in attempts' in blocked.data
    rows = db_rows(app, 'SELECT username_key,address_key FROM login_failures')
    assert len(rows) == 5
    assert rows[0][0] != 'alex'
    assert rows[0][1] != '127.0.0.1'

    now[0] += 15 * 60 + 1
    recovered = post(client, '/login', username='alex', password='correct horse battery')
    assert recovered.status_code == HTTPStatus.FOUND
    assert recovered.headers['Location'].endswith('/')
    assert db_rows(app, 'SELECT COUNT(*) FROM login_failures') == [(0,)]


def test_login_rate_limit_caps_failures_from_one_address(app):
    client = app.test_client()
    client.get('/login')
    for attempt in range(30):
        response = post(client, '/login', username=f'unknown{attempt}', password='wrong')
        assert response.status_code == HTTPStatus.OK
    blocked = post(client, '/login', username='sam', password='another long password')
    assert blocked.status_code == HTTPStatus.TOO_MANY_REQUESTS


def test_login_rate_limit_uses_forwarded_client_address_behind_loopback_proxy(app):
    addresses = ('192.0.2.10', '192.0.2.11')
    for address in addresses:
        client = app.test_client()
        client.get('/login')
        client.post('/login', data={
            'username': 'unknown', 'password': 'incorrect', '_csrf': csrf(client),
        }, environ_base={'REMOTE_ADDR': '127.0.0.1'},
           headers={'X-Forwarded-For': address})

    keys = {row[0] for row in db_rows(
        app, 'SELECT DISTINCT address_key FROM login_failures')}
    assert len(keys) == len(addresses)


def test_migrates_existing_user_table(tmp_path):
    path = tmp_path / 'old.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, "
                   "role TEXT, active INTEGER DEFAULT 1, session_version INTEGER DEFAULT 0)")
        db.execute("INSERT INTO users(username,password_hash,role) VALUES(?,?,?)",
                   ('legacy', PH.hash('long legacy password'), 'admin'))
    create_app({'TESTING': True, 'SECRET_KEY': 'test-secret', 'DATABASE': str(path)})
    assert db_rows(type('Config', (), {'config': {'DATABASE': str(path)}}),
                   'SELECT display_name,must_change_password,account_kind FROM users') == [
                       ('legacy', 0, 'person')]
