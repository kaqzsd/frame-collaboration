import asyncio
import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from conftest import admin
from project_worker import __main__ as runner
from project_worker import native
from project_worker.worker import API
from test_project_executors import assigned_member, computer
from test_project_worker import FakeExecutor
from test_projects import BASE, action, create


@pytest.mark.asyncio
@pytest.mark.parametrize('stop_before_claim', [True, False])
async def test_gui_stop_preserves_current_delivery_and_never_claims_next_project(app, client, tmp_path, monkeypatch, stop_before_claim):
    admin(client)
    machine = computer(client)
    with assigned_member(app, client, machine, 'gui_stop') as friend:
        projects = [create(friend), create(friend)]
        for p in projects: action(friend, p, 'submit')
        login = tmp_path / 'login.json'
        claims = base64.urlsafe_b64encode(json.dumps({'exp': time.time() + 7200}).encode()).decode().rstrip('=')
        login.write_text(json.dumps({'auth_mode': 'chatgpt', 'tokens': {'access_token': 'test.' + claims + '.test'}}))
        token = tmp_path / 'token'; token.write_text(machine['token'])
        api = API('http://testserver', machine['token'], transport=httpx.ASGITransport(app=app))
        stop = asyncio.Event(); progress = []
        fake = FakeExecutor(); original = fake.run
        async def run_then_stop(*args):
            stop.set()
            return await original(*args)
        fake.run = run_then_stop
        monkeypatch.setattr(runner, 'API', lambda *a: api)
        monkeypatch.setattr(runner, 'CodexExecutor', lambda *a, **k: fake)
        monkeypatch.setattr(native, 'find_codex', lambda *a: Path('synthetic.exe'))
        monkeypatch.setattr(native, 'validate_binary', lambda *a: None)
        async def before_poll():
            if stop_before_claim: stop.set()
        args = SimpleNamespace(root=tmp_path / 'worker', auth_source=login, token_file=token, execution_mode='native',
            codex_path=None, site='http://testserver', executor_id=machine['id'], timeout=30,
            all_projects=True, project_id=None, max_jobs=100, max_polls=1, poll_seconds=5,
            until_stopped=True, before_poll=before_poll, stop_requested=stop.is_set,
            progress=lambda **event: progress.append(event))
        await asyncio.wait_for(runner.run(args), 5)
        assert len(fake.calls) == (0 if stop_before_claim else 1)
        details = [friend.get(BASE + '/' + p['id']).json() for p in projects]
        assert sorted(p['version'] for p in details) == ([0, 0] if stop_before_claim else [0, 1])
        assert sum(p['status'] == 'queued' for p in details) == (2 if stop_before_claim else 1)
        assert not (args.root / 'current.json').exists()
        assert all(p['executor']['state'] == 'stopped' for p in details)


@pytest.mark.asyncio
async def test_keep_open_recovers_lost_reply_without_duplicate_then_stops_cleanly(app, client, tmp_path, monkeypatch):
    admin(client)
    machine = computer(client)
    with assigned_member(app, client, machine, 'keep_open') as friend:
        project = create(friend); action(friend, project, 'submit')
        root = tmp_path / 'worker'
        login = tmp_path / 'dedicated-login.json'
        claims = base64.urlsafe_b64encode(json.dumps({'exp': time.time() + 7200}).encode()).decode().rstrip('=')
        login.write_text(json.dumps({'auth_mode': 'chatgpt', 'tokens': {'access_token': 'test.' + claims + '.test'}}))
        token = tmp_path / 'controller-token'; token.write_text(machine['token'])
        api = API('http://testserver', machine['token'], transport=httpx.ASGITransport(app=app))
        call = api.call
        observed = {'claims': 0, 'lost': False, 'presence': [], 'before_poll': 0}
        recovered_and_waiting = asyncio.Event()
        async def simulate_loss(method, path, **kwargs):
            response = await call(method, path, **kwargs)
            if path == '/presence': observed['presence'].append(kwargs['json']['state'])
            if path.endswith('/finish') and not observed['lost']:
                observed['lost'] = True
                raise httpx.ReadError('synthetic response lost after server commit')
            if path == '/claim':
                observed['claims'] += 1
                if observed['claims'] >= 4: recovered_and_waiting.set()
            return response
        api.call = simulate_loss
        fake = FakeExecutor()
        monkeypatch.setattr(runner, 'API', lambda *a: api)
        monkeypatch.setattr(runner, 'CodexExecutor', lambda *a, **k: fake)
        monkeypatch.setattr(native, 'find_codex', lambda *a: Path('synthetic.exe'))
        monkeypatch.setattr(native, 'validate_binary', lambda *a: None)
        async def before_poll(): observed['before_poll'] += 1
        args = SimpleNamespace(root=root, auth_source=login, token_file=token, execution_mode='native',
            codex_path=None, site='http://testserver', executor_id=machine['id'], timeout=30,
            all_projects=False, project_id=[project['id']], max_jobs=1, max_polls=1,
            poll_seconds=0.001, until_stopped=True, before_poll=before_poll)
        task = asyncio.create_task(runner.run(args))
        try:
            await asyncio.wait_for(recovered_and_waiting.wait(), 5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
        assert len(fake.calls) == 1
        assert observed['claims'] >= 4 and observed['before_poll'] >= 3
        assert observed['presence'] == ['ready', 'stopped']
        assert not (root / 'current.json').exists()
        assert len(list((root / 'receipts').glob('*.json'))) == 1
        detail = friend.get(BASE + '/' + project['id']).json()
        assert detail['version'] == 1 and len(detail['files']) == 1
        assert detail['executor']['state'] == 'stopped'
