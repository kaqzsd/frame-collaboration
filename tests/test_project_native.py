import io
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
import zipfile

import httpx
import pytest

from conftest import admin
from project_worker.desktop import identity
from project_worker.isolation import IsolationError
from project_worker.native import NativeWorkspace
from project_worker.native_files import archive, check_name, read
from project_worker.worker import API, Worker
from test_project_executors import assigned_member, computer
from test_project_worker import FakeExecutor
from test_projects import BASE, action, create, upload
from tools.package_project_worker import build


@pytest.mark.asyncio
async def test_native_two_computers_deliver_feedback_and_keep_memories_separate(app, client, tmp_path):
    admin(client)
    a, b = computer(client, '甲'), computer(client, '乙')
    owner_memory = tmp_path / 'personal-memory.txt'
    owner_memory.write_text('personal-state-stays-the-same')
    with assigned_member(app, client, a, 'alpha') as ca, assigned_member(app, client, b, 'beta') as cb:
        pa, pb = create(ca, '甲项目'), create(cb, '乙项目')
        for c, p in ((ca, pa), (cb, pb)):
            assert upload(c, p, name='reference.txt').status_code == 201
            action(c, p, 'submit')
        workers = [Worker(tmp_path / ('电脑 ' + str(i)), API('http://testserver', m['token'],
                    transport=httpx.ASGITransport(app=app)), FakeExecutor(), None,
                    workspace_factory=NativeWorkspace) for i, m in enumerate((a, b))]
        wa, wb = workers
        try:
            assert await wa.once() and await wb.once()
            assert not await wa.once()
            assert ca.post(BASE + '/' + pa['id'] + '/messages', json={'body': '增加第二版说明', 'version': 1},
                           headers={'Idempotency-Key': uuid4().hex}).status_code == 200
            assert await wa.once()
            assert len(wa.executor.calls) == 2 and len(wb.executor.calls) == 1
            assert (wa.executor.calls[0][0].work / 'MEMORY.md').read_text() == '2'
            assert (wb.executor.calls[0][0].work / 'MEMORY.md').read_text() == '1'
            detail = ca.get(BASE + '/' + pa['id']).json()
            file = next(f for f in detail['files'] if f['version'] == 2)
            content = ca.get(BASE + '/' + pa['id'] + '/files/' + file['id']).content
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                assert z.namelist() == ['index.html']
                assert 'round 2' in z.read('index.html').decode()
            assert action(ca, pa, 'accept', 2).status_code == 200
            assert owner_memory.read_text() == 'personal-state-stays-the-same'
        finally:
            for w in workers:
                await w.api.close()


def test_native_explicit_policy_clean_environment_and_windows_safe_archive(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-do-not-inherit')
    monkeypatch.setenv('SSH_AUTH_SOCK', 'synthetic-socket')
    w = NativeWorkspace(tmp_path, uuid4().hex, uuid4().hex, uuid4().hex)
    assert w.native and w.turn_policy == {'type': 'dangerFullAccess'}
    w.preflight()
    env = w.environment()
    assert env['HOME'] != str(Path.home()) and env['CODEX_HOME'] == str(w.codex)
    assert not {'OPENAI_API_KEY', 'SSH_AUTH_SOCK'} & env.keys()
    config = dict(x.split('=', 1) for x in w.config_args()[1::2])
    assert config['memories.generate_memories'] == config['memories.use_memories'] == 'false'
    assert config['sandbox_mode'] == '"danger-full-access"'
    assert config['web_search'] == '"live"'
    assert not any(x.startswith('permissions.') for x in config)
    with pytest.raises(IsolationError):
        archive(w.output)
    (w.output / 'hello.txt').write_text('hello')
    (w.output / 'link.txt').symlink_to(w.output / 'hello.txt')
    with pytest.raises(IsolationError):
        archive(w.output)
    (w.output / 'link.txt').unlink()
    os.link(w.output / 'hello.txt', w.output / 'hard.txt')
    with pytest.raises(IsolationError):
        read(w.output / 'hello.txt', 100)
    for name in ('../escape', 'x:y', 'CON', 'NUL.txt', 'LPT1.pdf', 'tail.', 'x\\y'):
        with pytest.raises(IsolationError):
            check_name(name)


def test_distribution_is_allowlisted_and_contains_no_runtime_or_local_state(tmp_path):
    target = tmp_path / 'windows.zip'
    result = build(target)
    assert result['contains_credentials'] is False
    with zipfile.ZipFile(target) as z:
        assert {'01-install.cmd', '02-configure.cmd', '03-login.cmd', '04-check.cmd', '05-start.cmd', '06-selftest.cmd'} <= set(z.namelist())
        assert not any(x.endswith(('auth.json', 'connection-secret.json')) or 'runtime/' in x or '.env' in x for x in z.namelist())
        manifest = json.loads(z.read('manifest.json'))
        assert set(manifest['files']) == set(z.namelist()) - {'manifest.json'}
        assert b'wsl.exe' not in z.read('Install.ps1')


def test_windows_runtime_uses_existing_system_proxy_without_inheriting_personal_state(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import project_worker.native as native
    inherited = {'SystemRoot': 'C:\\Windows', 'SystemDrive': 'C:',
                 'ProgramData': 'C:\\ProgramData', 'ALLUSERSPROFILE': 'C:\\ProgramData',
                 'USERPROFILE': 'C:\\Users\\owner', 'CODEX_HOME': 'personal-codex',
                 'OPENAI_API_KEY': 'synthetic-secret', 'HTTP_PROXY': 'http://secret:secret@example.test'}
    monkeypatch.setattr(native, 'os', SimpleNamespace(name='nt', environ=inherited))
    w = native.NativeWorkspace(tmp_path, uuid4().hex, uuid4().hex, uuid4().hex)
    env = w.environment()
    assert env['ProgramData'] == 'C:\\ProgramData' and env['SystemDrive'] == 'C:'
    assert env['CODEX_HOME'] == str(w.codex) and env['USERPROFILE'] == str(w.home)
    assert not {'OPENAI_API_KEY', 'HTTP_PROXY'} & env.keys()
    settings = dict(x.split('=', 1) for x in w.config_args()[1::2])
    assert settings['features.respect_system_proxy'] == 'true'
    assert settings['memories.use_memories'] == 'false'
    assert inherited['CODEX_HOME'] == 'personal-codex'


def test_distribution_bootstraps_database_without_source_checkout(tmp_path):
    target = tmp_path / 'windows.zip'
    build(target)
    extracted = tmp_path / 'unpacked'
    with zipfile.ZipFile(target) as z:
        z.extractall(extracted)
    script = ('import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); '
              'from remote_platform.app import create_app; from remote_platform.config import Settings; '
              'app=create_app(Settings(data_dir=Path(sys.argv[2]), origin="http://testserver", '
              'upload_min_free=0, worker_token="", project_worker_token="", _env_file=None)); '
              'app.state.db.engine.dispose()')
    result = subprocess.run([sys.executable, '-I', '-c', script, str(extracted), str(tmp_path / 'data')],
                            cwd=extracted, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_desktop_rejects_old_site_or_owner_global_token(monkeypatch):
    import project_worker.desktop as desktop
    class FakeAPI:
        def __init__(self, *args):
            pass

        async def call(self, *args):
            return httpx.Response(200, json={'protocol': 2, 'executor_id': None})

        async def close(self):
            pass
    monkeypatch.setattr(desktop, 'API', FakeAPI)
    with pytest.raises(IsolationError):
        await identity('https://example.com', 'synthetic')


@pytest.mark.asyncio
async def test_optional_windows_demo_uses_only_local_website_and_two_rounds(tmp_path):
    from project_worker.local_demo import exercise
    class DemoExecutor:
        async def run(self, w, snapshot, heartbeat, on_start):
            on_start(0)
            await heartbeat()
            version = snapshot['version'] + 1
            (w.output / 'index.html').write_text(f'<h1>Windows Test v{version}</h1>', encoding='utf-8')
            (w.work / 'MEMORY.md').write_text('NATIVE_WIN_123', encoding='utf-8')
            return {'outcome': 'review', 'summary': 'synthetic local acceptance', 'checks': []}
    source = tmp_path / 'synthetic-login.json'
    source.write_text('synthetic-not-a-real-credential')
    report = await exercise(tmp_path / 'demo', source, None, executor=DemoExecutor())
    assert report['result'] == 'passed' and report['completed_rounds'] == 2
    assert report['production_accessed'] is False and report['model'] == 'synthetic_test'
    assert report['temporary_credentials_removed'] and report['login_source_unchanged']
    assert (tmp_path / 'demo' / 'delivery-v2.html').is_file()


def test_windows_app_codex_discovery_without_touching_login_state(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import project_worker.native as native
    system = tmp_path / 'Windows'
    powershell = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    powershell.parent.mkdir(parents=True)
    powershell.touch()
    installed = tmp_path / 'Official Desktop App'
    binary = installed / 'app/resources/codex.exe'
    binary.parent.mkdir(parents=True)
    binary.touch()
    monkeypatch.setattr(native, 'os', SimpleNamespace(name='nt', environ={'SYSTEMROOT': str(system)}))
    monkeypatch.setattr(native, 'shutil', SimpleNamespace(which=lambda name: None))
    monkeypatch.setattr(native, 'subprocess', SimpleNamespace(run=lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout=json.dumps([str(installed)])), TimeoutExpired=TimeoutError))
    assert native.find_codex() == binary
    assert native.find_codex(str(binary)) == binary
    with pytest.raises(IsolationError):
        native.find_codex(str(tmp_path / 'codex.cmd'))


@pytest.mark.parametrize('device_auth', [False, True])
def test_desktop_login_keeps_subscription_state_separate(tmp_path, monkeypatch, device_auth):
    from types import SimpleNamespace
    import project_worker.desktop as desktop
    home = tmp_path / 'worker-data'
    home.mkdir()
    binary = tmp_path / 'standalone-codex.exe'
    binary.touch()
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-do-not-inherit')
    monkeypatch.setenv('SSH_AUTH_SOCK', 'synthetic-do-not-inherit')
    monkeypatch.setattr(desktop, 'find_codex', lambda path: Path(path))
    monkeypatch.setattr(desktop, 'account_binding', lambda path: 'synthetic-account-fingerprint')
    monkeypatch.setattr(desktop, 'network_config_args', lambda: ['-c', 'features.respect_system_proxy=true'])
    calls = []
    def run(command, *, env):
        calls.append((command, env))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(desktop.subprocess, 'run', run)
    desktop.login(home, device_auth=device_auth, codex_path=str(binary))
    command, env = calls[0]
    assert ('--device-auth' in command) == device_auth
    assert 'forced_login_method="chatgpt"' in command
    assert 'features.respect_system_proxy=true' in command
    assert env['CODEX_HOME'] == str(home / 'login/codex')
    assert env['USERPROFILE'] == str(home / 'login')
    assert not {'OPENAI_API_KEY', 'SSH_AUTH_SOCK'} & env.keys()
    assert json.loads((home / 'runtime.json').read_text())['codex_path'] == str(binary)
    assert json.loads((home / 'account.json').read_text())['fingerprint'] == 'synthetic-account-fingerprint'


def test_desktop_login_launch_failure_does_not_bind_account(tmp_path, monkeypatch):
    import project_worker.desktop as desktop
    monkeypatch.setattr(desktop, 'find_codex', lambda path: Path(path))
    def denied(*args, **kwargs):
        raise PermissionError('synthetic WindowsApps launch restriction')
    monkeypatch.setattr(desktop.subprocess, 'run', denied)
    with pytest.raises(IsolationError, match='官方独立 CLI'):
        desktop.login(tmp_path, device_auth=True, codex_path=str(tmp_path / 'codex.exe'))
    assert not (tmp_path / 'account.json').exists()
