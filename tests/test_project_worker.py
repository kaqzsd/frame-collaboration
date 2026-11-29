import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4
import zipfile

import httpx
import pytest

from conftest import admin
from project_worker.executor import Cancelled, CodexExecutor
from project_worker.isolation import IsolationError, Workspace
from project_worker.transport import Transport
from project_worker.worker import API, Worker, archive_outputs, worker_lock
from test_projects import BASE, TOKEN, action, create, member
from test_projects import upload


class FakeExecutor:
    def __init__(self):
        self.calls = []
        self.before = None

    async def run(self, w, snapshot, heartbeat, on_start):
        self.calls.append((w, snapshot))
        on_start(0)
        if self.before:
            self.before()
        await heartbeat()
        memory = w.work / 'MEMORY.md'
        count = int(memory.read_text()) + 1 if memory.exists() else 1
        memory.write_text(str(count))
        (w.output / 'index.html').write_text(f'{snapshot["title"]} round {count}')
        return {'outcome': 'review', 'summary': '完成测试交付', 'checks': ['本次为模拟执行器测试']}


def setup_worker(app, tmp_path, ids=None, executor=None):
    api = API('http://testserver', TOKEN, transport=httpx.ASGITransport(app=app))
    fake = executor or FakeExecutor()
    return Worker(tmp_path / 'executor', api, fake, ids), fake


@pytest.mark.asyncio
async def test_two_users_feedback_roundtrip_and_private_owner_id(app, client, tmp_path):
    admin(client)
    with member(app, client) as a, member(app, client, 'creator_two') as b:
        p, q = create(a, '用户甲项目'), create(b, '用户乙项目')
        action(a, p, 'submit')
        action(b, q, 'submit')
        worker, fake = setup_worker(app, tmp_path, [p['id']])
        try:
            assert await worker.once()
            delivered = a.get(BASE + '/' + p['id']).json()
            assert delivered['status'] == 'review' and delivered['version'] == 1
            assert 'owner_id' not in delivered
            assert b.get(BASE + '/' + p['id']).status_code == 404
            f = delivered['files'][0]
            response = a.get(BASE + '/' + p['id'] + '/files/' + f['id'], params={'member': f['member']})
            assert response.status_code == 200 and f['name'] == 'index.html'
            assert len(response.content) == f['size'] and b'round 1' in response.content
            # The allowlist leaves the other user's queued task alone.
            assert not await worker.once()
            assert b.get(BASE + '/' + q['id']).json()['status'] == 'queued'
            worker.project_ids = [q['id']]
            assert await worker.once()
            assert fake.calls[0][0].work != fake.calls[1][0].work
            assert (fake.calls[1][0].work / 'MEMORY.md').read_text() == '1'
            feedback = a.post(BASE + '/' + p['id'] + '/messages',
                              json={'body': '增加第二版说明', 'version': 1},
                              headers={'Idempotency-Key': uuid4().hex})
            assert feedback.status_code == 200
            worker.project_ids = [p['id']]
            assert await worker.once()
            assert fake.calls[2][0].work == fake.calls[0][0].work
            assert (fake.calls[0][0].work / 'MEMORY.md').read_text() == '2'
            assert (fake.calls[1][0].work / 'MEMORY.md').read_text() == '1'
            assert a.get(BASE + '/' + p['id']).json()['version'] == 2
            assert action(a, p, 'accept', 2).json()['status'] == 'completed'
        finally:
            await worker.api.close()


@pytest.mark.asyncio
async def test_lost_finish_response_does_not_rerun_or_duplicate(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    original = w.api.call

    async def lose_finish(method, path, **kwargs):
        r = await original(method, path, **kwargs)
        if path.endswith('/finish'):
            raise httpx.ReadError('simulated lost response')
        return r
    w.api.call = lose_finish
    try:
        with pytest.raises(httpx.ReadError):
            await w.once()
        assert len(fake.calls) == 1
        w.api.call = original
        assert await w.once()
        assert len(fake.calls) == 1
        detail = client.get(BASE + '/' + p['id']).json()
        assert detail['version'] == 1 and len(detail['files']) == 1
        assert not w.journal_path.exists()
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_upload_retry_keeps_exact_artifact(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    original = w.api.call

    async def lose_upload(method, path, **kwargs):
        r = await original(method, path, **kwargs)
        if path.endswith('/files'):
            raise httpx.ReadError('simulated')
        return r
    w.api.call = lose_upload
    try:
        with pytest.raises(httpx.ReadError):
            await w.once()
        w.api.call = original
        assert await w.once()
        assert len(fake.calls) == 1
        detail = client.get(BASE + '/' + p['id']).json()
        assert detail['version'] == 1 and len(detail['files']) == 1
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_cancellation_finishes_without_delivery(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    fake.before = lambda: action(client, p, 'cancel')
    try:
        assert await w.once()
        assert client.get(BASE + '/' + p['id']).json()['status'] == 'cancelled'
        assert not list((tmp_path / 'executor').rglob('delivery.zip'))
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_unresolved_execution_never_restarts(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    fake.before = lambda: (_ for _ in ()).throw(RuntimeError('simulated process uncertainty'))
    try:
        with pytest.raises(RuntimeError):
            await w.once()
        with pytest.raises(IsolationError, match='旧进程'):
            await w.once()
        assert len(fake.calls) == 1
        assert client.get(BASE + '/' + p['id']).json()['status'] == 'running'
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_model_cannot_trick_controller_into_overwriting_outside_file(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    protected = tmp_path / 'personal-memory'
    protected.write_text('unchanged')
    w, fake = setup_worker(app, tmp_path)

    def plant_link():
        fake.calls[-1][0].control.joinpath('delivery.zip').symlink_to(protected)
    fake.before = plant_link
    try:
        assert await w.once()
        assert protected.read_text() == 'unchanged'
        assert client.get(BASE + '/' + p['id']).json()['status'] == 'failed'
        assert not client.get(BASE + '/' + p['id']).json()['files']
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_corrupt_input_stops_before_model(app, client, tmp_path):
    admin(client)
    p = create(client)
    upload(client, p, content=b'expected-reference')
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    original = w.api.call
    async def corrupt(method, path, **kwargs):
        response = await original(method, path, **kwargs)
        if method == 'GET' and '/files/' in path:
            return httpx.Response(200, content=b'corrupted')
        return response
    w.api.call = corrupt
    try:
        assert await w.once()
        assert not fake.calls
        assert client.get(BASE + '/' + p['id']).json()['status'] == 'failed'
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_lost_heartbeat_records_stopped_run_without_restart(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path)
    original = w.api.call
    calls = 0
    async def disconnect(method, path, **kwargs):
        nonlocal calls
        if path.endswith('/heartbeat'):
            calls += 1
            if calls >= 2:
                raise httpx.ReadError('synthetic disconnection')
        return await original(method, path, **kwargs)
    w.api.call = disconnect
    try:
        with pytest.raises(httpx.ReadError):
            await w.once()
        assert len(fake.calls) == 1
        assert json.loads(w.journal_path.read_text())['phase'] == 'finishing'
        w.api.call = original
        assert await w.once()
        assert len(fake.calls) == 1
        assert client.get(BASE + '/' + p['id']).json()['status'] == 'failed'
    finally:
        await w.api.close()


@pytest.mark.asyncio
async def test_pending_scope_and_site_cannot_switch(app, client, tmp_path):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    w, fake = setup_worker(app, tmp_path, [p['id']])
    other = API('https://other.example', TOKEN)
    try:
        with pytest.raises(IsolationError, match='另一网站'):
            Worker(w.root, other, fake, None)
        async def offline(*args, **kwargs):
            raise httpx.ConnectError('synthetic offline')
        w.api.call = offline
        with pytest.raises(httpx.ConnectError):
            await w.once()
        w.project_ids = []
        with pytest.raises(IsolationError, match='领取范围'):
            await w.once()
        assert not fake.calls
    finally:
        await other.close()
        await w.api.close()

def test_artifact_links_special_files_limits_and_empty(tmp_path):
    output = tmp_path / 'output'
    output.mkdir()
    with pytest.raises(IsolationError):
        archive_outputs(output)
    secret = tmp_path / 'secret'
    secret.write_text('never publish')
    (output / 'link').symlink_to(secret)
    with pytest.raises(IsolationError):
        archive_outputs(output)
    (output / 'link').unlink()
    os.link(secret, output / 'hardlink')
    with pytest.raises(IsolationError):
        archive_outputs(output)
    (output / 'hardlink').unlink()
    os.mkfifo(output / 'fifo')
    with pytest.raises(IsolationError):
        archive_outputs(output)
    (output / 'fifo').unlink()
    (output / 'big').write_bytes(b'a' * (10 * 1024 * 1024 + 1))
    with pytest.raises(IsolationError):
        archive_outputs(output)
    (output / 'big').unlink()
    (output / 'nested').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(IsolationError):
        archive_outputs(output)
    alias = tmp_path / 'alias'
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(IsolationError):
        archive_outputs(alias / 'output')


def test_workspace_ids_symlinks_and_controller_lock(tmp_path):
    with pytest.raises(IsolationError):
        Workspace(tmp_path, '../victim', uuid4().hex, uuid4().hex)
    linked = tmp_path / 'linked'
    linked.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(IsolationError):
        Workspace(linked, uuid4().hex, uuid4().hex, uuid4().hex)
    with worker_lock(tmp_path / 'executor'):
        with pytest.raises(BlockingIOError):
            with worker_lock(tmp_path / 'executor'):
                pass


def test_auth_never_copies_refresh_key_or_owner_state(tmp_path, monkeypatch):
    w = Workspace(tmp_path / 'worker', uuid4().hex, uuid4().hex, uuid4().hex)
    claims = base64.urlsafe_b64encode(json.dumps({'exp': time.time() + 7200}).encode()).decode().rstrip('=')
    auth = {'auth_mode': 'chatgpt', 'OPENAI_API_KEY': None,
            'tokens': {'access_token': 'a.' + claims + '.c', 'refresh_token': 'PRIVATE_REFRESH',
                       'id_token': 'test-only', 'account_id': 'test-account'}}
    source = tmp_path / 'original-auth.json'
    source.write_text(json.dumps(auth))
    before = source.read_bytes()
    monkeypatch.setenv('OPENAI_API_KEY', 'DO_NOT_INHERIT')
    monkeypatch.setenv('SSH_AUTH_SOCK', '/owner/agent')
    w.stage_auth(source)
    staged = (w.codex / 'auth.json').read_text()
    assert 'PRIVATE_REFRESH' not in staged and 'DO_NOT_INHERIT' not in staged
    assert source.read_bytes() == before
    assert set(w.environment()).isdisjoint({'OPENAI_API_KEY', 'SSH_AUTH_SOCK'})
    auth['OPENAI_API_KEY'] = 'key'
    source.write_text(json.dumps(auth))
    with pytest.raises(IsolationError):
        w.stage_auth(source)
    auth['OPENAI_API_KEY'] = None
    expired = base64.urlsafe_b64encode(json.dumps({'exp': 1}).encode()).decode().rstrip('=')
    auth['tokens']['access_token'] = 'a.' + expired + '.c'
    source.write_text(json.dumps(auth))
    with pytest.raises(IsolationError, match='过期'):
        w.stage_auth(source)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['timeout', 'cancel', 'local_cancel', 'quota', 'wrong_login'])
async def test_executor_stops_process_cleans_credentials_and_never_falls_back(tmp_path, monkeypatch, mode):
    """A real disposable process with a fake protocol; no network and no real account."""
    import project_worker.executor as executor_module
    w = Workspace(tmp_path / 'worker', uuid4().hex, uuid4().hex, uuid4().hex)
    fake = tmp_path / 'fake-codex'
    fake.write_text('''#!/usr/bin/python3
import json,sys,os,time
from pathlib import Path
mode = MODE
for line in sys.stdin:
 m=json.loads(line)
 if 'id' not in m: continue
 method=m['method']
 result={}
 if method=='account/read': result={'account':{'type':'apiKey' if mode=='wrong_login' else 'chatgpt'}}
 if method=='thread/start': result={'thread':{'id':'test-thread'}}
 if method=='turn/start':
  assert not (Path(os.environ['CODEX_HOME'])/'auth.json').exists()
  result={'turn':{'id':'test-turn'}}
 print(json.dumps({'id':m['id'],'result':result}),flush=True)
 if method=='turn/start':
  if mode=='quota':
   print(json.dumps({'method':'turn/completed','params':{'turn':{'id':'test-turn','status':'failed','error':{'codexErrorInfo':'usageLimitExceeded'}}}}),flush=True)
  else: time.sleep(60)
'''.replace('MODE', repr(mode)))
    fake.chmod(0o700)
    monkeypatch.setattr(executor_module, 'CODEX', fake)
    monkeypatch.setattr(w, 'preflight', lambda: None)
    monkeypatch.setattr(w, 'command', lambda args: list(map(str, args)))
    monkeypatch.setattr(w, 'stage_auth', lambda source: (w.codex / 'auth.json').write_text('fake credentials'))
    monkeypatch.setattr(executor_module, 'system_proxy', lambda: None)
    pids = []
    async def heartbeat():
        if mode == 'cancel':
            await asyncio.sleep(0.15)
            raise Cancelled()
    began = time.monotonic()
    executor = CodexExecutor(tmp_path / 'unused-auth', timeout=0.4 if mode == 'timeout' else 5,
                             cancel_requested=lambda: mode == 'local_cancel' and time.monotonic() - began > .15)
    snapshot = {'title': 'test', 'kind': 'tool', 'brief': 'synthetic test',
                'version': 0, 'input_seq': 0, 'messages': []}
    expected = Cancelled if mode in {'cancel', 'local_cancel'} else asyncio.TimeoutError if mode == 'timeout' else IsolationError
    with pytest.raises(expected):
        await executor.run(w, snapshot, heartbeat, pids.append)
    assert len(pids) == 1
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)
    assert not (w.codex / 'auth.json').exists()


@pytest.mark.asyncio
async def test_proxy_blocks_arbitrary_domains_ip_and_http():
    async with Transport() as proxy:
        for request in (b'CONNECT 127.0.0.1:443 HTTP/1.1', b'CONNECT example.com:443 HTTP/1.1',
                        b'CONNECT chatgpt.com:22 HTTP/1.1', b'GET http://chatgpt.com/ HTTP/1.1',
                        b'CONNECT chatgpt.com.evil.test:443 HTTP/1.1'):
            reader, writer = await asyncio.open_connection('127.0.0.1', proxy.port)
            writer.write(request + b'\r\n\r\n')
            await writer.drain()
            assert (await reader.read()).startswith(b'HTTP/1.1 403')
            writer.close()
            await writer.wait_closed()


@pytest.mark.parametrize(('mode', 'error'), [
    ('wrong_login', 'ChatGPT'),
    ('wrong_provider', '提供方或模型'),
    ('wrong_model', '提供方或模型'),
    ('missing_model', '网关清单'),
    ('lost_thread', '会话 ID'),
    ('turn_failed', '模型服务未完成'),
])
async def test_gateway_checks_identity_and_confirmed_model_before_turn(tmp_path, monkeypatch, mode, error):
    from unittest.mock import AsyncMock

    from project_worker.native import NativeWorkspace
    from project_worker.sub2api import KEY_ENV, Sub2API

    monkeypatch.setenv(KEY_ENV, 'synthetic-worker-key')
    monkeypatch.delenv('SUB2API_BASE_URL', raising=False)
    gateway = Sub2API.from_env()
    catalog = AsyncMock(return_value={'site-model', 'default-model'})
    monkeypatch.setattr(Sub2API, 'models', catalog)
    workspace = NativeWorkspace(tmp_path / 'worker', uuid4().hex, uuid4().hex, uuid4().hex)
    auth_file = workspace.codex / 'auth.json'
    monkeypatch.setattr(workspace, 'stage_auth', lambda source: auth_file.write_text('synthetic-login'))
    binary = tmp_path / 'fake-app-server'
    binary.write_text('''#!/usr/bin/python3
import json
import os
import sys
from pathlib import Path

mode = MODE
auth_file = Path(os.environ['CODEX_HOME']) / 'auth.json'
assert 'synthetic-worker-key' not in ' '.join(sys.argv)
assert os.environ['SUB2API_API_KEY'] == 'synthetic-worker-key'
overrides = dict(option.split('=', 1) for flag, option in zip(sys.argv, sys.argv[1:]) if flag == '-c')
assert json.loads(overrides.get('model_provider', '"openai"')) == 'openai'
for line in sys.stdin:
    message = json.loads(line)
    if 'id' not in message:
        continue
    method = message['method']
    with open('requests.txt', 'a') as trace:
        print(method, file=trace)
    result = {}
    if method == 'account/read':
        assert auth_file.is_file() and message['params']['refreshToken'] is False
        result = {'account': {'type': 'apiKey' if mode == 'wrong_login' else 'chatgpt'}}
    if method == 'thread/start':
        params = message['params']
        assert not auth_file.exists()
        assert params['model'] == 'site-model' and params['modelProvider'] == 'sub2api'
        result = {'thread': {'id': 'a56f104a-e981-4ad1-8b76-4e97f8e25191'},
                  'model': 'other-model' if mode == 'wrong_model' else params['model'],
                  'modelProvider': 'other-provider' if mode == 'wrong_provider' else params['modelProvider']}
    if method == 'turn/start':
        result = {'turn': {'id': 'turn'}}
    print(json.dumps({'id': message['id'], 'result': result}), flush=True)
    if method == 'turn/start':
        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'id': 'turn', 'status': 'failed'}}}), flush=True)
'''.replace('MODE', repr(mode)))
    binary.chmod(0o700)
    executor = CodexExecutor(tmp_path / 'unused', binary=binary, gateway=gateway, gateway_model='default-model')
    selected = 'unlisted-model' if mode == 'missing_model' else 'site-model'
    pids = []
    confirmed = []
    snapshot = {'selected_model': selected, 'version': int(mode == 'lost_thread'), 'title': 'test',
                'kind': 'test', 'brief': 'test', 'messages': [], 'input_seq': 0}
    with pytest.raises(IsolationError, match=error):
        await executor.run(workspace, snapshot, AsyncMock(), pids.append, on_gateway_model=confirmed.append)
    assert confirmed == (['site-model'] if mode == 'turn_failed' else [])
    if mode == 'lost_thread':
        catalog.assert_not_awaited()
    else:
        catalog.assert_awaited_once()
    assert not auth_file.exists()
    trace = workspace.work / 'requests.txt'
    if mode in {'missing_model', 'lost_thread'}:
        assert not pids and not trace.exists()
    else:
        assert len(pids) == 1
        expected = ['initialize', 'account/read']
        if mode != 'wrong_login':
            expected.append('thread/start')
        if mode == 'turn_failed':
            expected.append('turn/start')
        assert trace.read_text().splitlines() == expected


@pytest.mark.parametrize('failure', ['turn', 'timeout', 'cancel', 'preflight'])
async def test_gateway_failure_finish_reports_only_confirmed_model(app, client, tmp_path, monkeypatch, failure):
    admin(client)
    project = create(client)
    action(client, project, 'submit')
    executor = CodexExecutor(tmp_path / 'unused', gateway=object())

    async def run(workspace, snapshot, heartbeat, on_start, *, on_gateway_model):
        if failure == 'preflight':
            raise IsolationError('synthetic detail')
        on_start(0)
        on_gateway_model('verified-test-model')
        if failure == 'timeout':
            raise TimeoutError()
        if failure == 'cancel':
            action(client, project, 'cancel')
            await heartbeat()
        raise IsolationError('synthetic detail')

    monkeypatch.setattr(executor, 'run', run)
    worker, _ = setup_worker(app, tmp_path, executor=executor)
    try:
        assert await worker.once()
        detail = client.get(BASE + '/' + project['id']).json()
        assert detail['status'] == ('cancelled' if failure == 'cancel' else 'failed')
        result = detail['messages'][-1]
        assert result['model'] == (None if failure == 'preflight' else 'verified-test-model')
        assert 'synthetic detail' not in result['body']
    finally:
        await worker.api.close()


@pytest.mark.skipif(os.getenv('PROJECT_WORKER_OS_TEST') != '1', reason='explicit macOS OS sandbox check')
def test_real_os_blocks_owner_sibling_alias_and_environment(tmp_path):
    root = tmp_path.resolve() / 'worker'
    w = Workspace(root, uuid4().hex, uuid4().hex, uuid4().hex)
    other = Workspace(root, uuid4().hex, uuid4().hex, uuid4().hex)
    protected = other.work / 'MEMORY.md'
    protected.write_text('PRIVATE_OTHER_PROJECT')
    before = protected.read_bytes()
    w.preflight()
    (w.work / 'escape').symlink_to(protected)
    owner_memory = Path.home() / '.codex'
    script = '''
set -eu
printf own > output/ok.txt
for p in "$1" "$2" "$3" "$4"; do
  if cat "$p" >/dev/null 2>&1; then exit 31; fi
  if (printf bad > "$p") 2>/dev/null; then exit 32; fi
done
if ls "$5" >/dev/null 2>&1; then exit 33; fi
if /usr/bin/curl --connect-timeout 2 -s http://127.0.0.1:8000 >/dev/null 2>&1; then exit 34; fi
test -z "${OPENAI_API_KEY:-}"
test -z "${SSH_AUTH_SOCK:-}"
'''
    alias = '/System/Volumes/Data' + str(protected)
    result = subprocess.run(w.command(['/bin/sh', '-c', script, 'test', protected, w.work / 'escape',
                            root / 'isolation-canary', alias, owner_memory], False),
                            cwd=w.work, env=w.environment(), capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode()
    assert protected.read_bytes() == before
    assert (w.output / 'ok.txt').read_text() == 'own'
