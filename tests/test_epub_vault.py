from http import HTTPStatus
from io import BytesIO
from pathlib import Path
import sqlite3
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from test_chat_requests import app, csrf, sign_in
from test_document_vault import doc_id, index_next_pdf, text_pdf, upload


def small_book(href='part%20two.xhtml', chapter_text='A 16x25 filter fits.'):
    data = BytesIO()
    with ZipFile(data, 'w', ZIP_DEFLATED) as book:
        book.writestr('mimetype', 'application/epub+zip', compress_type=ZIP_STORED)
        book.writestr('META-INF/container.xml', '''
            <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles>
            </container>
        ''')
        book.writestr('OPS/book.opf', f'''
            <package xmlns="http://www.idpf.org/2007/opf"><manifest>
              <item id="later" href="{href}" media-type="application/xhtml+xml"/>
              <item id="earlier" href="part-one.xhtml" media-type="application/xhtml+xml"/>
            </manifest><spine><itemref idref="earlier"/><itemref idref="later"/></spine></package>
        ''')
        book.writestr('OPS/part two.xhtml', f'''
            <html><head><title>Hidden metadata</title></head><body><h1>The furnace</h1>
            <p>{chapter_text}</p><script>secrettrackingtoken</script></body></html>
        ''')
        book.writestr('OPS/part-one.xhtml', '<html><body>Introduction</body></html>')
        book.writestr('OPS/unlisted.xhtml', '<html><body>Unlisted decoy</body></html>')
    return data.getvalue()


def test_epub_search_uses_spine_locations_and_vault_sharing(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    book = small_book()
    assert upload(alice, 'manual.epub', book, index='1').status_code == HTTPStatus.FOUND
    identity = doc_id(alice, '/resources')
    app.config.update(INFERENCE_ENABLED=False, DOCUMENT_INDEX_SCHEDULED=True)
    app.extensions['homehub_document_index_tick']()
    query = '/resources?q=furnace+16x25'
    result = alice.get(query).data
    assert b'Section 2' in result and b'16x25' in result
    assert b'manual.epub' not in bob.get(query).data
    assert b'manual.epub' not in alice.get('/resources?q=secrettrackingtoken').data
    assert b'manual.epub' not in alice.get('/resources?q=unlisted').data
    assert alice.get(f'/documents/{identity}/download').data == book
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'visibility': 'shared', 'index': '1',
    }).status_code == HTTPStatus.FOUND
    assert b'Section 2' in bob.get(query).data
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'visibility': 'shared',
    }).status_code == HTTPStatus.FOUND
    assert b'manual.epub' not in bob.get(query).data


def test_epub_upload_requires_container_signature_and_local_only_index(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    assert upload(alice, 'invalid.epub', b'not an EPUB').status_code == HTTPStatus.BAD_REQUEST
    book = small_book()
    assert upload(alice, 'manual.epub', book, index='1', chat='1').status_code == HTTPStatus.BAD_REQUEST
    assert upload(alice, 'stored.epub', book).status_code == HTTPStatus.FOUND
    index_next_pdf(app)
    assert b'stored.epub' not in alice.get('/resources?q=16x25').data


def test_v27_upgrade_preserves_pdf_indexes_and_cascade_deletion(app):
    from homehub.app import initialize_database

    alice = sign_in(app, 'alice', 'alice chat password')
    assert upload(alice, 'filter.pdf', text_pdf('Unique furnace filter'), index='1').status_code == HTTPStatus.FOUND
    identity = doc_id(alice)
    index_next_pdf(app)
    path = Path(app.config['DATABASE'])
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(vault_documents)')}
        if 'index_state' in columns:
            db.execute('ALTER TABLE vault_documents RENAME COLUMN index_state TO pdf_index_state')
        db.execute('PRAGMA user_version=27')
    initialize_database(path)
    with sqlite3.connect(path) as db:
        assert 'index_state' in {row[1] for row in db.execute('PRAGMA table_info(vault_documents)')}
    assert b'Page 1' in alice.get('/documents?q=unique+furnace').data
    assert alice.post(f'/documents/{identity}/delete', data={
        '_csrf': csrf(alice), 'confirm': '1',
    }).status_code == HTTPStatus.FOUND
    assert b'filter.pdf' not in alice.get('/documents?q=unique+furnace').data
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM vault_passages').fetchone() == (0,)


def test_epub_with_remote_spine_reference_does_not_publish_partial_results(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    assert upload(alice, 'remote.epub', small_book('https://example.invalid/chapter.xhtml'),
                  index='1').status_code == HTTPStatus.FOUND
    index_next_pdf(app)
    assert b'Indexing failed' in alice.get('/resources').data
    assert b'remote.epub' not in alice.get('/resources?q=introduction').data
