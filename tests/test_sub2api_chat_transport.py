import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
from pydantic import SecretStr
import pytest

from remote_platform import sub2api_chat as chat


KEY = 'synthetic-chat-gateway-key'
MODEL = 'unit-chat-model'
MESSAGES = [{'role': 'assistant', 'content': '你好'},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': '继续'}]}]


@pytest.fixture
def settings():
    return SimpleNamespace(sub2api_api_key=SecretStr(KEY), sub2api_base_url=chat.API_ROOT, sub2api_model=MODEL)


def use_gateway(monkeypatch, handler):
    client = httpx.AsyncClient

    def create(**options):
        assert options['follow_redirects'] is False and options['trust_env'] is False
        return client(**options, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(chat.httpx, 'AsyncClient', create)


def frame(value):
    return 'data: ' + json.dumps(value, ensure_ascii=False) + '\n\n'


def completed(text=None):
    output = [] if text is None else [{'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}]
    return frame({'type': 'response.completed', 'response': {'output': output, 'status': 'completed'}})


def stream(data):
    return httpx.Response(200, content=data.encode(), headers={'Content-Type': 'text/event-stream; charset=utf-8'})


async def test_chat_posts_only_server_options_and_uses_terminal_text(settings, monkeypatch):
    def reply(req):
        assert req.method == 'POST' and str(req.url) == chat.API_ROOT + '/responses'
        assert req.headers['Authorization'] == 'Bearer ' + KEY
        payload = json.loads(req.content)
        assert payload['model'] == MODEL and payload['stream'] is True and payload['store'] is False
        assert payload['input'] == MESSAGES and 'tools' not in payload and KEY not in req.content.decode()
        return stream(frame({'type': 'response.output_text.delta', 'delta': '早'}) + completed('早安'))

    use_gateway(monkeypatch, reply)
    assert await chat.request_reply(settings, MESSAGES) == '早安'


@pytest.mark.parametrize('role, content', [('developer', '使用中文。'), ('system', [
    {'type': 'input_text', 'text': '使用中文。'},
])])
async def test_initial_directive_sent_once(settings, monkeypatch, role, content):
    def reply(req):
        body = json.loads(req.content)
        assert body['instructions'] == '使用中文。' and body['input'] == MESSAGES
        return stream(completed('你好'))

    use_gateway(monkeypatch, reply)
    messages = [{'role': role, 'content': content}, *MESSAGES]
    assert await chat.request_reply(settings, messages) == '你好'
    assert len(messages) == len(MESSAGES) + 1


async def test_multiline_fragmented_sse_accepts_text_deltas_on_completion(settings, monkeypatch):
    class SplitLines(httpx.AsyncByteStream):
        async def __aiter__(self):
            data = (': heartbeat\r\nevent: response.output_text.delta\r\n'
                    'data: {\r\ndata: "delta": "中文"}\r\n\r\n' + completed()).encode()
            for byte in data:
                yield bytes([byte])

    use_gateway(monkeypatch, lambda req: httpx.Response(200, stream=SplitLines(),
                                                       headers={'Content-Type': 'text/event-stream'}))
    assert await chat.request_reply(settings, MESSAGES) == '中文'


@pytest.mark.parametrize('payload', [
    frame({'type': 'response.output_text.delta', 'delta': 'partial'}),
    'data: [DONE]\n\n' + completed('too late'),
    completed('no delimiter').rstrip('\n'), completed(), completed(KEY),
    frame({'type': 'response.failed', 'error': {'message': KEY}}),
    frame({'type': 'response.incomplete', 'error': {'message': KEY}}),
    frame({'type': 'response.completed', 'response': {'status': 'failed', 'output': []}}),
    frame({'type': 'response.completed', 'response': {'status': 'completed', 'output': 'wrong'}}),
    frame({'type': 'response.output_text.delta', 'delta': ['not text']}),
    'event: response.failed\ndata: {"type":"response.completed"}\n\n',
    'data: [' + KEY + '\n\n',
])
async def test_invalid_or_unfinished_streams_fail_safely(settings, monkeypatch, payload):
    use_gateway(monkeypatch, lambda req: stream(payload))
    with pytest.raises(chat.Sub2APIError) as error:
        await chat.request_reply(settings, MESSAGES)
    assert KEY not in str(error.value)


@pytest.mark.parametrize('url', [
    'http://sub2api.zuichenji.cn/v1', 'https://elsewhere.example/v1',
    'https://sub2api.zuichenji.cn:8443/v1', 'https://elsewhere.example@sub2api.zuichenji.cn/v1',
    chat.API_ROOT + '?key=' + KEY, chat.API_ROOT + '#fragment', 'https://sub2api.zuichenji.cn/keys',
])
async def test_rejects_unauthorized_destination_before_request(settings, monkeypatch, url):
    settings.sub2api_base_url = url
    use_gateway(monkeypatch, lambda req: pytest.fail('unexpected outbound request'))
    with pytest.raises(chat.Sub2APIError) as error:
        await chat.request_reply(settings, MESSAGES)
    assert KEY not in str(error.value)


async def test_gateway_redirect_and_body_are_never_replayed_or_logged(settings, monkeypatch, caplog):
    urls = []

    def redirect(req):
        urls.append(str(req.url))
        return httpx.Response(307, headers={'Location': 'https://elsewhere.example/' + KEY}, content=KEY)

    use_gateway(monkeypatch, redirect)
    with caplog.at_level(logging.INFO), pytest.raises(chat.Sub2APIError, match='HTTP 307') as error:
        await chat.request_reply(settings, MESSAGES)
    assert urls == [chat.API_ROOT + '/responses']
    assert KEY not in str(error.value) and KEY not in caplog.text


@pytest.mark.parametrize('limit', ['STREAM_LIMIT', 'EVENT_LIMIT', 'TEXT_LIMIT'])
async def test_bounded_stream(settings, monkeypatch, limit):
    event = frame({'type': 'response.output_text.delta', 'delta': 'abcd'})
    use_gateway(monkeypatch, lambda req: stream(event + completed()))
    monkeypatch.setattr(chat, limit, 1)
    with pytest.raises(chat.Sub2APIError):
        await chat.request_reply(settings, MESSAGES)


async def test_total_timeout_is_sanitized(settings, monkeypatch):
    async def slow(req):
        await asyncio.sleep(1)
        return stream(completed('too late'))

    monkeypatch.setattr(chat, 'REQUEST_SECONDS', 0.01)
    use_gateway(monkeypatch, slow)
    with pytest.raises(chat.Sub2APIError, match='超时'):
        await chat.request_reply(settings, MESSAGES)


@pytest.mark.parametrize('data, allowed', [
    ([{'id': MODEL}], True), ([{'id': MODEL, 'output_modalities': ['text', 'image']}], True),
    ([{'id': MODEL, 'output_modalities': ['image']}], False), ([{'id': 'other-model'}], False),
    ('invalid', False),
])
async def test_model_preflight_checks_authenticated_catalog(settings, monkeypatch, data, allowed):
    def catalog(req):
        assert req.method == 'GET' and str(req.url) == chat.API_ROOT + '/models'
        assert req.headers['Authorization'] == 'Bearer ' + KEY
        return httpx.Response(200, json={'data': data})

    use_gateway(monkeypatch, catalog)
    if allowed:
        await chat.verify_model(settings)
    else:
        with pytest.raises(chat.Sub2APIError):
            await chat.verify_model(settings)
