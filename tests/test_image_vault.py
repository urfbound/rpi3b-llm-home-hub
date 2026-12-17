from http import HTTPStatus
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from homehub import document_vault, pdf_text
from test_chat_requests import app, csrf, sign_in
from test_document_vault import doc_id, index_next_pdf, text_pdf, upload


def png(size=(40, 24)):
    from PIL import Image

    data = BytesIO()
    Image.new('RGB', size, 'white').save(data, 'PNG')
    return data.getvalue()


def test_image_ocr_pauses_and_keeps_results_private(app, monkeypatch):
    app.config.update(IMAGE_OCR_ENABLED=False, INFERENCE_ENABLED=False)
    admin = sign_in(app, 'admin', 'admin chat password')
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')

    def set_image_ocr(enabled):
        response = admin.post('/admin/wizard/settings', data={
            '_csrf': csrf(admin), 'image_ocr_enabled': '1' if enabled else '0',
        })
        assert response.status_code == HTTPStatus.FOUND

    image = png()
    assert upload(alice, 'poster.png', image, index='1').status_code == HTTPStatus.BAD_REQUEST
    assert upload(alice, 'poster.png', image).status_code == HTTPStatus.FOUND
    identity = doc_id(alice)
    set_image_ocr(True)
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'index': '1',
    }).status_code == HTTPStatus.FOUND

    extracts = []
    run = document_vault.subprocess.run

    def recognize(command, **kwargs):
        if '--image' not in command:
            return run(command, **kwargs)
        extracts.append(kwargs['input'])
        output = json.dumps([[None, 'Science fair on Tuesday']]).encode()
        return subprocess.CompletedProcess(command, 0, output)

    monkeypatch.setattr(document_vault.subprocess, 'run', recognize)
    set_image_ocr(False)
    assert upload(alice, 'manual.pdf', text_pdf('Check furnace filter'), index='1').status_code == HTTPStatus.FOUND
    index_next_pdf(app)
    assert b'manual.pdf' in alice.get('/documents?q=furnace').data
    assert not extracts
    set_image_ocr(True)
    index_next_pdf(app)
    assert extracts == [image]
    query = '/documents?q=science+fair'
    assert b'Science fair on Tuesday' in alice.get(query).data
    assert b'poster.png' not in bob.get(query).data
    set_image_ocr(False)
    assert b'poster.png' not in alice.get(query).data
    assert alice.get(f'/documents/{identity}/download').data == image
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'visibility': 'shared',
    }).status_code == HTTPStatus.FOUND
    set_image_ocr(True)
    assert b'Science fair on Tuesday' in bob.get(query).data


def test_image_worker_normalizes_image_and_bounds_pixel_count(monkeypatch):
    from PIL import Image

    def recognize(data):
        with Image.open(BytesIO(data)) as image:
            assert image.format == 'PNG'
            assert image.size == (1600, 800)
        return 'Recognized poster'

    monkeypatch.setattr(pdf_text, 'recognize_image', recognize, raising=False)
    assert pdf_text.extract_image(png((2000, 1000))) == [(None, 'Recognized poster')]
    monkeypatch.setattr(pdf_text, 'IMAGE_PIXEL_LIMIT', 100)
    with pytest.raises(ValueError, match='pixel'):
        pdf_text.extract_image(png())


def test_image_worker_uses_white_background_for_transparent_png(monkeypatch):
    from PIL import Image

    source = BytesIO()
    Image.new('RGBA', (30, 20), (0, 0, 0, 0)).save(source, 'PNG')

    def recognize(data):
        with Image.open(BytesIO(data)) as raster:
            assert raster.getpixel((0, 0)) == 255
        return ''

    monkeypatch.setattr(pdf_text, 'recognize_image', recognize)
    assert pdf_text.extract_image(source.getvalue()) == []


def test_jpeg_storage_checks_format_and_never_opts_into_chat(app):
    from PIL import Image

    alice = sign_in(app, 'alice', 'alice chat password')
    app.config['IMAGE_OCR_ENABLED'] = True
    source = BytesIO()
    Image.new('RGB', (40, 24), 'white').save(source, 'JPEG')
    jpeg = source.getvalue()
    assert upload(alice, 'picture.png', jpeg).status_code == HTTPStatus.BAD_REQUEST
    assert upload(alice, 'picture.jpg', jpeg, index='1', chat='1').status_code == HTTPStatus.BAD_REQUEST
    assert upload(alice, 'picture.jpg', jpeg).status_code == HTTPStatus.FOUND
    assert alice.get(f'/documents/{doc_id(alice)}/download').data == jpeg


def test_v28_upgrade_preserves_existing_search_and_accepts_images(app):
    from homehub.app import initialize_database

    alice = sign_in(app, 'alice', 'alice chat password')
    assert upload(alice, 'policy.txt', b'Keep the order code six weeks', index='1').status_code == HTTPStatus.FOUND
    path = Path(app.config['DATABASE'])
    with sqlite3.connect(path) as db:
        schema = db.execute("SELECT sql FROM sqlite_master WHERE name='vault_documents'").fetchone()[0]
        old_schema = schema.replace(",'image/png','image/jpeg'", '')
        db.execute(old_schema.replace('vault_documents', 'old_vault', 1))
        db.execute('INSERT INTO old_vault SELECT * FROM vault_documents')
        db.execute('DROP TABLE vault_documents')
        db.execute('ALTER TABLE old_vault RENAME TO vault_documents')
        db.execute('PRAGMA user_version=28')
    initialize_database(path)
    assert b'policy.txt' in alice.get('/documents?q=order+weeks').data
    assert upload(alice, 'snapshot.png', png()).status_code == HTTPStatus.FOUND
