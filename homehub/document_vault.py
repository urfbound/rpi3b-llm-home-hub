"""Bounded document storage and scoped, optional text indexing."""

from pathlib import PurePath
import re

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
    if visibility not in ('private', 'shared') or (indexed and media_type != 'text/plain'):
        raise VaultError('Only UTF-8 text documents can be indexed.')
    if chat_enabled and not indexed:
        raise VaultError('Enable text indexing before allowing Chat access.')
    text = content[:INDEX_LIMIT].decode('utf-8-sig', errors='ignore') if indexed else None
    return visibility, text, int(chat_enabled)


def ensure_quota(db, owner_id, size):
    total, count, owned, owned_count = db.execute(
        'SELECT COALESCE(SUM(size),0),COUNT(*),'
        'COALESCE(SUM(CASE WHEN owner_id=? THEN size ELSE 0 END),0),'
        'COUNT(CASE WHEN owner_id=? THEN 1 END) FROM vault_documents', (owner_id, owner_id),
    ).fetchone()
    if total + size > VAULT_LIMIT or owned + size > USER_LIMIT or count >= 512 or owned_count >= 128:
        raise VaultFull('The document vault storage quota has been reached.')


def visible_documents(db, user_id, query='', *, for_chat=False):
    filters = ["(owner_id=? OR visibility='shared')"]
    params = [user_id]
    if for_chat:
        filters.append('chat_enabled=1 AND indexed_text IS NOT NULL')
    if query:
        filters.append('(instr(lower(filename), lower(?))>0 OR instr(lower(indexed_text), lower(?))>0)')
        params.extend((query, query))
    where = ' AND '.join(filters)
    fields = ('id,revision,owner_id,filename,visibility,media_type,size,'
              'indexed_text IS NOT NULL AS indexed,chat_enabled')
    if for_chat:
        fields += ',indexed_text'
    return db.execute(
        f'SELECT {fields} FROM vault_documents WHERE {where} ORDER BY id DESC'
        + (' LIMIT 3' if for_chat else ''), params,
    ).fetchall()


def chat_sources(db, user_id, query):
    sources = []
    for row in visible_documents(db, user_id, query, for_chat=True):
        text = row['indexed_text']
        index = text.casefold().find(query.casefold())
        start = max(0, index - 100)
        excerpt = text[start:start + 450].encode('utf-8')[:600].decode('utf-8', errors='ignore')
        sources.append({'revision': row['revision'], 'filename': row['filename'], 'excerpt': excerpt})
    return sources
