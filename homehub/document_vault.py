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
EPUB_MEDIA_TYPE = 'application/epub+zip'
CATEGORIES = ('receipts', 'posters', 'recipes', 'cooking', 'planning', 'manuals', 'references', 'other')
IMAGE_FORMATS = {
    '.png': ('image/png', b'\x89PNG\r\n\x1a\n'),
    '.jpg': ('image/jpeg', b'\xff\xd8\xff'),
    '.jpeg': ('image/jpeg', b'\xff\xd8\xff'),
}
CHAT_TOOL = 'search_document_vault'
DOCUMENT_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY,
    revision TEXT NOT NULL UNIQUE,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('private','shared')),
    media_type TEXT NOT NULL CHECK(media_type IN ('application/pdf','text/plain','application/epub+zip','image/png','image/jpeg')),
    size INTEGER NOT NULL,
    content BLOB NOT NULL,
    indexed_text TEXT,
    chat_enabled INTEGER NOT NULL DEFAULT 0 CHECK(chat_enabled IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    index_state TEXT CHECK(index_state IN ('queued','ready','no_text','failed'))
)"""
SCHEMA = DOCUMENT_TABLE.format(table='vault_documents') + """;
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
    if not name or len(name) > 160 or suffix not in ('.txt', '.pdf', '.epub', *IMAGE_FORMATS):
        raise VaultError('Choose a PDF, EPUB, PNG, JPEG, or UTF-8 text file with a short name.')
    content = upload.stream.read(FILE_LIMIT + 1)
    if not 0 < len(content) <= FILE_LIMIT:
        raise VaultError('The document must be between 1 byte and 8 MiB.')
    if suffix == '.pdf':
        if not re.match(rb'%PDF-[12]\.[0-9](?:\r|\n)', content):
            raise VaultError('The file does not have a PDF header.')
        return name, 'application/pdf', content
    if suffix == '.epub':
        # The first ZIP member of an EPUB is an uncompressed, extra-field-free mimetype.
        if (content[:4] != b'PK\x03\x04' or content[8:10] != b'\0\0'
                or content[26:30] != b'\x08\0\0\0'
                or content[30:58] != b'mimetypeapplication/epub+zip'):
            raise VaultError('The file does not have an EPUB container header.')
        return name, EPUB_MEDIA_TYPE, content
    if suffix in IMAGE_FORMATS:
        media_type, signature = IMAGE_FORMATS[suffix]
        if not content.startswith(signature):
            raise VaultError('The image header does not match the file extension.')
        return name, media_type, content
    try:
        content.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise VaultError('Text documents must use UTF-8.') from exc
    if b'\x00' in content:
        raise VaultError('Text documents cannot contain NUL bytes.')
    return name, 'text/plain', content


def options(form, media_type, content, *, allow_image_ocr=False):
    visibility = form.get('visibility', 'private')
    indexed = form.get('index') == '1'
    chat_enabled = form.get('chat') == '1'
    if visibility not in ('private', 'shared'):
        raise VaultError('Choose who can access the document.')
    if chat_enabled and (not indexed or media_type != 'text/plain'):
        raise VaultError('Chat access requires an indexed UTF-8 text file.')
    if indexed and media_type.startswith('image/') and not allow_image_ocr:
        raise VaultError('Image OCR is disabled on this installation.')
    text = None
    if indexed and media_type == 'text/plain':
        text = content[:INDEX_LIMIT].decode('utf-8-sig', errors='ignore')
    return visibility, text, int(chat_enabled), indexed and media_type != 'text/plain'


def normalize_tag(value):
    tag = ' '.join(value.casefold().split())
    if not re.fullmatch(r'[\w][\w -]{0,31}', tag):
        raise VaultError('Tags must be 1–32 letters, numbers, spaces, hyphens, or underscores.')
    return tag


def classification(form, media_type, previous=None):
    default = 'resource' if media_type == EPUB_MEDIA_TYPE else 'document'
    current = previous if previous is not None else {'collection': default, 'category': '', 'tags': ''}
    collection = form.get('collection', current['collection'])
    if collection == 'auto':
        collection = default
    category = form.get('category', current['category'])
    if collection not in ('document', 'resource') or (category and category not in CATEGORIES):
        raise VaultError('Choose a valid collection and category.')
    raw_tags = form.get('tags', current['tags'])
    if len(raw_tags) > 300:
        raise VaultError('Use at most eight short tags.')
    tags = dict.fromkeys(normalize_tag(value) for value in raw_tags.split(',') if value.strip())
    if len(tags) > 8:
        raise VaultError('Use at most eight short tags.')
    return collection, category, ','.join(tags)


def add_passages(db, document_id, pages):
    for page, text in pages:
        words = text.split()
        for start in range(0, len(words), 100):
            db.execute('INSERT INTO vault_passages(document_id,page,text) VALUES(?,?,?)',
                       (document_id, page, ' '.join(words[start:start + 120])))


def needs_vault_rebuild(db):
    definition = db.execute("SELECT sql FROM sqlite_master WHERE name='vault_documents'").fetchone()
    return definition is not None and (
        'image/png' not in definition[0] or 'index_state' not in definition[0] or 'pdf_index_state' in definition[0]
    )


def upgrade_vault(db):
    if needs_vault_rebuild(db):
        # The migration connection suspends foreign keys while swapping the parent
        # table so the existing passage rows are not cascaded away.
        db.execute(DOCUMENT_TABLE.format(table='vault_documents_new'))
        fields = 'id,revision,owner_id,filename,visibility,media_type,size,content,indexed_text,chat_enabled,created_at'
        columns = {row[1] for row in db.execute('PRAGMA table_info(vault_documents)')}
        old_state = next((name for name in ('index_state', 'pdf_index_state') if name in columns), 'NULL')
        db.execute(f'INSERT INTO vault_documents_new({fields},index_state) '
                   f'SELECT {fields},{old_state} FROM vault_documents')
        db.execute('DROP TABLE vault_documents')
        db.execute('ALTER TABLE vault_documents_new RENAME TO vault_documents')
        db.execute('CREATE INDEX vault_owner ON vault_documents(owner_id,id)')
    columns = {row[1] for row in db.execute('PRAGMA table_info(vault_documents)')}
    if 'collection' not in columns:
        db.execute("ALTER TABLE vault_documents ADD COLUMN collection TEXT NOT NULL DEFAULT 'document' "
                   "CHECK(collection IN ('document','resource'))")
        db.execute("UPDATE vault_documents SET collection='resource' WHERE media_type=?", (EPUB_MEDIA_TYPE,))
        db.execute("ALTER TABLE vault_documents ADD COLUMN category TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE vault_documents ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
    if 'ephemeral' not in columns:
        db.execute("ALTER TABLE vault_documents ADD COLUMN ephemeral INTEGER NOT NULL DEFAULT 0 "
                   "CHECK(ephemeral IN (0,1) AND (ephemeral=0 OR "
                   "(collection='document' AND visibility='private' AND chat_enabled=0)))")
    db.execute('''CREATE TRIGGER IF NOT EXISTS vault_passage_insert AFTER INSERT ON vault_passages BEGIN
        INSERT INTO vault_passage_search(rowid,text) VALUES(new.id,new.text);
    END''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS vault_passage_delete AFTER DELETE ON vault_passages BEGIN
        INSERT INTO vault_passage_search(vault_passage_search,rowid,text) VALUES('delete',old.id,old.text);
    END''')
    for document_id, text in db.execute('''
        SELECT d.id,d.indexed_text FROM vault_documents d WHERE d.indexed_text IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM vault_passages p WHERE p.document_id=d.id)
    '''):
        add_passages(db, document_id, [(None, text)])


def next_document(db, *, allow_image_ocr=False):
    return db.execute(
        "SELECT id,revision,media_type,content FROM vault_documents WHERE index_state='queued' "
        "AND (? OR media_type NOT IN ('image/png','image/jpeg')) ORDER BY id LIMIT 1",
        (allow_image_ocr,),
    ).fetchone()


def extract_document(content, media_type, *, allow_ocr=False):
    command = [sys.executable, '-m', 'homehub.pdf_text']
    if media_type == EPUB_MEDIA_TYPE:
        command.append('--epub')
        allow_ocr = False
    elif media_type.startswith('image/'):
        command.append('--image')
        allow_ocr = False
    elif allow_ocr:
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


def save_document_index(db, document, pages, state):
    updated = db.execute(
        "UPDATE vault_documents SET index_state=? WHERE id=? AND revision=? AND index_state='queued'",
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


def classification_filters(collection, category, tag):
    filters, params = [], []
    for field, value in (('collection', collection), ('category', category)):
        if value:
            filters.append(f'd.{field}=?')
            params.append(value)
    if tag:
        filters.append("instr(',' || d.tags || ',', ',' || ? || ',')>0")
        params.append(tag)
    return filters, params


def visible_documents(db, user_id, query='', *, for_chat=False, search_contents=True,
                      collection='', category='', tag='', ephemeral=False):
    filters = ["(owner_id=? OR visibility='shared')", 'ephemeral=?']
    params = [user_id, int(ephemeral)]
    metadata_filters, metadata_params = classification_filters(collection, category, tag)
    filters.extend(metadata_filters)
    params.extend(metadata_params)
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
              'indexed_text IS NOT NULL AS indexed,chat_enabled,index_state,collection,category,tags,ephemeral')
    if for_chat:
        fields += ',indexed_text'
    return db.execute(
        f'SELECT {fields} FROM vault_documents d WHERE {where} ORDER BY id DESC'
        + (' LIMIT 3' if for_chat else ''), params,
    ).fetchall()


def matching_passages(db, user_id, expression, book_id=None, *, include_images=False,
                      collection='', category='', tag='', ephemeral=False):
    filters = ''
    params = [expression, user_id, int(ephemeral)]
    if book_id is not None:
        filters = " AND d.id=? AND d.media_type=? AND d.index_state='ready' AND d.collection='resource'"
        params.extend((book_id, EPUB_MEDIA_TYPE))
    elif not include_images:
        filters = " AND d.media_type NOT IN ('image/png','image/jpeg')"
    metadata_filters, metadata_params = classification_filters(collection, category, tag)
    filters += ''.join(' AND ' + clause for clause in metadata_filters)
    params.extend(metadata_params)
    return db.execute(f'''
        SELECT d.id,d.owner_id,d.filename,d.visibility,d.media_type,d.size,d.chat_enabled,
               d.index_state,d.indexed_text IS NOT NULL AS indexed,p.page,d.collection,d.category,d.tags,d.ephemeral,
               substr(snippet(vault_passage_search,0,'','',' … ',24),1,500) AS excerpt
          FROM vault_passage_search
          JOIN vault_passages p ON p.id=vault_passage_search.rowid
          JOIN vault_documents d ON d.id=p.document_id
         WHERE vault_passage_search MATCH ? AND (d.owner_id=? OR d.visibility='shared') AND d.ephemeral=?{filters}
         ORDER BY rank, p.id
    ''', params)


def search_documents(db, user_id, query, *, include_images=False, collection='', category='', tag='', ephemeral=False):
    scope = {'collection': collection, 'category': category, 'tag': tag, 'ephemeral': ephemeral}
    documents = {doc['id']: dict(doc) for doc in visible_documents(db, user_id, query, **scope)}
    terms = re.findall(r'[^\W_]+', query)
    if not terms:
        return list(documents.values())
    matches = matching_passages(db, user_id, ' AND '.join(f'"{term}"' for term in terms),
                                include_images=include_images, **scope)
    ranked = {}
    for match in matches:
        ranked.setdefault(match['id'], dict(match))
    ranked.update((key, value) for key, value in documents.items() if key not in ranked)
    return list(ranked.values())


def cookbook_passages(db, user_id, book_id, ingredients, limit):
    matches = matching_passages(db, user_id, ' OR '.join(f'"{term}"' for term in ingredients), book_id)
    sections = {}
    for match in matches:
        sections.setdefault(match['page'], match)
        if len(sections) == limit:
            break
    return list(sections.values())


def chat_sources(db, user_id, query):
    sources = []
    for row in visible_documents(db, user_id, query, for_chat=True):
        text = row['indexed_text']
        index = text.casefold().find(query.casefold())
        start = max(0, index - 100)
        excerpt = text[start:start + 450].encode('utf-8')[:600].decode('utf-8', errors='ignore')
        sources.append({'revision': row['revision'], 'filename': row['filename'], 'excerpt': excerpt})
    return sources
