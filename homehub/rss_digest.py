"""Private daily digests from cached RSS data, using a tool-free model call."""

from datetime import datetime, time, timedelta, timezone
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .chat_tools import RSS_SUMMARY_ARTICLE_LIMIT, rss_summary_input


DEFAULT_TIME = '10:00'
DEFAULT_RETENTION_DAYS = 5
MAX_RETENTION_DAYS = 14
RETENTION_COLUMN = (f'INTEGER NOT NULL DEFAULT {DEFAULT_RETENTION_DAYS} '
                    f'CHECK(retention_days BETWEEN 0 AND {MAX_RETENTION_DAYS})')

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS rss_digest_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    enabled_since TEXT,
    local_time TEXT NOT NULL,
    window TEXT NOT NULL CHECK(window IN ('since_last','today')),
    revision TEXT NOT NULL,
    retention_days {RETENTION_COLUMN},
    last_run_date TEXT,
    last_cutoff TEXT,
    last_cutoff_id INTEGER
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

# Bound both model occupancy and persisted text. The incremental cursor
# lands on the last summarized article when this budget is reached.
MAX_ARTICLES = 20
MAX_SUMMARY_CHARS = 3000


def upgrade(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(rss_digest_settings)')}
    if 'retention_days' in columns:
        return
    db.execute(f'ALTER TABLE rss_digest_settings ADD COLUMN retention_days {RETENTION_COLUMN}')
    db.execute('ALTER TABLE rss_digest_settings ADD COLUMN last_run_date TEXT')
    db.execute('ALTER TABLE rss_digest_settings ADD COLUMN last_cutoff TEXT')
    db.execute('ALTER TABLE rss_digest_settings ADD COLUMN last_cutoff_id INTEGER')
    db.execute(
        'UPDATE rss_digest_settings AS s SET (last_run_date,last_cutoff,last_cutoff_id) = '
        '(SELECT local_date,cutoff,cutoff_id FROM rss_digests WHERE user_id=s.user_id '
        'ORDER BY local_date DESC LIMIT 1)'
    )


def utc_stamp(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec='seconds')


def has_private_feeds(db, user_id):
    return db.execute(
        "SELECT 1 FROM rss_feeds WHERE scope='personal' AND owner_user_id=? LIMIT 1",
        (user_id,),
    ).fetchone() is not None


def local_datetime(instant, timezone_name):
    if timezone_name == 'UTC':
        return instant.astimezone(timezone.utc)
    if timezone_name:
        try:
            return instant.astimezone(ZoneInfo(timezone_name))
        except (ValueError, ZoneInfoNotFoundError):
            pass
    # Keep host-local time naive so midnight uses the OS offset for that hour.
    return instant.astimezone().replace(tzinfo=None)


def due_schedules(db, local):
    day = local.date().isoformat()
    # In the host-local fallback, ask the OS for midnight's offset (it may
    # differ from the current offset on a DST transition day).
    midnight = datetime.combine(local.date(), time.min, local.tzinfo)
    rows = db.execute(
        'SELECT s.* FROM rss_digest_settings s JOIN users u ON u.id=s.user_id '
        "WHERE s.enabled_since IS NOT NULL AND s.local_time<=? AND u.active=1 "
        "AND u.account_kind='person' AND EXISTS (SELECT 1 FROM rss_feeds f "
        "WHERE f.scope='personal' AND f.owner_user_id=s.user_id) "
        "AND COALESCE(s.last_run_date,'')<? ORDER BY s.local_time,s.user_id",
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


def digest_window(schedule):
    if schedule['window'] == 'today':
        return schedule['midnight'], 0
    if schedule['last_cutoff'] and schedule['last_cutoff'] >= schedule['enabled_since']:
        return schedule['last_cutoff'], schedule['last_cutoff_id']
    return schedule['enabled_since'], 0


def history(db, user_id, day, retention_days):
    if retention_days == 0:
        return db.execute(
            "SELECT * FROM rss_digests WHERE user_id=? AND sections<>'[]' "
            'ORDER BY local_date DESC LIMIT 1', (user_id,),
        )
    oldest = day - timedelta(days=retention_days - 1)
    return db.execute(
        'SELECT * FROM rss_digests WHERE user_id=? AND local_date>=? ORDER BY local_date DESC',
        (user_id, oldest.isoformat()),
    )


def prune_history(db, day, user_id=None):
    db.execute(
        """
        DELETE FROM rss_digests AS d
        WHERE (:user_id IS NULL OR d.user_id=:user_id)
        AND EXISTS (
            SELECT 1 FROM rss_digest_settings s WHERE s.user_id=d.user_id AND (
                (s.retention_days>0 AND d.local_date<date(:day, printf('%d days', 1-s.retention_days)))
                OR (s.retention_days=0 AND (
                    d.sections='[]' OR d.local_date<(
                        SELECT MAX(local_date) FROM rss_digests
                        WHERE user_id=d.user_id AND sections<>'[]'
                    )
                ))
            )
        )
        """,
        {'day': day, 'user_id': user_id},
    )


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
    user_id = schedule['user_id']
    day = schedule['local_date']
    has_more = len(articles) > MAX_ARTICLES
    checkpoint = (cutoff, 0)
    if has_more and schedule['window'] == 'since_last':
        tail = articles[MAX_ARTICLES - 1]
        checkpoint = (tail['first_seen_at'], tail['id'])
    if sections or schedule['retention_days'] > 0:
        db.execute(
            'INSERT INTO rss_digests(user_id,local_date,cutoff,cutoff_id,model,sections,has_more) '
            'VALUES(?,?,?,?,?,?,?)',
            (user_id, day, *checkpoint, model, json.dumps(sections), int(has_more)),
        )
    db.execute(
        'UPDATE rss_digest_settings SET last_run_date=?,last_cutoff=?,last_cutoff_id=? WHERE user_id=?',
        (day, *checkpoint, user_id),
    )
    prune_history(db, day, user_id)
