import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from project_worker import desktop
from project_worker.isolation import IsolationError


def test_local_pair_retries_keep_nonce_and_never_persist_pair_code(tmp_path, monkeypatch):
    code = 'FRAME-synthetic-test-connection-code'
    monkeypatch.setattr('builtins.input', lambda _: '')
    monkeypatch.setattr(desktop.getpass, 'getpass', lambda _: code)
    monkeypatch.setattr(desktop, 'find_codex', lambda: Path('C:/official/codex.exe'))
    attempts = []
    async def failed(site, value, nonce):
        attempts.append(nonce)
        raise httpx.ConnectError('synthetic interruption')
    monkeypatch.setattr(desktop, 'redeem', failed)
    with pytest.raises(httpx.ConnectError):desktop.connect(tmp_path)
    persisted = (tmp_path / 'pairing-request.json').read_text()
    assert code not in persisted
    assert hashlib.sha256(code.encode()).hexdigest() in persisted
    async def success(site, value, nonce):
        assert nonce == attempts[0]
        return {'executor_id': 'computer-a', 'label': 'My PC', 'token': 'synthetic-bearer'}
    monkeypatch.setattr(desktop, 'redeem', success)
    desktop.connect(tmp_path)
    assert not (tmp_path / 'pairing-request.json').exists()
    assert json.loads((tmp_path / 'connection.json').read_text())['executor_id'] == 'computer-a'
    assert 'synthetic-bearer' not in (tmp_path / 'connection.json').read_text()
    assert json.loads((tmp_path / 'connection-secret.json').read_text())['token'] == 'synthetic-bearer'


def test_pairing_refuses_to_overwrite_unresolved_work(tmp_path, monkeypatch):
    pending = tmp_path / 'work' / 'computer-a'; pending.mkdir(parents=True)
    (pending / 'current.json').write_text('{}')
    monkeypatch.setattr('builtins.input', lambda _: pytest.fail('must stop before asking for new connection'))
    with pytest.raises(IsolationError, match='未确认结束'):desktop.connect(tmp_path)


@pytest.mark.asyncio
async def test_presence_is_backward_compatible_and_contains_no_login_data(monkeypatch):
    calls = []
    feature = []
    class FakeAPI:
        def __init__(self, site, token):pass
        async def call(self, method, path, **kwargs):
            calls.append((method, path, kwargs))
            return SimpleNamespace(json=lambda: {'features': feature})
        async def close(self):pass
    monkeypatch.setattr(desktop, 'API', FakeAPI)
    await desktop.presence('https://example.test', 'site-token', 'checked')
    assert len(calls) == 1
    feature.append('presence')
    await desktop.presence('https://example.test', 'site-token', 'ready')
    assert calls[-1] == ('POST', '/presence', {'json': {'state': 'ready'}})


def test_setup_can_finish_without_starting_jobs(tmp_path, monkeypatch):
    (tmp_path / 'connection.json').write_text(json.dumps({'label': 'PC', 'site': 'https://example.test', 'executor_id': 'pc', 'mode': 'native', 'codex_path': 'codex.exe'}))
    (tmp_path / 'connection-secret.json').write_text(json.dumps({'token': 'synthetic-only'}))
    async def identity(*args): return {'executor_id': 'pc', 'protocol': 2}
    monkeypatch.setattr(desktop, 'identity', identity)
    answers = iter(['', 'n'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    monkeypatch.setattr(desktop, 'find_codex', lambda _: Path('codex.exe'))
    monkeypatch.setattr(desktop, 'login', lambda *a, **kw: None)
    monkeypatch.setattr(desktop, 'check', lambda _: None)
    monkeypatch.setattr(desktop, 'execute', lambda *a: pytest.fail('user chose not to start'))
    desktop.setup(tmp_path)
