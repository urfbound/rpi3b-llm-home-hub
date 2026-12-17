from http import HTTPStatus
from io import BytesIO
import json
from pathlib import Path
import sqlite3

from homehub.backups import create_backup
from test_chat_requests import app, csrf, sign_in


def test_wizard_rejects_stale_photo_form_with_recovery_link(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    response = alice.post('/wizard/upload', data={
        '_csrf': 'stale-token', 'temporary': '1', 'camera': (BytesIO(b'image'), 'photo.png'),
    })
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert b'No upload was saved' in response.data
    assert b'href="/wizard"' in response.data
    assert response.headers['Cache-Control'] == 'no-store'
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM vault_documents').fetchone() == (0,)
from test_document_vault import doc_id, upload
from test_image_vault import png


def paste(client, text, **options):
    return client.post('/documents/upload', data={
        '_csrf': csrf(client), 'temporary': '1', 'pasted_text': text, 'index': '1', **options,
    })


def test_ephemeral_intake_is_private_and_discardable(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    admin = sign_in(app, 'admin', 'admin chat password')
    shelf = '/documents?temporary=1'
    assert b'capture="environment"' in alice.get(shelf).data
    assert paste(alice, 'School fair on March 15, 2027.').location == shelf
    identity = doc_id(alice, shelf)
    query = shelf + '&q=school+fair'
    assert b'School fair on March' in alice.get(query).data
    assert b'pasted-note.txt' not in alice.get('/documents?q=school+fair').data
    assert b'pasted-note.txt' not in admin.get(query).data
    assert admin.get(f'/documents/{identity}/download').status_code == HTTPStatus.NOT_FOUND
    assert paste(alice, 'Do not share this', visibility='shared').status_code == HTTPStatus.BAD_REQUEST
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'visibility': 'shared', 'index': '1',
    }).status_code == HTTPStatus.BAD_REQUEST
    assert alice.post(f'/documents/{identity}/delete', data={
        '_csrf': csrf(alice), 'confirm': '1',
    }).location == shelf
    assert alice.get(f'/documents/{identity}/download').status_code == HTTPStatus.NOT_FOUND
    assert b'pasted-note.txt' not in alice.get(query).data


def test_ephemeral_sources_are_removed_from_published_backups(app, tmp_path):
    alice = sign_in(app, 'alice', 'alice chat password')
    marker = 'Exclusive ephemeral source XYZ987654321'
    assert paste(alice, marker).status_code == HTTPStatus.FOUND
    assert upload(alice, 'keep.txt', b'Durable household reference', index='1').status_code == HTTPStatus.FOUND
    backup = create_backup(Path(app.config['DATABASE']), tmp_path / 'backups')
    with sqlite3.connect(backup) as db:
        assert db.execute('SELECT filename FROM vault_documents').fetchall() == [('keep.txt',)]
        assert db.execute("SELECT count(*) FROM vault_passage_search WHERE vault_passage_search MATCH 'ephemeral'").fetchone() == (0,)
    assert marker.encode() not in backup.read_bytes()
    identity = doc_id(alice, '/documents?temporary=1')
    alice.post(f'/documents/{identity}/delete', data={'_csrf': csrf(alice), 'confirm': '1'})
    cleaned = create_backup(Path(app.config['DATABASE']), tmp_path / 'backups')
    assert marker.encode() not in cleaned.read_bytes()


def test_camera_upload_enters_temporary_shelf(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    image = png()
    result = alice.post('/documents/upload', data={
        '_csrf': csrf(alice), 'temporary': '1', 'camera': (BytesIO(image), 'poster.png'),
    })
    assert result.location == '/documents?temporary=1'
    identity = doc_id(alice, result.location)
    assert alice.get(f'/documents/{identity}/download').data == image


def test_resources_lists_only_the_approved_starter_sources(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    page = alice.get('/resources').data
    assert b'opentextbc.ca/basickitchenandfoodservicemanagement/' in page
    assert b'opentextbc.ca/ingredients/' in page
    assert b'opentextbc.ca/modernpastryandplateddesserts/' in page
    assert b'wikibooks.org' not in page


def test_pasted_text_can_propose_dates_and_discard_keeps_saved_event(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    app.config['POSTER_EVENTS_ENABLED'] = True
    app.config['CHAT_COMPLETION'] = lambda model, messages: json.dumps(
        {'kind': 'calendar'} if 'Classify' in messages[0]['content'] else [{
        'title': 'Science Fair', 'date': '2027-03-15', 'start_time': '', 'end_time': '',
        'description': '', 'evidence': 'Science Fair on March 15, 2027',
    }])
    response = paste(alice, 'Science Fair on March 15, 2027.')
    assert response.status_code == HTTPStatus.FOUND
    identity = doc_id(alice, '/documents?temporary=1')
    assert app.extensions['homehub_chat_queue'].wait_idle(5)
    assert b'Science Fair' in alice.get(response.location).data
    assert alice.post('/events', data={'_csrf': csrf(alice), 'title': 'Science Fair',
                                       'event_date': '2027-03-15', 'visibility': 'private'}).status_code == HTTPStatus.FOUND
    alice.post(f'/documents/{identity}/delete', data={'_csrf': csrf(alice), 'confirm': '1'})
    assert alice.get(response.location).status_code == HTTPStatus.NOT_FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT title FROM events').fetchall() == [('Science Fair',)]
