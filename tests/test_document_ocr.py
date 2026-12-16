from http import HTTPStatus
import json
import subprocess

from homehub import document_vault, pdf_text
from test_document_vault import doc_id, text_pdf, upload
from test_chat_requests import app, csrf, sign_in


def test_scheduled_scan_ocr_is_independent_of_inference_and_respects_opt_in(app, monkeypatch):
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    scan = text_pdf('', '')
    assert upload(alice, 'receipt.pdf', scan, index='1').status_code == HTTPStatus.FOUND
    identity = doc_id(alice)
    assert upload(alice, 'not-indexed.pdf', scan).status_code == HTTPStatus.FOUND
    app.config.update(DOCUMENT_INDEX_SCHEDULED=True, INFERENCE_ENABLED=False)
    tick = app.extensions['homehub_document_index_tick']
    tick()
    assert b'No extractable text' in alice.get('/documents').data

    def extract(command, **kwargs):
        assert '--ocr' in command and kwargs['input'] == scan
        return subprocess.CompletedProcess(command, 0, json.dumps([[2, 'Return within 45 days']]).encode())

    monkeypatch.setattr(document_vault.subprocess, 'run', extract)
    app.config['DOCUMENT_OCR_ENABLED'] = True
    assert alice.post(f'/documents/{identity}/settings', data={
        '_csrf': csrf(alice), 'visibility': 'private', 'index': '1',
    }).status_code == HTTPStatus.FOUND
    tick()
    query = '/documents?q=return+45'
    result = alice.get(query).data
    assert b'Page 2' in result and b'45 days' in result and b'not-indexed.pdf' not in result
    assert b'45 days' not in bob.get(query).data


def test_pdf_ocr_only_renders_a_bounded_number_of_pages_without_embedded_text(monkeypatch):
    rendered = []

    def recognize(_content, page):
        rendered.append(page)
        return 'Recognized receipt'

    monkeypatch.setattr(pdf_text, 'recognize_page', recognize, raising=False)
    assert pdf_text.extract_pages(text_pdf('Embedded text'), allow_ocr=True) == [(1, 'Embedded text')]
    assert pdf_text.extract_pages(text_pdf(''), allow_ocr=False) == []
    assert rendered == []
    pages = pdf_text.extract_pages(text_pdf('', '', '', '', ''), allow_ocr=True)
    assert pages[-1] == (4, 'Recognized receipt')
    assert rendered == [1, 2, 3, 4]
