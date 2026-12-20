from http import HTTPStatus
import re
import sqlite3

import pytest

from homehub.constants import (
    CHAT_MAX_QUEUE_DEPTH_DEFAULT,
    CHAT_MAX_QUEUE_DEPTH_MAXIMUM,
    CHAT_MAX_QUEUE_DEPTH_MINIMUM,
    CHAT_PAIRS_PER_CHAT_DEFAULT,
    CHAT_PAIRS_PER_CHAT_MAXIMUM,
    CHAT_PAIRS_PER_CHAT_MINIMUM,
)
import homehub.app as app_module
from homehub.app import PH, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, 'list_ollama_models',
                        lambda *_args: ['gemma3:270m', 'qwen2.5:0.5b'],
                        raising=False)
    app = create_app({
        'TESTING': True,
        'SECRET_KEY': 'chat-settings-test-secret',
        'DATABASE': str(tmp_path / 'chat-settings.sqlite3'),
    })
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.executemany(
            'INSERT INTO users(username,display_name,password_hash,role,account_kind) '
            'VALUES(?,?,?,?,?)',
            [('admin', 'Admin', PH.hash('admin chat password'), 'admin', 'person'),
             ('reader', 'Reader', PH.hash('reader chat password'), 'user', 'person'),
             ('house', 'House', PH.hash('house chat password'), 'user', 'house')],
        )
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session['csrf_token']


def sign_in(app, username, password):
    client = app.test_client()
    client.get('/login')
    response = client.post('/login', data={
        'username': username, 'password': password, '_csrf': csrf(client),
    })
    assert response.status_code == HTTPStatus.FOUND
    return client


def post(client, **data):
    return client.post('/admin/chat/settings', data={**data, '_csrf': csrf(client)})


def save_llm(client, **data):
    return client.post('/admin/llm/settings', data={**data, '_csrf': csrf(client)})


def setting_values(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        return dict(db.execute(
            "SELECT key,value FROM app_settings WHERE key LIKE 'chat_%'"
        ))


def test_chat_is_hidden_by_default_and_admin_can_configure_installed_model(app):
    admin = sign_in(app, 'admin', 'admin chat password')

    page = admin.get('/admin/accounts')

    assert b'Chat settings' in page.data
    assert b'name="chat_enabled" value="1"' in page.data
    assert b'name="chat_enabled" value="1" checked' not in page.data
    assert b'Enable Chat</label>' in page.data
    assert b'value="gemma3:270m" selected' in page.data
    assert b'name="max_queue_depth"' in page.data
    assert f'value="{CHAT_MAX_QUEUE_DEPTH_DEFAULT}"'.encode() in page.data
    assert b'name="pairs_per_chat"' in page.data
    assert f'value="{CHAT_PAIRS_PER_CHAT_DEFAULT}"'.encode() in page.data
    assert b'name="chat_data_tools_enabled" value="1"' in page.data
    assert b'name="chat_data_tools_enabled" value="1" checked' not in page.data
    assert b'Allow read-only Chat data tools' in page.data
    assert b'lists, recipes, calendar events, and cached weather' in page.data
    assert b"Home Hub host's local date and time" in page.data
    assert b'Chat history access is limited to chats owned by the requesting user, even for admins.' in page.data
    assert b'Prompts and any enabled household context are sent to the selected agent node.' in page.data
    response = post(admin, chat_enabled='1', model='qwen2.5:0.5b',
                    max_queue_depth='12', pairs_per_chat='24',
                    chat_data_tools_enabled='1')

    assert response.status_code == HTTPStatus.FOUND
    assert setting_values(app) == {
        'chat_enabled': '1', 'chat_model': 'qwen2.5:0.5b',
        'chat_max_queue_depth': '12', 'chat_pairs_per_chat': '24',
        'chat_data_tools_enabled': '1',
    }


@pytest.mark.parametrize('model', ['missing:model', ''])
def test_chat_cannot_be_enabled_without_an_installed_model(app, model):
    admin = sign_in(app, 'admin', 'admin chat password')

    response = post(admin, chat_enabled='1', model=model,
                    max_queue_depth='8', pairs_per_chat='16')

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}


def test_ollama_thinking_checkboxes_save_independent_task_values(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    page = admin.get('/admin/accounts').data
    for field in ('default_think', 'rss_think', 'document_think', 'poster_think'):
        assert f'name="{field}"'.encode() in page

    fields = dict(model='gemma3:270m', max_queue_depth='2', pairs_per_chat='12')
    assert post(admin, **fields, thinking_settings='1',
                default_think='1', poster_think='1').status_code == HTTPStatus.FOUND
    expected = {'chat_default_think': '1', 'chat_rss_think': '0',
                'chat_document_think': '0', 'chat_poster_think': '1'}
    assert {key: setting_values(app).get(key) for key in expected} == expected
    assert post(admin, **fields).status_code == HTTPStatus.FOUND
    assert {key: setting_values(app).get(key) for key in expected} == expected


def test_ollama_advanced_settings_validate_and_clear_overrides(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    fields = dict(model='gemma3:270m', max_queue_depth='2', pairs_per_chat='12',
                  thinking_settings='1', default_num_ctx='4096', rss_temperature='0',
                  document_num_predict='512', default_keep_alive='0', poster_keep_alive='0')
    assert post(admin, **fields).status_code == HTTPStatus.FOUND
    page = admin.get('/admin/accounts').data
    assert page.count(b'<summary>Advanced') == 4
    expected = {'chat_default_num_ctx': '4096', 'chat_rss_temperature': '0.0',
                'chat_document_num_predict': '512', 'chat_poster_keep_alive': '0'}
    settings = setting_values(app)
    assert {key: settings.get(key) for key in expected} == expected
    for field, invalid in [('default_num_ctx', '999999'), ('rss_temperature', 'nan'),
                           ('document_num_predict', '-1'), ('poster_keep_alive', '-2')]:
        assert post(admin, **{**fields, field: invalid}).status_code == HTTPStatus.BAD_REQUEST
        assert setting_values(app) == settings
    assert post(admin, **{**fields, 'default_num_ctx': ''}).status_code == HTTPStatus.FOUND
    assert not setting_values(app).get('chat_default_num_ctx')


def test_distinct_task_models_are_limited_and_verified(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    fields = dict(chat_enabled='1', model='gemma3:270m', max_queue_depth='8',
                  pairs_per_chat='16', rss_model='qwen2.5:0.5b', poster_model='qwen2.5:0.5b')
    assert b'name="rss_model"' in admin.get('/admin/accounts').data
    assert post(admin, **fields, model_limit='1').status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}
    assert post(admin, **fields, model_limit='2', document_model='not-installed').status_code == HTTPStatus.BAD_REQUEST
    assert post(admin, **fields, model_limit='2').status_code == HTTPStatus.FOUND
    settings = setting_values(app)
    assert settings['chat_model_limit'] == '2'
    assert settings['chat_rss_model'] == 'qwen2.5:0.5b'
    assert settings['chat_poster_model'] == 'qwen2.5:0.5b'


@pytest.mark.parametrize(('queue_depth', 'pair_limit'), [
    (str(CHAT_MAX_QUEUE_DEPTH_MINIMUM - 1), str(CHAT_PAIRS_PER_CHAT_DEFAULT)),
    (str(CHAT_MAX_QUEUE_DEPTH_MAXIMUM + 1), str(CHAT_PAIRS_PER_CHAT_DEFAULT)),
    (str(CHAT_MAX_QUEUE_DEPTH_DEFAULT), str(CHAT_PAIRS_PER_CHAT_MINIMUM - 1)),
    (str(CHAT_MAX_QUEUE_DEPTH_DEFAULT), str(CHAT_PAIRS_PER_CHAT_MAXIMUM + 1)),
    ('invalid', str(CHAT_PAIRS_PER_CHAT_DEFAULT)),
    (str(CHAT_MAX_QUEUE_DEPTH_DEFAULT), 'invalid'),
])
def test_chat_settings_reject_out_of_range_limits(app, queue_depth, pair_limit):
    admin = sign_in(app, 'admin', 'admin chat password')

    response = post(admin, chat_enabled='1', model='gemma3:270m',
                    max_queue_depth=queue_depth, pairs_per_chat=pair_limit)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}


def test_disabling_chat_hides_it_without_erasing_saved_model(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    post(admin, chat_enabled='1', model='gemma3:270m',
         max_queue_depth='8', pairs_per_chat='16')

    response = post(admin, model='qwen2.5:0.5b', max_queue_depth='8', pairs_per_chat='16')

    assert response.status_code == HTTPStatus.FOUND
    assert setting_values(app) == {
        'chat_enabled': '0', 'chat_model': 'qwen2.5:0.5b',
        'chat_max_queue_depth': '8', 'chat_pairs_per_chat': '16',
        'chat_data_tools_enabled': '0',
    }


def test_only_admins_can_change_chat_settings(app):
    reader = sign_in(app, 'reader', 'reader chat password')
    house = sign_in(app, 'house', 'house chat password')
    admin = sign_in(app, 'admin', 'admin chat password')
    post(admin, chat_enabled='1', model='gemma3:270m',
         max_queue_depth='8', pairs_per_chat='16')

    assert post(reader, chat_enabled='1', model='gemma3:270m',
                max_queue_depth='8', pairs_per_chat='16').status_code == HTTPStatus.FORBIDDEN
    assert post(house, chat_enabled='1', model='gemma3:270m',
                max_queue_depth='8', pairs_per_chat='16').status_code == HTTPStatus.FORBIDDEN


def test_chat_data_tools_setting_is_admin_controlled_and_defaults_off(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    reader = sign_in(app, 'reader', 'reader chat password')

    assert setting_values(app).get('chat_data_tools_enabled') is None
    assert post(reader, chat_data_tools_enabled='1', chat_enabled='0',
                model='', max_queue_depth='8', pairs_per_chat='16').status_code == HTTPStatus.FORBIDDEN

    response = post(admin, chat_data_tools_enabled='1', chat_enabled='0',
                    model='', max_queue_depth='8', pairs_per_chat='16')

    assert response.status_code == HTTPStatus.FOUND
    assert setting_values(app)['chat_data_tools_enabled'] == '1'


def test_admin_can_select_remote_openai_endpoint_and_discovered_model(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, 'list_openai_models',
                        lambda endpoint, api_key='': calls.append((endpoint, api_key)) or ['agent-model'])
    admin = sign_in(app, 'admin', 'admin chat password')
    response = post(admin, chat_enabled='1', provider='openai_compatible',
                    endpoint='https://agent.example.com:8443', model='agent-model',
                    max_queue_depth='8', pairs_per_chat='16')
    assert response.status_code == HTTPStatus.FOUND
    assert calls == [('https://agent.example.com:8443', '')]
    assert setting_values(app)['chat_provider'] == 'openai_compatible'
    assert setting_values(app)['chat_endpoint'] == 'https://agent.example.com:8443'
    page = admin.get('/admin/accounts')
    assert b'https://agent.example.com:8443' in page.data
    assert b'agent-model' in page.data


def test_remote_chat_setting_rejects_invalid_endpoint_without_saving(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    response = post(admin, chat_enabled='1', provider='openai_compatible',
                    endpoint='http://example.com:8000', model='agent-model',
                    max_queue_depth='8', pairs_per_chat='16')
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}


def test_model_discovery_is_admin_only_and_uses_requested_endpoint(app, monkeypatch):
    monkeypatch.setattr(app_module, 'list_openai_models',
                        lambda endpoint, api_key='': [endpoint.rsplit(':', 1)[-1]])
    admin = sign_in(app, 'admin', 'admin chat password')
    reader = sign_in(app, 'reader', 'reader chat password')
    path = ('/admin/chat/models?provider=openai_compatible&'
            'endpoint=https%3A%2F%2Fagent.example.com%3A8443')
    assert reader.get(path).status_code == HTTPStatus.FORBIDDEN
    assert admin.get(path).get_json() == {'models': ['8443']}


def test_app_wide_template_is_separate_from_chat_settings(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    # A model saved by a previous version should still appear as the default.
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings VALUES('chat_model','qwen2.5:0.5b')")
    page = admin.get('/admin/accounts').data
    llm_form = re.search(rb'<form[^>]*action="/admin/llm/settings".*?</form>', page, re.S)
    chat_form = re.search(rb'<form[^>]*action="/admin/chat/settings".*?</form>', page, re.S)
    assert llm_form and chat_form and b'App-wide model template' in page
    assert b'name="model"' in llm_form[0] and b'value="qwen2.5:0.5b" selected' in llm_form[0]
    assert b'name="model_runtime_num_ctx:qwen2.5:0.5b"' in llm_form[0]
    assert b'name="chat_enabled"' not in llm_form[0]
    assert b'name="model"' not in chat_form[0] and b'name="max_queue_depth"' in chat_form[0]

    assert post(admin, chat_enabled='1', max_queue_depth='12',
                pairs_per_chat='24').status_code == HTTPStatus.FOUND
    assert setting_values(app)['chat_model'] == 'qwen2.5:0.5b'
    assert save_llm(admin, model='gemma3:270m').status_code == HTTPStatus.FOUND
    assert setting_values(app)['chat_enabled'] == '1'
    assert setting_values(app)['chat_max_queue_depth'] == '12'


def test_only_admins_with_csrf_can_save_the_app_wide_template(app):
    reader = sign_in(app, 'reader', 'reader chat password')
    admin = sign_in(app, 'admin', 'admin chat password')
    assert save_llm(reader, model='gemma3:270m').status_code == HTTPStatus.FORBIDDEN
    assert admin.post('/admin/llm/settings', data={'model': 'gemma3:270m'}).status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}


@pytest.mark.parametrize(('task', 'option', 'shared', 'lower', 'higher'), [
    ('rss', 'keep_alive', '120', '0', '150'),
    ('document', 'num_ctx', '4096', '2048', '8192'),
])
def test_tasks_must_match_the_default_models_runtime_settings(app, task, option, shared, lower, higher):
    admin = sign_in(app, 'admin', 'admin chat password')
    form = {'model': 'gemma3:270m', 'model_limit': '2', 'thinking_settings': '1',
            f'default_{option}': shared}
    assert save_llm(admin, **form).status_code == HTTPStatus.FOUND
    before = setting_values(app)
    field = f'{task}_{option}'
    for model, value in (('', lower), ('gemma3:270m', lower), ('', higher)):
        response = save_llm(admin, **form, **{f'{task}_model': model, field: value})
        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert b'must match the App-wide template' in response.data
        assert b'data-notice-stack' in response.data
        assert setting_values(app) == before

    for value in (shared, ''):
        assert save_llm(admin, **form, **{field: value}).status_code == HTTPStatus.FOUND
    assert save_llm(admin, **form, **{f'{task}_model': 'qwen2.5:0.5b',
                                     field: lower}).status_code == HTTPStatus.FOUND
    before = setting_values(app)
    response = save_llm(admin, **{**form, 'model': 'qwen2.5:0.5b'})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == before


def test_changing_shared_runtime_settings_checks_an_existing_override(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    form = dict(model='gemma3:270m', thinking_settings='1')
    assert save_llm(admin, **form, default_keep_alive='30', rss_keep_alive='30').status_code == HTTPStatus.FOUND
    before = setting_values(app)
    response = save_llm(admin, **form, default_keep_alive='120')
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert b'RSS summaries and digests' in response.data
    assert setting_values(app) == before


def test_shared_specialist_model_rejects_conflicting_runtime_settings(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    form = dict(model='gemma3:270m', model_limit='2', thinking_settings='1',
                rss_model='qwen2.5:0.5b', poster_model='qwen2.5:0.5b', rss_num_ctx='4096')
    assert save_llm(admin, **form, poster_num_ctx='2048').status_code == HTTPStatus.BAD_REQUEST
    assert setting_values(app) == {}
    assert save_llm(admin, **form, poster_num_ctx='').status_code == HTTPStatus.FOUND


def test_same_model_generation_settings_can_override_the_template(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    assert save_llm(admin, model='gemma3:270m', thinking_settings='1', default_num_predict='4096',
                    rss_num_predict='256', rss_temperature='0.3',
                    rss_think='', document_think='0').status_code == HTTPStatus.FOUND
    saved = setting_values(app)
    assert saved['chat_rss_num_predict'] == '256'
    assert saved['chat_rss_think'] == '' and saved['chat_document_think'] == '0'


def test_reset_all_advanced_model_options_preserves_other_settings(app, monkeypatch):
    admin = sign_in(app, 'admin', 'admin chat password')
    reader = sign_in(app, 'reader', 'reader chat password')
    path = '/admin/llm/settings/reset'
    advanced = {f'chat_{task}_{option}': value
                for task in ('default', 'rss', 'document', 'poster', 'vision')
                for option, value in [('think', '1'), ('num_predict', '512'), ('temperature', '0.5'),
                                      ('num_ctx', '4096'), ('keep_alive', '60')]}
    preserved = {'chat_model': 'gemma3:270m', 'chat_provider': 'local_ollama',
                 'chat_rss_model': 'qwen2.5:0.5b', 'chat_model_limit': '2', 'chat_enabled': '1',
                 'chat_vision_model': 'gemma3:270m', 'wizard_image_method': 'vision',
                 'wizard_vision_prompt_read': 'Read exactly what is written.'}
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.executemany('INSERT INTO app_settings VALUES (?, ?)', (advanced | preserved).items())
    page = admin.get('/admin/accounts').data
    assert b'action="/admin/llm/settings/reset"' in page and b'Reset all to defaults' in page
    assert reader.post(path, data={'_csrf': csrf(reader)}).status_code == HTTPStatus.FORBIDDEN
    assert admin.post(path).status_code == HTTPStatus.BAD_REQUEST
    assert advanced.items() <= setting_values(app).items()

    def unavailable(*args, **kwargs):
        pytest.fail('Reset must not require model discovery')

    monkeypatch.setattr(app_module, 'list_ollama_models', unavailable)
    for _ in range(2):
        response = admin.post(path, data={'_csrf': csrf(admin), 'model': 'discard-unsaved-selection'})
        assert response.status_code == HTTPStatus.FOUND
        assert response.location.endswith('#llm-settings-section')
    with sqlite3.connect(app.config['DATABASE']) as db:
        saved = dict(db.execute('SELECT key,value FROM app_settings'))
    assert preserved.items() <= saved.items()
    assert not any(saved.get(key) for key in advanced)


def test_keep_alive_accepts_minus_one_and_checks_shared_model_values(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    form = dict(model='gemma3:270m', thinking_settings='1', default_keep_alive='-1')
    assert save_llm(admin, **form, rss_keep_alive='0').status_code == HTTPStatus.BAD_REQUEST
    assert save_llm(admin, **form, rss_keep_alive='').status_code == HTTPStatus.FOUND
    assert setting_values(app)['chat_default_keep_alive'] == '-1'
    page = admin.get('/admin/accounts').data
    assert re.search(rb'name="model_runtime_keep_alive:gemma3:270m"[^>]*min="-1"[^>]*value="-1"', page)


def test_runtime_controls_appear_once_per_model_and_values_follow_the_model(app):
    admin = sign_in(app, 'admin', 'admin chat password')
    first, second = 'gemma3:270m', 'qwen2.5:0.5b'
    form = dict(model=first, model_limit='2', rss_model=second, poster_model=second)
    assert save_llm(admin, **form, thinking_settings='1',
                    default_num_ctx='4096', rss_num_ctx='8192').status_code == HTTPStatus.FOUND
    fields = {f'model_runtime_num_ctx:{first}': '6144', f'model_runtime_num_ctx:{second}': '10240'}
    page = admin.get('/admin/accounts').data
    for model, current in ((first, '4096'), (second, '8192')):
        name = f'name="model_runtime_num_ctx:{model}"'.encode()
        assert page.count(name) == 1
        assert re.search(name + rb'[^>]*value="' + current.encode() + rb'"', page)
    assert not re.search(rb'<input[^>]+name="(?:rss|poster|document|vision)_num_ctx"', page)
    assert b'Context window: 8192; keep-alive: Automatic' in page
    invalid = {**fields, f'model_runtime_num_ctx:{second}': '42'}
    response = save_llm(admin, **form, **invalid, model_runtime_settings='1')
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert re.search(rb'name="model_runtime_num_ctx:qwen2.5:0.5b"[^>]*aria-invalid="true"', response.data)
    assert b'value="10240"' not in admin.get('/admin/accounts').data
    assert save_llm(admin, **{**form, 'model': second, 'rss_model': first},
                    **fields, model_runtime_settings='1').status_code == HTTPStatus.FOUND
    page = admin.get('/admin/accounts').data
    for field, value in fields.items():
        assert re.search(rb'name="' + field.encode() + rb'"[^>]*value="' + value.encode() + rb'"', page)
    assert admin.post('/admin/llm/settings/reset', data={'_csrf': csrf(admin)}).status_code == HTTPStatus.FOUND
    assert b'value="10240"' not in admin.get('/admin/accounts').data
