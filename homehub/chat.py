"""Small clients for local Ollama and trusted remote agent APIs."""
import ipaddress
import json
import logging
import time
from threading import Condition, Thread
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (HTTPRedirectHandler, ProxyHandler, Request,
                            build_opener, urlopen)

from .constants import CHAT_CONTEXT_TOKENS_DEFAULT


OLLAMA_DEFAULT_URL = 'http://127.0.0.1:11434'
OLLAMA_REQUEST_TIMEOUT_SECONDS = 2
OLLAMA_CHAT_TIMEOUT_SECONDS = 900
CHAT_RESPONSE_BYTES_MAXIMUM = 1024 * 1024


class ChatProviderError(Exception):
    """Raised when a configured model service is unavailable or malformed."""


class ChatQueueFull(Exception):
    """Raised when the configured waiting-request limit has been reached."""


class ChatAlreadyPending(Exception):
    """The conversation already has a queued or running request."""


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _open_remote(request, timeout):
    """Keep prompts and bearer tokens at the configured endpoint."""
    return build_opener(ProxyHandler({}), _NoRedirectHandler()).open(request, timeout=timeout)


def validate_chat_endpoint(base_url, *, local_only=False):
    """Accept an origin with an explicit port; require TLS off the private LAN."""
    if not isinstance(base_url, str) or len(base_url) > 255:
        raise ChatProviderError('Enter a valid agent API address and port.')
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname or ''
        port = parsed.port
        address = ipaddress.ip_address(host)
    except (ValueError, TypeError):
        try:
            parsed = urlsplit(base_url)
            host = parsed.hostname or ''
            port = parsed.port
        except (ValueError, TypeError) as exc:
            raise ChatProviderError('Enter a valid agent API address and port.') from exc
        address = None
    if (parsed.scheme not in ('http', 'https') or not host or not port
            or parsed.username or parsed.password or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment):
        raise ChatProviderError('Enter an HTTP or HTTPS agent API origin with a port and no credentials or path.')
    is_loopback = (address.is_loopback if address else host.lower() == 'localhost')
    if local_only and (parsed.scheme != 'http' or not is_loopback):
        raise ChatProviderError('Local Ollama must use an HTTP loopback address.')
    lan_name = host.lower().endswith(('.home.arpa', '.lan', '.local', '.internal'))
    if parsed.scheme == 'http' and not (is_loopback or lan_name or
                                        address is not None and address.is_private):
        raise ChatProviderError('Use HTTPS for an agent API outside the private LAN.')
    return f'{parsed.scheme}://{parsed.netloc}'


def list_ollama_models(base_url=OLLAMA_DEFAULT_URL, *, allow_remote=False):
    """Return available Ollama models from a validated local or remote node."""
    url = validate_chat_endpoint(base_url, local_only=not allow_remote) + '/api/tags'
    try:
        opener = _open_remote if allow_remote else urlopen
        with opener(url, timeout=OLLAMA_REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read(1024 * 1024))
    except (OSError, URLError, TimeoutError, ValueError) as exc:
        raise ChatProviderError('Could not reach Ollama.') from exc
    models = payload.get('models') if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ChatProviderError('Ollama returned an invalid model list.')
    names = []
    for model in models:
        if isinstance(model, dict) and isinstance(model.get('name'), str):
            name = model['name'].strip()
            if name and len(name) <= 128 and name not in names:
                names.append(name)
    return sorted(names, key=str.casefold)


def list_openai_models(base_url, api_key=''):
    """Read model IDs from an OpenAI-compatible agent node."""
    request = Request(validate_chat_endpoint(base_url) + '/v1/models',
                      headers=_api_headers(api_key))
    try:
        with _open_remote(request, timeout=OLLAMA_REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read(CHAT_RESPONSE_BYTES_MAXIMUM))
    except (OSError, URLError, TimeoutError, ValueError) as exc:
        raise ChatProviderError('Could not reach the agent model API.') from exc
    models = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ChatProviderError('The agent API returned an invalid model list.')
    names = {model['id'].strip() for model in models if isinstance(model, dict)
             and isinstance(model.get('id'), str) and 0 < len(model['id'].strip()) <= 128}
    return sorted(names, key=str.casefold)


def _api_headers(api_key=''):
    headers = {'Content-Type': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    return headers


def _stream_response(response, *, kind, on_chunk=None, on_phase=None):
    parts = []
    tool_calls = {}
    used = 0
    finished = False
    last_notification = time.monotonic()
    last_preview = ''
    phase = 'working'
    for raw in response:
        used += len(raw)
        if used > CHAT_RESPONSE_BYTES_MAXIMUM:
            raise ChatProviderError('The model response exceeded the size limit.')
        line = raw.strip()
        if kind == 'openai':
            if not line.startswith(b'data:'):
                continue
            line = line[5:].strip()
            if line == b'[DONE]':
                finished = True
                break
        elif not line:
            continue
        try:
            item = json.loads(line)
            if kind == 'openai':
                choices = item['choices']
                if not choices:
                    continue
                delta = choices[0].get('delta') or {}
                chunk = delta.get('content') or ''
                reasoning = delta.get('reasoning_content') or delta.get('reasoning')
                for call in delta.get('tool_calls') or ():
                    index = call.get('index', len(tool_calls))
                    entry = tool_calls.setdefault(index, {
                        'id': '', 'type': 'function',
                        'function': {'name': '', 'arguments': ''},
                    })
                    if call.get('id'):
                        entry['id'] = call['id']
                    function = call.get('function') or {}
                    entry['function']['name'] += function.get('name') or ''
                    entry['function']['arguments'] += function.get('arguments') or ''
            else:
                message = item.get('message') or {}
                chunk = message.get('content') or ''
                reasoning = message.get('thinking')
                for index, call in enumerate(message.get('tool_calls') or ()):
                    tool_calls[index] = call
                finished = bool(item.get('done'))
                if finished and item.get('done_reason') == 'length':
                    raise ChatProviderError('Ollama reached the generation token limit before finishing.')
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ChatProviderError('The model returned an invalid stream.') from exc
        if not isinstance(chunk, str):
            raise ChatProviderError('The model returned invalid text.')
        started_composing = False
        if on_phase and phase != 'composing':
            if chunk.strip():
                phase = 'composing'
                started_composing = True
                on_phase(phase)
            elif phase == 'working' and isinstance(reasoning, str) and reasoning:
                phase = 'reasoning'
                on_phase(phase)
        if chunk:
            parts.append(chunk)
            if on_chunk and (started_composing or time.monotonic() - last_notification >= 0.2):
                last_preview = ''.join(parts)[:65536]
                on_chunk(last_preview)
                last_notification = time.monotonic()
        if finished:
            break
    if not finished:
        raise ChatProviderError('The model stream ended early.')
    answer = ''.join(parts)
    if on_chunk and answer[:65536] != last_preview:
        on_chunk(answer[:65536])
    return {'content': answer.strip(), 'tool_calls': list(tool_calls.values())}


def _stream_messages(response, *, kind, on_chunk=None):
    return _stream_response(response, kind=kind, on_chunk=on_chunk)['content']


class ChatProvider:
    """Interface for a model provider; remote implementations stay disabled."""

    def complete(self, model, messages):
        raise NotImplementedError


class OllamaProvider(ChatProvider):
    """Native Ollama chat completion against a configured node."""

    def __init__(self, base_url=OLLAMA_DEFAULT_URL, *, allow_remote=False, think=None,
                 options=None, keep_alive=None, format_schema=None):
        self.base_url = validate_chat_endpoint(base_url, local_only=not allow_remote)
        self.allow_remote = allow_remote
        self.think = think
        self.options = dict(options or {})
        self.keep_alive = keep_alive
        self.format_schema = format_schema

    def _request(self, model, messages, tools=None, *, on_chunk=None, on_phase=None, think=None, on_usage=None,
                 on_reply=None):
        if not isinstance(model, str) or not model.strip() or len(model) > 128:
            raise ChatProviderError('Choose a valid installed model.')
        payload = {
            'model': model,
            'messages': messages,
            'stream': on_chunk is not None or on_phase is not None,
        }
        if not self.allow_remote:
            payload['keep_alive'] = 0
            payload['options'] = {'num_ctx': CHAT_CONTEXT_TOKENS_DEFAULT}
        if self.options:
            payload.setdefault('options', {}).update(self.options)
        if self.keep_alive is not None:
            payload['keep_alive'] = self.keep_alive
        if self.format_schema is not None:
            payload['format'] = self.format_schema
        if think is not None:
            payload['think'] = think
        if tools is not None:
            payload['tools'] = tools
        request = Request(
            self.base_url + '/api/chat', data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json'}, method='POST',
        )
        try:
            opener = _open_remote if self.allow_remote else urlopen
            with opener(request, timeout=OLLAMA_CHAT_TIMEOUT_SECONDS) as response:
                if payload['stream']:
                    return _stream_response(response, kind='ollama',
                                            on_chunk=on_chunk, on_phase=on_phase)
                result = json.loads(response.read(CHAT_RESPONSE_BYTES_MAXIMUM))
        except HTTPError as exc:
            unsupported = False
            with exc:
                if think is True and exc.code == 400:
                    try:
                        error = json.loads(exc.read(1024))
                    except (OSError, ValueError):
                        error = None
                    model_name = json.dumps(model, ensure_ascii=False)
                    unsupported = (isinstance(error, dict)
                                   and error.get('error') == f'{model_name} does not support thinking')
            if unsupported:
                # Ollama rejected the option before running inference.
                return self._request(model, messages, tools, on_chunk=on_chunk, on_phase=on_phase,
                                     on_usage=on_usage, on_reply=on_reply)
            raise ChatProviderError('Ollama could not complete the request.') from exc
        except (OSError, URLError, TimeoutError, ValueError) as exc:
            raise ChatProviderError('Ollama could not complete the request.') from exc
        message = result.get('message') if isinstance(result, dict) else None
        if on_usage and isinstance(result, dict):
            on_usage(result.get('prompt_eval_count'), result.get('eval_count'))
        if on_reply and isinstance(message, dict):
            on_reply(message.get('content'), message.get('thinking'))
        if isinstance(result, dict) and result.get('done_reason') == 'length':
            raise ChatProviderError('Ollama reached the generation token limit before finishing.')
        if not isinstance(message, dict) or not isinstance(message.get('content'), str):
            raise ChatProviderError('Ollama returned an invalid chat response.')
        tool_calls = message.get('tool_calls', [])
        if not isinstance(tool_calls, list):
            raise ChatProviderError('Ollama returned invalid tool calls.')
        return message

    def complete(self, model, messages, *, on_chunk=None, on_phase=None, on_usage=None, on_reply=None):
        return self.complete_message(
            model, messages, on_chunk=on_chunk, on_phase=on_phase, on_usage=on_usage, on_reply=on_reply,
        )['content'].strip()

    def complete_message(self, model, messages, tools=None, *, on_chunk=None, on_phase=None, on_usage=None,
                         on_reply=None):
        """Return a validated assistant message, optionally with tool calls."""
        return self._request(model, messages, tools, on_chunk=on_chunk, on_phase=on_phase,
                             think=self.think, on_usage=on_usage, on_reply=on_reply)


class OpenAICompatibleProvider(ChatProvider):
    """OpenAI-compatible chat API on a trusted agent node."""

    def __init__(self, base_url, *, api_key=''):
        self.base_url = validate_chat_endpoint(base_url)
        self.api_key = api_key

    def _request(self, model, messages, tools=None, *, on_chunk=None, on_phase=None, on_usage=None, on_reply=None):
        if not isinstance(model, str) or not model.strip() or len(model) > 128:
            raise ChatProviderError('Choose a valid available model.')
        payload = {'model': model, 'messages': messages,
                   'stream': on_chunk is not None or on_phase is not None}
        if tools is not None:
            payload['tools'] = tools
        request = Request(self.base_url + '/v1/chat/completions',
                          data=json.dumps(payload).encode(),
                          headers=_api_headers(self.api_key), method='POST')
        try:
            with _open_remote(request, timeout=OLLAMA_CHAT_TIMEOUT_SECONDS) as response:
                if payload['stream']:
                    return _stream_response(response, kind='openai',
                                            on_chunk=on_chunk, on_phase=on_phase)
                result = json.loads(response.read(CHAT_RESPONSE_BYTES_MAXIMUM))
        except (OSError, URLError, TimeoutError, ValueError) as exc:
            raise ChatProviderError('The agent API could not complete the request.') from exc
        usage = result.get('usage') if isinstance(result, dict) else None
        if on_usage and isinstance(usage, dict):
            on_usage(usage.get('prompt_tokens'), usage.get('completion_tokens'))
        try:
            message = result['choices'][0]['message']
        except (KeyError, IndexError, TypeError) as exc:
            raise ChatProviderError('The agent API returned an invalid chat response.') from exc
        if on_reply and isinstance(message, dict):
            on_reply(message.get('content'), message.get('reasoning_content') or message.get('reasoning'))
        if (not isinstance(message, dict)
                or not isinstance(message.get('content'), (str, type(None)))
                or not isinstance(message.get('tool_calls', []), list)):
            raise ChatProviderError('The agent API returned an invalid chat response.')
        return {'content': message.get('content') or '',
                'tool_calls': message.get('tool_calls', [])}

    def complete(self, model, messages, *, on_chunk=None, on_phase=None, on_usage=None, on_reply=None):
        return self._request(model, messages, on_chunk=on_chunk, on_phase=on_phase,
                             on_usage=on_usage, on_reply=on_reply)['content'].strip()

    def complete_message(self, model, messages, tools=None, *, on_chunk=None, on_phase=None):
        return self._request(model, messages, tools, on_chunk=on_chunk, on_phase=on_phase)


class ChatRequestQueue:
    """A lazy, single-worker in-process queue with admin-first FIFO ordering."""

    def __init__(self, processor):
        self._processor = processor
        self._condition = Condition()
        self._pending = []
        self._active = None
        self._tracked = {}
        self._completed = []
        self._sequence = 0
        self._worker = None
        self._digest = None

    def enqueue(self, job, *, max_waiting):
        with self._condition:
            chat_key = job.get('chat_key')
            if chat_key is not None:
                latest = self._latest_job(chat_key)
                if latest and latest['status'] in ('queued', 'running'):
                    raise ChatAlreadyPending(latest['id'])
            if self._digest is not None:
                max_waiting = min(max_waiting, 1)
            background = bool(job.get('background'))
            waiting = sum(bool(item.get('background')) == background for item in self._pending)
            if waiting >= (1 if background else max_waiting):
                raise ChatQueueFull
            self._sequence += 1
            queued = dict(job, status='queued', sequence=self._sequence, error='')
            job_id = queued['id']
            self._tracked[job_id] = queued
            self._pending.append(queued)
            self._ensure_worker()
            self._condition.notify_all()
            return job_id

    def _ensure_worker(self):
        if self._worker is None:
            self._worker = Thread(target=self._run, name='homehub-chat-worker', daemon=True)
            self._worker.start()

    def schedule_digest(self, run):
        with self._condition:
            if self._digest is None:
                self._digest = run
                self._ensure_worker()

    def digest_pending(self):
        with self._condition:
            return self._digest is not None

    def _latest_job(self, chat_key):
        return next((job for job in reversed(self._tracked.values())
                     if job.get('chat_key') == chat_key), None)

    def latest_for_chat(self, chat_key):
        with self._condition:
            job = self._latest_job(chat_key)
            if job and job['status'] != 'complete':
                return {key: job[key] for key in ('id', 'status', 'error')}
            return None

    def _ordered_pending(self):
        return sorted(self._pending, key=lambda job: (
            bool(job.get('background')), not job['is_admin'], job['sequence']))

    def _run(self):
        while True:
            with self._condition:
                digest = self._digest
                if digest is None and not self._pending:
                    self._worker = None
                    self._condition.notify_all()
                    return
                if digest is None:
                    job = self._ordered_pending()[0]
                    self._pending.remove(job)
                    self._active = job
                    job['status'] = 'running'
                    self._condition.notify_all()
            if digest is not None:
                try:
                    digest()
                except Exception:
                    logging.getLogger(__name__).error('Scheduled RSS digest batch failed.')
                finally:
                    with self._condition:
                        self._digest = None
                        self._condition.notify_all()
                continue
            try:
                result = self._processor(job)
                error = ''
                status = 'complete'
            except Exception as exc:  # Keep one failed model call from stopping the queue.
                result = None
                error = str(exc)[:256] or 'The model request failed.'
                status = 'failed'
            with self._condition:
                job.update(result=result, status=status, error=error)
                self._active = None
                job.pop('partial_text', None)
                job.pop('working_phase', None)
                self._completed.append(job['id'])
                while len(self._completed) > 256:
                    expired_id = self._completed.pop(0)
                    self._tracked.pop(expired_id, None)
                self._condition.notify_all()

    def status(self, job_id):
        with self._condition:
            job = self._tracked.get(job_id)
            if job is None:
                return None
            position = None
            status = job['status']
            running = status == 'running'
            if running:
                position = 0
            elif status == 'queued':
                position = next((index for index, queued in enumerate(
                    self._ordered_pending(), start=1) if queued['id'] == job_id), None)
            return {
                'id': job['id'], 'owner_id': job.get('owner_id'),
                'conversation_id': job.get('conversation_id'),
                'chat_key': job.get('chat_key'),
                'status': status, 'queue_position': position,
                'result': job.get('result'), 'error': job.get('error', ''),
                'partial_text': job.get('partial_text', '') if running else '',
                'working_phase': job.get('working_phase', 'working') if running else None,
                'waiting_for_digest': status == 'queued' and self._digest is not None,
            }

    def update_partial(self, job_id, text):
        with self._condition:
            job = self._tracked.get(job_id)
            if job is not None and job['status'] == 'running':
                job['partial_text'] = text[:65536]

    def update_phase(self, job_id, phase):
        with self._condition:
            job = self._tracked.get(job_id)
            if job is not None and job['status'] == 'running':
                job['working_phase'] = phase
                if phase == 'working':
                    job.pop('partial_text', None)

    def position(self, job_id):
        details = self.status(job_id)
        return details['queue_position'] if details else None

    def wait_idle(self, timeout):
        with self._condition:
            return self._condition.wait_for(
                lambda: not self._pending and self._active is None and self._digest is None,
                timeout=timeout)
