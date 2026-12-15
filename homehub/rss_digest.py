"""Private daily digests from cached RSS data, using a tool-free model call."""

from datetime import datetime, time, timezone
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .chat_tools import RSS_SUMMARY_ARTICLE_LIMIT, rss_summary_input


SCHEMA = """
CREATE TABLE IF NOT EXISTS rss_digest_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    enabled_since TEXT,
    local_time TEXT NOT NULL,
    window TEXT NOT NULL CHECK(window IN ('since_last','today')),
    revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rss_digests (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    local_date TEXT NOT NULL,
    cutoff TEXT NOT NULL,
    cutoff_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    sections TEXT NOT NULL,
    has_more INTEGER NOT NULL,
    PRIMARY KEY(user_id, local_date)
);
"""

DEFAULT_TIME = '10:00'
DEFAULT_WINDOW = 'since_last'
# Bound both model occupancy and persisted text. The incremental cursor
# lands on the last summarized article when this budget is reached.
MAX_ARTICLES = 20
MAX_SUMMARY_CHARS = 3000
RETENTION_DAYS = 7


def utc_stamp(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec='seconds')


def has_private_feeds(db, user_id):
    return db.execute(
        "SELECT 1 FROM rss_feeds WHERE scope='personal' AND owner_user_id=? LIMIT 1",
        (user_id,),
    ).fetchone() is not None


def due_schedules(db, instant, timezone_name):
    local = instant.astimezone()
    if timezone_name == 'UTC':
        local = instant.astimezone(timezone.utc)
    elif timezone_name:
        try:
            local = instant.astimezone(ZoneInfo(timezone_name))
        except (ValueError, ZoneInfoNotFoundError):
            timezone_name = ''
    day = local.date().isoformat()
    # In the host-local fallback, ask the OS for midnight's offset (it may
    # differ from the current offset on a DST transition day).
    midnight = datetime.combine(local.date(), time.min,
                                local.tzinfo if timezone_name else None)
    rows = db.execute(
        'SELECT s.* FROM rss_digest_settings s JOIN users u ON u.id=s.user_id '
        "WHERE s.enabled_since IS NOT NULL AND s.local_time<=? AND u.active=1 "
        "AND u.account_kind='person' AND EXISTS (SELECT 1 FROM rss_feeds f "
        "WHERE f.scope='personal' AND f.owner_user_id=s.user_id) "
        'AND NOT EXISTS (SELECT 1 FROM rss_digests d WHERE d.user_id=s.user_id '
        'AND d.local_date=?) ORDER BY s.local_time,s.user_id',
        (local.strftime('%H:%M'), day),
    )
    return [dict(row, local_date=day, midnight=utc_stamp(midnight)) for row in rows]


def private_articles(db, user_id, lower, lower_id, upper):
    return db.execute(
        'SELECT a.id,a.title,a.url,a.summary,a.first_seen_at,a.article_key FROM rss_articles a '
        'JOIN rss_feeds f ON f.id=a.feed_id LEFT JOIN rss_article_states s '
        'ON s.article_id=a.id AND s.user_id=? '
        "WHERE f.scope='personal' AND f.owner_user_id=? AND s.deleted_at IS NULL "
        'AND (a.first_seen_at,a.id)>(?,?) AND a.first_seen_at<? '
        'ORDER BY a.first_seen_at,a.id LIMIT ?',
        (user_id, user_id, lower, lower_id, upper, MAX_ARTICLES + 1),
    ).fetchall()


def digest_window(db, schedule):
    if schedule['window'] == 'today':
        return schedule['midnight'], 0
    last = db.execute(
        'SELECT cutoff,cutoff_id FROM rss_digests WHERE user_id=? AND cutoff>=? '
        'ORDER BY local_date DESC LIMIT 1',
        (schedule['user_id'], schedule['enabled_since']),
    ).fetchone()
    return tuple(last) if last else (schedule['enabled_since'], 0)


def summarize_articles(articles, complete):
    sections = []
    for start in range(0, len(articles), RSS_SUMMARY_ARTICLE_LIMIT):
        sources, messages = rss_summary_input(articles[start:start + RSS_SUMMARY_ARTICLE_LIMIT])
        answer = complete(messages)
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError('The model returned an empty digest.')
        sections.append({'sources': sources, 'text': answer.strip()[:MAX_SUMMARY_CHARS]})
    return sections


def save_digest(db, schedule, articles, sections, model, cutoff):
    has_more = len(articles) > MAX_ARTICLES
    checkpoint = (cutoff, 0)
    if has_more and schedule['window'] == 'since_last':
        tail = articles[MAX_ARTICLES - 1]
        checkpoint = (tail['first_seen_at'], tail['id'])
    db.execute(
        'INSERT INTO rss_digests(user_id,local_date,cutoff,cutoff_id,model,sections,has_more) '
        'VALUES(?,?,?,?,?,?,?)',
        (schedule['user_id'], schedule['local_date'], *checkpoint, model,
         json.dumps(sections), int(has_more)),
    )
    db.execute(
        'DELETE FROM rss_digests WHERE user_id=? AND local_date NOT IN '
        '(SELECT local_date FROM rss_digests WHERE user_id=? ORDER BY local_date DESC LIMIT ?)',
        (schedule['user_id'], schedule['user_id'], RETENTION_DAYS),
    )
