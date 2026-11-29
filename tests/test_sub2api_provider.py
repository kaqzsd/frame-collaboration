import logging

import httpx
import pytest

from project_worker.isolation import IsolationError
from project_worker.sub2api import DEFAULT_BASE_URL, KEY_ENV, Sub2API


TOKEN = 'unit-test-sub2api-credential'


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv(KEY_ENV, TOKEN)
    monkeypatch.delenv('SUB2API_BASE_URL', raising=False)
    return Sub2API.from_env()


def mock_gateway(monkeypatch, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


def test_provider_is_scoped_to_child_environment(gateway):
    args = gateway.config_args()
    assert args[::2] == ['-c'] * 6
    assert set(args[1::2]) == {
        'model_providers.sub2api.name="Sub2API"',
        f'model_providers.sub2api.base_url="{DEFAULT_BASE_URL}"',
        f'model_providers.sub2api.env_key="{KEY_ENV}"', 'model_providers.sub2api.wire_api="responses"',
        'model_providers.sub2api.requires_openai_auth=false', 'model_providers.sub2api.supports_websockets=false',
    }
    assert TOKEN not in repr(gateway) and TOKEN not in str(args)
    assert gateway.environment() == {KEY_ENV: TOKEN}
    assert gateway.host == 'sub2api.zuichenji.cn'


@pytest.mark.parametrize('value', ['', 'two words', 'bad\r\nvalue', 'invalid密钥'])
def test_bad_key_has_sanitized_error(monkeypatch, value):
    monkeypatch.setenv(KEY_ENV, value)
    with pytest.raises(IsolationError, match=KEY_ENV) as err:
        Sub2API.from_env()
    assert not value or value not in str(err.value)


@pytest.mark.parametrize('url', [
    'http://unit.example/v1', 'https://unit.example:8443/v1', f'https://{TOKEN}@unit.example/v1',
    f'https://unit.example/v1?api_key={TOKEN}', f'https://unit.example/{TOKEN}', 'https://unit.example/v1?',
    'https://unit.example/v1#', 'https://unit.example/keys', 'https://unit.example/v1/responses',
    'https://unit.example/v1/../keys', 'https://unit.example\n/v1', 'https://unit.example\\@other.example/v1',
])
def test_bad_gateway_url_is_rejected_without_echo(monkeypatch, gateway, url):
    monkeypatch.setenv('SUB2API_BASE_URL', url)
    with pytest.raises(IsolationError, match='SUB2API_BASE_URL') as err:
        Sub2API.from_env()
    assert TOKEN not in str(err.value)


async def test_lists_model_ids_at_configured_prefix(monkeypatch, gateway):
    monkeypatch.setenv('SUB2API_BASE_URL', 'https://Unit.Example:443/tenant/v1/')
    gateway = Sub2API.from_env()

    def handle(request):
        assert str(request.url) == 'https://unit.example/tenant/v1/models'
        assert request.headers['Authorization'] == 'Bearer ' + TOKEN
        return httpx.Response(200, json={'object': 'list', 'data': [
            {'id': 'unit/alpha', 'output_modalities': ['text']}, {'id': 'unit/alpha'},
            {'id': 'unit-beta'}, {'id': 'unit-image', 'output_modalities': ['image']},
        ]})

    mock_gateway(monkeypatch, handle)
    assert await gateway.models() == {'unit/alpha', 'unit-beta'}


@pytest.mark.parametrize('payload', [
    {}, [], {'data': {}}, {'object': 'error', 'data': []}, {'data': [None]}, {'data': [{'id': 3}]},
    {'data': [{'id': 'bad id'}]}, {'data': [{'id': TOKEN}]}, {'data': [{'id': 'ok', 'output_modalities': 'text'}]},
])
async def test_invalid_models_never_reach_caller(monkeypatch, gateway, payload):
    mock_gateway(monkeypatch, lambda req: httpx.Response(200, json=payload))
    with pytest.raises(IsolationError, match='格式无效') as err:
        await gateway.models()
    assert TOKEN not in str(err.value)


@pytest.mark.parametrize('status', [307, 401, 503])
async def test_error_status_and_redirect_do_not_expose_gateway_content(monkeypatch, gateway, caplog, status):
    requests = []

    def handle(request):
        requests.append(request.url)
        return httpx.Response(status, headers={'Location': f'https://other.example/{TOKEN}'}, text=TOKEN)

    mock_gateway(monkeypatch, handle)
    with caplog.at_level(logging.INFO), pytest.raises(IsolationError, match=f'HTTP {status}') as err:
        await gateway.models()
    assert len(requests) == 1
    assert TOKEN not in str(err.value) and TOKEN not in caplog.text


async def test_transport_error_is_sanitized(monkeypatch, gateway):
    def handle(request):
        raise httpx.ConnectError(TOKEN)

    mock_gateway(monkeypatch, handle)
    with pytest.raises(IsolationError, match='连接') as err:
        await gateway.models()
    assert TOKEN not in str(err.value)
