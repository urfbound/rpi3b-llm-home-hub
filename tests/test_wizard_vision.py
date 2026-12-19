from base64 import b64decode
from http import HTTPStatus
from io import BytesIO
import json
import sqlite3

from PIL import Image, PngImagePlugin
import pytest

from homehub import document_vault
from homehub.app import create_app
from homehub.chat import ChatProviderError
from test_chat_requests import app, csrf, sign_in
from test_image_vault import png
from test_poster_events import POSTER, candidate


@pytest.fixture
def admin(app, monkeypatch):
    monkeypatch.setattr('homehub.app.list_ollama_models', lambda *_: ['gemma3:270m', 'gemma4:e2b'])
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('chat_model_limit','2')")
    return sign_in(app, 'admin', 'admin chat password')


def save_settings(client, **changes):
    return client.post('/admin/wizard/settings', data={
        '_csrf': csrf(client), 'poster_events_enabled': '1', 'wizard_image_method': 'vision',
        'vision_model': 'gemma4:e2b', **changes,
    })


def upload_photo(client, photo=None, **changes):
    return client.post('/wizard/upload', data={
        '_csrf': csrf(client), 'temporary': '1', 'wizard': 'wizard', 'route_hint': 'calendar',
        'file': (BytesIO(png() if photo is None else photo), 'poster.png'), **changes,
    })


def test_admin_sets_global_vision_options_and_can_review_prompts(app, admin):
    alice = sign_in(app, 'alice', 'alice chat password')
    assert save_settings(alice).status_code == HTTPStatus.FORBIDDEN
    assert admin.post('/admin/wizard/settings', data={
        'wizard_image_method': 'vision', 'vision_model': 'gemma4:e2b',
    }).status_code == HTTPStatus.BAD_REQUEST
    assert save_settings(admin, wizard_image_method='invalid').status_code == HTTPStatus.BAD_REQUEST
    assert save_settings(admin, vision_model='not-installed').status_code == HTTPStatus.BAD_REQUEST
    assert save_settings(admin, vision_temperature='nan').status_code == HTTPStatus.BAD_REQUEST
    assert save_settings(admin, vision_num_predict='99999').status_code == HTTPStatus.BAD_REQUEST
    assert save_settings(admin, vision_temperature='0.2', vision_think='1').status_code == HTTPStatus.FOUND
    restarted = create_app(app.config)
    page = sign_in(restarted, 'admin', 'admin chat password').get('/admin/accounts').data
    assert b'value="vision" selected' in page and b'value="gemma4:e2b" selected' in page
    assert b'Suggested prompts' in page and b'Classify actionable content' in page
    assert b'Return only a JSON object with one string field' in page
    alice = sign_in(restarted, 'alice', 'alice chat password')
    for location in ('/', '/wizard'):
        page = alice.get(location).data
        assert b'sends a resized copy' in page and b'name="vision_notice"' in page
        assert b'name="vision_model"' not in page and b'name="wizard_image_method"' not in page


def test_vision_sends_only_prepared_images_for_reading_then_prepares_private_draft(app, admin, monkeypatch):
    assert save_settings(admin, vision_temperature='0.2', vision_think='1',
                         vision_num_predict='2048').status_code == HTTPStatus.FOUND
    app.config.pop('CHAT_COMPLETION')
    app.config['IMAGE_OCR_ENABLED'] = False
    seen = []

    def complete(request, *, timeout):
        assert request.full_url.endswith('/api/chat') and timeout > 0
        seen.append(json.loads(request.data))
        if len(seen) == 1:
            content = {'text': POSTER}
        else:
            content = {'kind': 'calendar', 'events': [candidate()]}
        return BytesIO(json.dumps({'message': {'content': json.dumps(content)},
                                   'prompt_eval_count': 50, 'eval_count': 40}).encode())

    def no_ocr(*args, **kwargs):
        pytest.fail('Vision must not run OCR.')

    monkeypatch.setattr(document_vault, 'extract_document', no_ocr)
    monkeypatch.setattr('homehub.chat.urlopen', complete)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    original = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text('Comment', 'private image metadata')
    Image.new('RGB', (2200, 500), 'white').save(original, 'PNG', pnginfo=metadata)
    original.seek(0)
    upload = upload_photo(alice, file=[(original, 'poster.png'), (BytesIO(png()), 'back.png')],
                          vision_notice='1')
    assert upload.status_code == HTTPStatus.FOUND
    assert app.extensions['homehub_chat_queue'].wait_idle(5)
    assert len(seen) == 2
    for payload in seen:
        assert payload['model'] == 'gemma4:e2b' and payload['think'] is True
        assert payload['options'] == {'temperature': 0.2, 'num_predict': 2048, 'num_ctx': 8192}
        assert [message['role'] for message in payload['messages']] == ['system', 'user']
        assert 'tools' not in payload
    assert seen[0]['format']['required'] == ['text']
    encoded, second_page = seen[0]['messages'][-1]['images']
    with Image.open(BytesIO(b64decode(encoded))) as prepared:
        assert max(prepared.size) <= 1600
        assert 'Comment' not in prepared.info
    assert b'private image metadata' not in b64decode(encoded)
    with Image.open(BytesIO(b64decode(second_page))) as prepared:
        assert prepared.size == (40, 24)
    assert json.loads(seen[1]['messages'][-1]['content']) == {'poster_text': POSTER}
    assert 'images' not in seen[1]['messages'][-1]
    review = alice.get(upload.location)
    assert b'Text read by the vision model' in review.data and b'Science Fair' in review.data
    assert b'100 input tokens' in review.data and b'80 output tokens' in review.data
    assert b'Open photo 2' in review.data
    assert review.headers['Cache-Control'] == 'no-store'
    assert bob.get(upload.location).status_code == HTTPStatus.NOT_FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM events').fetchone() == (0,)
        assert db.execute('SELECT COUNT(*) FROM chat_pairs').fetchone() == (0,)


def test_vision_requires_current_upload_notice_and_does_not_fall_back_to_ocr(app, admin, monkeypatch):
    assert save_settings(admin, image_ocr_enabled='1').status_code == HTTPStatus.FOUND
    alice = sign_in(app, 'alice', 'alice chat password')
    stale = upload_photo(alice)
    assert stale.status_code == HTTPStatus.CONFLICT
    assert b'No upload was saved' in stale.data
    calls = []

    def fail(model, messages):
        calls.append(messages)
        raise ChatProviderError('Vision model unavailable')

    def no_ocr(*args, **kwargs):
        pytest.fail('Vision failures must not silently fall back to OCR.')

    app.config['CHAT_COMPLETION'] = fail
    monkeypatch.setattr(document_vault, 'extract_document', no_ocr)
    upload = upload_photo(alice, vision_notice='1')
    assert app.extensions['homehub_chat_queue'].wait_idle(5)
    assert len(calls) == 1 and 'images' in calls[0][-1]
    assert b'The vision model could not analyze this image' in alice.get(upload.location).data


def test_existing_queued_photos_keep_the_ocr_path_after_migration(app, admin, monkeypatch):
    app.config.update(POSTER_EVENTS_ENABLED=True, IMAGE_OCR_ENABLED=True)
    alice = sign_in(app, 'alice', 'alice chat password')
    monkeypatch.setattr(app.extensions['homehub_chat_queue'], 'enqueue', lambda *args, **kwargs: None)
    upload = upload_photo(alice)
    assert upload.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('ALTER TABLE temporary_intake DROP COLUMN vision_allowed')
        db.execute('PRAGMA user_version=37')
    assert save_settings(admin, image_ocr_enabled='1').status_code == HTTPStatus.FOUND
    monkeypatch.setattr(document_vault, 'extract_document', lambda *a, **k: ([(None, POSTER)], 'ready'))
    sent = []

    def complete(model, messages):
        sent.append((model, messages[-1]))
        return json.dumps([candidate()])

    restarted = create_app({**app.config, 'CHAT_COMPLETION': complete})
    restarted.extensions['homehub_intake_tick']()
    assert restarted.extensions['homehub_chat_queue'].wait_idle(5)
    assert sent == [('gemma3:270m', {'role': 'user', 'content': json.dumps({'poster_text': POSTER})})]
    assert b'Science Fair' in sign_in(restarted, 'alice', 'alice chat password').get(upload.location).data


def test_switching_back_to_ocr_stops_pending_vision_uploads(app, admin, monkeypatch):
    assert save_settings(admin).status_code == HTTPStatus.FOUND
    alice = sign_in(app, 'alice', 'alice chat password')
    queue = app.extensions['homehub_chat_queue']
    with monkeypatch.context() as patch:
        patch.setattr(queue, 'enqueue', lambda *a, **k: None)
        upload = upload_photo(alice, vision_notice='1')
    assert upload.status_code == HTTPStatus.FOUND
    assert save_settings(admin, wizard_image_method='ocr').status_code == HTTPStatus.FOUND
    sent = []
    app.config['CHAT_COMPLETION'] = lambda *args: sent.append(args)
    app.extensions['homehub_intake_tick']()
    assert queue.wait_idle(5)
    assert sent == []
    assert b'Vision analysis is no longer enabled' in alice.get(upload.location).data


def test_vision_setting_does_not_change_text_uploads_or_document_indexing(app, admin):
    assert save_settings(admin, image_ocr_enabled='1').status_code == HTTPStatus.FOUND
    alice = sign_in(app, 'alice', 'alice chat password')
    calls = []

    def complete(model, messages):
        calls.append((model, messages[-1]))
        return json.dumps([candidate()])

    app.config['CHAT_COMPLETION'] = complete
    text_upload = alice.post('/wizard/upload', data={
        '_csrf': csrf(alice), 'temporary': '1', 'wizard': 'wizard',
        'route_hint': 'calendar', 'pasted_text': POSTER,
    })
    assert app.extensions['homehub_chat_queue'].wait_idle(5)
    assert b'Science Fair' in alice.get(text_upload.location).data
    vault_upload = alice.post('/documents/upload', data={
        '_csrf': csrf(alice), 'index': '1', 'file': (BytesIO(png()), 'document.png'),
    })
    assert vault_upload.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute("SELECT index_state FROM vault_documents WHERE filename='document.png'").fetchone() == ('queued',)
    assert calls == [('gemma3:270m', {'role': 'user', 'content': json.dumps({'poster_text': POSTER})})]
