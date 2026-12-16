from http import HTTPStatus

from test_chat_requests import app, csrf, sign_in
from test_document_vault import doc_id, index_next_pdf, text_pdf, upload
from test_epub_vault import small_book


def test_collections_filter_indexed_content_by_category_and_exact_tag(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    assert upload(alice, 'receipt.pdf', text_pdf('Annual oil furnace service'), index='1',
                  category='receipts', tags='Heat, 2027').status_code == HTTPStatus.FOUND
    response = upload(alice, 'manual.pdf', text_pdf('Annual furnace maintenance'), index='1',
                      collection='resource', category='manuals', tags='Heating, Maintenance')
    assert response.status_code == HTTPStatus.FOUND and response.location == '/resources'
    assert upload(alice, 'cookbook.epub', small_book()).location == '/resources'
    index_next_pdf(app)
    index_next_pdf(app)
    documents = alice.get('/documents?q=furnace').data
    resources = alice.get('/resources?q=furnace').data
    assert b'receipt.pdf' in documents and b'manual.pdf' not in documents
    assert b'manual.pdf' in resources and b'receipt.pdf' not in resources
    assert b'manual.pdf' in alice.get('/resources?q=furnace&category=manuals&tag=HEATING').data
    assert b'manual.pdf' not in alice.get('/resources?q=furnace&tag=heat').data
    assert b'manual.pdf' not in alice.get('/resources?q=furnace&category=cooking').data


def test_metadata_changes_preserve_ownership_and_work_without_indexing(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert upload(alice, 'notes.txt', b'Planning the next trip', index='1').status_code == HTTPStatus.FOUND
    identity = doc_id(alice)
    settings = f'/documents/{identity}/settings'
    assert bob.post(settings, data={'_csrf': csrf(bob), 'collection': 'resource'}).status_code == HTTPStatus.NOT_FOUND
    app.config['DOCUMENT_INDEXING_ENABLED'] = False
    assert alice.post(settings, data={'_csrf': csrf(alice), 'collection': 'resource',
                                     'category': 'planning', 'tags': 'Family Trip, family trip'}).location == '/resources'
    assert b'notes.txt' not in alice.get('/documents?q=notes').data
    assert b'notes.txt' in alice.get('/resources?category=planning&tag=family+trip').data
    assert b'notes.txt' not in bob.get('/resources?category=planning&tag=family+trip').data
    app.config['DOCUMENT_INDEXING_ENABLED'] = True
    assert b'notes.txt' in alice.get('/resources?q=next+trip').data
    assert upload(alice, 'bad.txt', collection='unknown').status_code == HTTPStatus.BAD_REQUEST
    assert upload(alice, 'bad.txt', tags='a' * 33).status_code == HTTPStatus.BAD_REQUEST
