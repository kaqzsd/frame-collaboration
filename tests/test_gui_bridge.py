import asyncio
import json
import threading
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import admin
from project_worker import desktop, gui_bridge
from project_worker.isolation import IsolationError
from test_project_executors import computer
from test_projects import BASE, WORKER


def test_permission_error_is_not_misreported_as_busy_worker():
    from project_worker.worker import WorkerBusyError
    assert '权限不足' in gui_bridge.error_message(PermissionError('private-path'))
    assert 'private-path' not in gui_bridge.error_message(PermissionError('private-path'))
    assert '窗口正在使用' in gui_bridge.error_message(WorkerBusyError('private-path'))


def test_first_pairing_omits_empty_bearer_header():
    from project_worker.worker import API
    async def verify():
        async def respond(request):
            assert 'authorization' not in request.headers
            return httpx.Response(200, json={'ok': True})
        api = API('https://example.test', '', transport=httpx.MockTransport(respond))
        try:
            await api.call('POST', '/connect', json={'code': 'synthetic'})
        finally:
            await api.close()
    asyncio.run(verify())


def test_gui_pairing_updates_only_authorized_device_and_retry_is_idempotent(app, client):
    admin(client)
    first, second = computer(client), computer(client)
    code = client.post(BASE + '/executors/' + first['id'] + '/pairing').json()['code']
    request = {'code': code, 'nonce': uuid4().hex + uuid4().hex, 'label': '自己的中文电脑'}
    with TestClient(app) as anonymous:
        result = anonymous.post(WORKER + '/connect', json=request)
        assert result.status_code == 200
        assert result.json()['label'] == '自己的中文电脑'
        retry = anonymous.post(WORKER + '/connect', json={**request, 'label': '重放不能改名'})
        assert retry.json() == result.json()
        assert anonymous.post(WORKER + '/connect', json={**request, 'nonce': uuid4().hex * 2}).status_code == 409
    rows = client.get(BASE + '/executors').json()['items']
    assert next(r for r in rows if r['id'] == second['id'])['label'] == second['label']


def test_gui_pair_keeps_nonce_when_response_lost_and_never_returns_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, 'find_codex', lambda: Path('/fake/codex'))
    calls = []
    async def redeem(site, code, nonce, label=None):
        calls.append((site, code, nonce, label))
        if len(calls) == 1:
            raise httpx.ReadError('transport failed')
        return {'executor_id': uuid4().hex, 'label': label, 'token': 'SECRET-BEARER-TOKEN'}
    monkeypatch.setattr(desktop, 'redeem', redeem)
    args = (tmp_path, 'https://example.test/', 'FRAME-' + 'A' * 32, '中文电脑')
    with pytest.raises(httpx.ReadError): desktop.connect_values(*args)
    result = desktop.connect_values(*args)
    assert calls[0] == calls[1]
    assert 'SECRET' not in json.dumps(result)
    assert not (tmp_path / 'pairing-request.json').exists()
    assert json.loads((tmp_path / 'connection-secret.json').read_text())['token'] == 'SECRET-BEARER-TOKEN'


def test_gui_pair_refuses_unresolved_task_without_touching_old_connection(tmp_path, monkeypatch):
    pending = tmp_path / 'work' / uuid4().hex; pending.mkdir(parents=True)
    (pending / 'current.json').write_text('{}')
    (tmp_path / 'connection.json').write_text('original')
    with pytest.raises(IsolationError): desktop.connect_values(tmp_path, 'https://example.test', 'FRAME-' + 'A' * 30, '电脑')
    assert (tmp_path / 'connection.json').read_text() == 'original'


def test_gui_status_and_error_messages_do_not_expose_tokens_or_raw_http(tmp_path):
    (tmp_path / 'connection.json').write_text(json.dumps({'site': 'https://example.test', 'executor_id': uuid4().hex,
        'label': '我的电脑', 'codex_path': '/fake/codex', 'mode': 'native'}))
    (tmp_path / 'connection-secret.json').write_text(json.dumps({'token': 'DO-NOT-EXPOSE'}))
    output = []
    gui_bridge.perform(tmp_path, {'action': 'status'}, threading.Event(), lambda **e: output.append(e))
    assert output[0]['name'] == '我的电脑' and 'DO-NOT-EXPOSE' not in json.dumps(output)
    response = httpx.Response(401, request=httpx.Request('GET', 'https://example.test/?token=SECRET'))
    error = httpx.HTTPStatusError('Bearer SECRET', request=response.request, response=response)
    assert 'SECRET' not in gui_bridge.error_message(error)
    assert 'SECRET' not in gui_bridge.error_message(RuntimeError('SECRET'))


@pytest.mark.asyncio
async def test_gui_device_login_only_exposes_official_url_code_and_binds_local_account(tmp_path, monkeypatch):
    monkeypatch.setattr(gui_bridge, 'find_codex', lambda: Path('/fake/codex'))
    async def verify(*args): return 'fingerprint'
    monkeypatch.setattr(desktop, 'verify_subscription', verify)
    calls = []
    class RPC:
        def __init__(self, *args): self.notifications = []
        async def __aenter__(self): return self
        async def __aexit__(self, *args): calls.append('closed')
        async def request(self, method, params):
            calls.append((method, params))
            self.notifications.append({'method': 'account/login/completed', 'params': {'loginId': 'login-id', 'success': True}})
            return {'type': 'chatgptDeviceCode', 'loginId': 'login-id', 'verificationUrl': gui_bridge.AUTH_URL,
                    'userCode': 'ABCD-1234', 'token': 'NEVER-EXPOSE'}
    output = []
    await gui_bridge.login_subscription(tmp_path, lambda **e: output.append(e), RPC)
    assert calls[0] == ('account/login/start', {'type': 'chatgptDeviceCode'})
    assert output[0]['type'] == 'device_code' and output[0]['url'] == gui_bridge.AUTH_URL
    assert output[-1]['type'] == 'login_complete'
    assert 'NEVER-EXPOSE' not in json.dumps(output) and 'fingerprint' not in json.dumps(output)
    assert json.loads((tmp_path / 'account.json').read_text()) == {'fingerprint': 'fingerprint'}


@pytest.mark.asyncio
async def test_gui_login_rejects_untrusted_auth_url(tmp_path, monkeypatch):
    monkeypatch.setattr(gui_bridge, 'find_codex', lambda: Path('/fake/codex'))
    class RPC:
        def __init__(self, *args): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def request(self, *args):
            return {'type': 'chatgptDeviceCode', 'verificationUrl': 'https://phishing.example/login', 'userCode': 'ABCD-1234'}
    output = []
    with pytest.raises(IsolationError): await gui_bridge.login_subscription(tmp_path, lambda **e: output.append(e), RPC)
    assert output == [] and not (tmp_path / 'account.json').exists()


def test_gui_account_mismatch_preserves_original_binding(tmp_path):
    (tmp_path / 'account.json').write_text(json.dumps({'fingerprint': 'original'}))
    with pytest.raises(IsolationError): gui_bridge.bind_account(tmp_path, 'different')
    assert json.loads((tmp_path / 'account.json').read_text())['fingerprint'] == 'original'


def test_force_cancel_reaches_executor_without_starting_another_task(tmp_path, monkeypatch):
    stop, cancel = threading.Event(), threading.Event()
    seen = []
    def execute(home, args):
        assert not args.stop_requested() and not args.cancel_requested()
        stop.set(); cancel.set()
        assert args.stop_requested() and args.cancel_requested()
        seen.append('cancelled')
    monkeypatch.setattr(desktop, 'execute', execute)
    gui_bridge.perform(tmp_path, {'action': 'run'}, stop, output=lambda **event: None, cancel=cancel)
    assert seen == ['cancelled']
