"""Sticky-note chains. The original note is the sole source of audience permissions."""

from .constants import STICKY_NOTE_REPLY_MAXIMUM


ACTIVE_STACKS = """
WITH RECURSIVE active_notes(id, root_id, depth) AS (
    SELECT id, id, 0 FROM sticky_notes
    WHERE parent_note_id IS NULL AND (expires_at IS NULL OR expires_at > :now)
    UNION ALL
    SELECT child.id, parent.root_id, parent.depth + 1
    FROM active_notes AS parent JOIN sticky_notes AS child ON child.parent_note_id = parent.id
    WHERE child.expires_at IS NULL OR child.expires_at > :now
)
"""


def upgrade(db):
    if 'parent_note_id' not in {column[1] for column in db.execute('PRAGMA table_info(sticky_notes)')}:
        db.execute('ALTER TABLE sticky_notes ADD COLUMN '
                   'parent_note_id INTEGER REFERENCES sticky_notes(id) ON DELETE CASCADE')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS sticky_notes_one_reply ON sticky_notes(parent_note_id)')


def visible_stacks(db, user_id, now):
    rows = db.execute(ACTIVE_STACKS + """
        SELECT note.*, active_notes.root_id, active_notes.depth, users.display_name AS author_name,
               CASE WHEN root.everyone = 1 THEN 'Everyone'
                    WHEN EXISTS (SELECT 1 FROM sticky_note_recipients
                                 WHERE note_id = root.id AND user_id <> root.author_user_id)
                    THEN 'Selected people' ELSE 'Only me' END AS recipient_scope
        FROM active_notes
        JOIN sticky_notes AS note ON note.id = active_notes.id
        JOIN sticky_notes AS root ON root.id = active_notes.root_id
        JOIN users ON users.id = note.author_user_id
        WHERE root.author_user_id = :user_id OR root.everyone = 1 OR EXISTS (
            SELECT 1 FROM sticky_note_recipients WHERE note_id = root.id AND user_id = :user_id
        )
        ORDER BY root.created_at DESC, root.id DESC, active_notes.depth
    """, {'user_id': user_id, 'now': now})
    stacks = {}
    for row in rows:
        stacks.setdefault(row['root_id'], []).append(row)
    return stacks


def stack_containing(stacks, note_id):
    for stack in stacks.values():
        for note in stack:
            if note['id'] == note_id:
                return stack, note
    return None, None


def active_count(db, user_id, now):
    return db.execute(ACTIVE_STACKS + """
        SELECT count(*) FROM sticky_notes AS note JOIN active_notes USING (id)
        WHERE note.author_user_id = :user_id
    """, {'user_id': user_id, 'now': now}).fetchone()[0]
