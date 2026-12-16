"""Bounded document storage and scoped, optional text indexing."""

from pathlib import PurePath
import json
import re
import subprocess
import sys

from werkzeug.utils import secure_filename


FILE_LIMIT = 8 * 1024 * 1024
USER_LIMIT = 64 * 1024 * 1024
VAULT_LIMIT = 256 * 1024 * 1024
INDEX_LIMIT = 64 * 1024
CHAT_TOOL = 'search_document_vault'
SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_documents (
    id INTEGER PRIMARY KEY,
    revision TEXT NOT NULL UNIQUE,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('private','shared')),
    media_type TEXT NOT NULL CHECK(media_type IN ('application/pdf','text/plain')),
    size INTEGER NOT NULL,
    content BLOB NOT NULL,
    indexed_text TEXT,
    chat_enabled INTEGER NOT NULL DEFAULT 0 CHECK(chat_enabled IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS vault_owner ON vault_documents(owner_id,id);
CREATE TABLE IF NOT EXISTS vault_passages (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES vault_documents(id) ON DELETE CASCADE,
    page INTEGER,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS vault_passages_document ON vault_passages(document_id);
CREATE VIRTUAL TABLE IF NOT EXISTS vault_passage_search USING fts5(
    text, content='vault_passages', content_rowid='id'
);
"""


class VaultError(ValueError):
    """An upload or indexing request falls outside the vault's limits."""


class VaultFull(VaultError):
    """A document would exceed the account or installation quota."""


def validate_upload(upload):
    name = secure_filename(upload.filename or '')
    suffix = PurePath(name).suffix.lower()
    if not name or len(name) > 160 or suffix not in ('.txt', '.pdf'):
        raise VaultError('Choose a PDF or UTF-8 text file with a short name.')
    content = upload.stream.read(FILE_LIMIT + 1)
    if not 0 < len(content) <= FILE_LIMIT:
        raise VaultError('The document must be between 1 byte and 8 MiB.')
    if suffix == '.pdf':
        if not re.match(rb'%PDF-[12]\.[0-9](?:\r|\n)', content):
            raise VaultError('The file does not have a PDF header.')
        return name, 'application/pdf', content
    try:
        content.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise VaultError('Text documents must use UTF-8.') from exc
    if b'\x00' in content:
        raise VaultError('Text documents cannot contain NUL bytes.')
    return name, 'text/plain', content


def options(form, media_type, content):
    visibility = form.get('visibility', 'private')
    indexed = form.get('index') == '1'
    chat_enabled = form.get('chat') == '1'
    if visibility not in ('private', 'shared'):
        raise VaultError('Choose who can access the document.')
    if chat_enabled and (not indexed or media_type != 'text/plain'):
        raise VaultError('Chat access requires an indexed UTF-8 text file.')
    text = None
    if indexed and media_type == 'text/plain':
        text = content[:INDEX_LIMIT].decode('utf-8-sig', errors='ignore')
    return visibility, text, int(chat_enabled), indexed and media_type == 'application/pdf'


def add_passages(db, document_id, pages):
    for page, text in pages:
        words = text.split()
        for start in range(0, len(words), 100):
            db.execute('INSERT INTO vault_passages(document_id,page,text) VALUES(?,?,?)',
                       (document_id, page, ' '.join(words[start:start + 120])))


def upgrade_passages(db):
    db.execute("ALTER TABLE vault_documents ADD COLUMN pdf_index_state TEXT "
               "CHECK(pdf_index_state IN ('queued','ready','no_text','failed'))")
    db.execute('''CREATE TRIGGER vault_passage_insert AFTER INSERT ON vault_passages BEGIN
        INSERT INTO vault_passage_search(rowid,text) VALUES(new.id,new.text);
    END''')
    db.execute('''CREATE TRIGGER vault_passage_delete AFTER DELETE ON vault_passages BEGIN
        INSERT INTO vault_passage_search(vault_passage_search,rowid,text) VALUES('delete',old.id,old.text);
    END''')
    for document_id, text in db.execute('SELECT id,indexed_text FROM vault_documents WHERE indexed_text IS NOT NULL'):
        add_passages(db, document_id, [(None, text)])


def next_pdf(db):
    return db.execute("SELECT id,revision,content FROM vault_documents WHERE pdf_index_state='queued' "
                      'ORDER BY id LIMIT 1').fetchone()


def extract_pdf(content, *, allow_ocr=False):
    command = [sys.executable, '-m', 'homehub.pdf_text']
    if allow_ocr:
        command.append('--ocr')
    try:
        process = subprocess.run(
            command, input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=45 if allow_ocr else 20, check=True,
        )
        pages = json.loads(process.stdout)
        state = 'ready' if pages else 'no_text'
    except (subprocess.SubprocessError, OSError, ValueError):
        pages, state = [], 'failed'
    return pages, state


def save_pdf_index(db, document, pages, state):
    updated = db.execute(
        "UPDATE vault_documents SET pdf_index_state=? WHERE id=? AND revision=? AND pdf_index_state='queued'",
        (state, document['id'], document['revision']),
    )
    if not updated.rowcount:
        return 'discarded'
    add_passages(db, document['id'], pages)
    return state


def ensure_quota(db, owner_id, size):
    total, count, owned, owned_count = db.execute(
        'SELECT COALESCE(SUM(size),0),COUNT(*),'
        'COALESCE(SUM(CASE WHEN owner_id=? THEN size ELSE 0 END),0),'
        'COUNT(CASE WHEN owner_id=? THEN 1 END) FROM vault_documents', (owner_id, owner_id),
    ).fetchone()
    if total + size > VAULT_LIMIT or owned + size > USER_LIMIT or count >= 512 or owned_count >= 128:
        raise VaultFull('The document vault storage quota has been reached.')


def visible_documents(db, user_id, query='', *, for_chat=False, search_contents=True):
    filters = ["(owner_id=? OR visibility='shared')"]
    params = [user_id]
    if for_chat:
        filters.append('chat_enabled=1 AND indexed_text IS NOT NULL')
    if query and search_contents:
        filters.append('(instr(lower(filename), lower(?))>0 OR instr(lower(indexed_text), lower(?))>0)')
        params.extend((query, query))
    elif query:
        filters.append('instr(lower(filename), lower(?))>0')
        params.append(query)
    where = ' AND '.join(filters)
    fields = ('id,revision,owner_id,filename,visibility,media_type,size,'
              'indexed_text IS NOT NULL AS indexed,chat_enabled,pdf_index_state')
    if for_chat:
        fields += ',indexed_text'
    return db.execute(
        f'SELECT {fields} FROM vault_documents WHERE {where} ORDER BY id DESC'
        + (' LIMIT 3' if for_chat else ''), params,
    ).fetchall()


def search_documents(db, user_id, query):
    documents = {doc['id']: dict(doc) for doc in visible_documents(db, user_id, query)}
    terms = re.findall(r'[^\W_]+', query)
    if not terms:
        return list(documents.values())
    matches = db.execute('''
        SELECT d.id,d.owner_id,d.filename,d.visibility,d.media_type,d.size,d.chat_enabled,
               d.pdf_index_state,d.indexed_text IS NOT NULL AS indexed,p.page,
               substr(snippet(vault_passage_search,0,'','',' … ',24),1,500) AS excerpt
          FROM vault_passage_search
          JOIN vault_passages p ON p.id=vault_passage_search.rowid
          JOIN vault_documents d ON d.id=p.document_id
         WHERE vault_passage_search MATCH ? AND (d.owner_id=? OR d.visibility='shared')
         ORDER BY rank, p.id
    ''', (' AND '.join(f'"{term}"' for term in terms), user_id))
    ranked = {}
    for match in matches:
        ranked.setdefault(match['id'], dict(match))
    ranked.update((key, value) for key, value in documents.items() if key not in ranked)
    return list(ranked.values())


def chat_sources(db, user_id, query):
    sources = []
    for row in visible_documents(db, user_id, query, for_chat=True):
        text = row['indexed_text']
        index = text.casefold().find(query.casefold())
        start = max(0, index - 100)
        excerpt = text[start:start + 450].encode('utf-8')[:600].decode('utf-8', errors='ignore')
        sources.append({'revision': row['revision'], 'filename': row['filename'], 'excerpt': excerpt})
    return sources
