"""Portable offline acceptance test for the distributed Windows runner. No account or website needed."""
import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from uuid import uuid4

from .executor import CodexExecutor
from .isolation import atomic_json, read_regular
from .native import NativeWorkspace
from .native_files import archive, check_name
from .worker import worker_lock


async def exercise(root):
    w = NativeWorkspace(root / 'worker', uuid4().hex, uuid4().hex, uuid4().hex)
    w.preflight()
    assert w.turn_policy == {'type': 'dangerFullAccess'}
    assert 'OPENAI_API_KEY' not in w.environment()
    data = '中文文件与空格路径测试'.encode()
    (w.output / '成果.txt').write_bytes(data)
    with zipfile.ZipFile(io.BytesIO(archive(w.output))) as z:
        assert z.read('成果.txt') == data
    atomic_json(root / 'test.json', {'status': 'passed'})
    assert json.loads(read_regular(root / 'test.json', 100))['status'] == 'passed'
    for name in ('../x', 'NUL.txt', 'x:y', 'name.'):
        try:
            check_name(name)
        except RuntimeError:
            pass
        else:
            raise AssertionError('unsafe filename accepted')
    lock_script = root / 'lock.py'
    lock_script.write_text('from pathlib import Path\nfrom project_worker.worker import worker_lock\n'
                           'import sys\nwith worker_lock(Path(sys.argv[1])): pass\n')
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent))
    with worker_lock(w.root):
        locked = subprocess.run([sys.executable, str(lock_script), str(w.root)], env=env, capture_output=True)
        assert locked.returncode != 0
    child_file = root / 'child.pid'
    fake = root / 'fake_codex.py'
    fake.write_text('''import json, os, subprocess, sys, time
from pathlib import Path
for line in sys.stdin:
    m = json.loads(line)
    if 'id' not in m: continue
    method = m['method']
    result = {}
    if method == 'account/read': result = {'account': {'type': 'chatgpt'}}
    if method == 'thread/start': result = {'thread': {'id': 'synthetic-thread'}}
    if method == 'turn/start':
        assert not (Path(os.environ['CODEX_HOME']) / 'auth.json').exists()
        assert m['params']['sandboxPolicy'] == {'type': 'dangerFullAccess'}
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        Path(sys.argv[1]).write_text(str(child.pid))
        result = {'turn': {'id': 'synthetic-turn'}}
    print(json.dumps({'id': m['id'], 'result': result}), flush=True)
    if method == 'turn/start': time.sleep(120)
''')
    w.command = lambda argv: [sys.executable, str(fake), str(child_file)]
    w.stage_auth = lambda source: (w.codex / 'auth.json').write_text('synthetic-not-a-credential')
    async def heartbeat():
        pass
    try:
        await CodexExecutor(root / 'unused', timeout=4).run(w, {
            'title': 'offline', 'kind': 'tool', 'brief': 'synthetic',
            'version': 0, 'input_seq': 0, 'messages': []}, heartbeat, lambda pid: None)
        raise AssertionError('timeout expected')
    except asyncio.TimeoutError:
        pass
    assert child_file.exists(), 'fake protocol did not reach task execution'
    assert not (w.codex / 'auth.json').exists()
    pid = int(child_file.read_text())
    if os.name == 'nt':
        import ctypes as c
        from ctypes import wintypes as wt
        kernel = c.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wt.HANDLE, c.POINTER(wt.DWORD)]
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if handle:
            try:
                code = wt.DWORD()
                assert kernel.GetExitCodeProcess(handle, c.byref(code)) and code.value != 259
            finally:
                kernel.CloseHandle(handle)
    else:
        result = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
        assert result.returncode != 0 or result.stdout.strip().startswith('Z')
    return {'file_roundtrip': True, 'single_controller_lock': True, 'native_protocol': True,
            'task_timeout': True, 'child_process_stopped': True, 'temporary_credentials_removed': True}


def main():
    report = {'system': sys.platform, 'python': sys.version.split()[0], 'network_used': False,
              'model_called': False, 'personal_credentials_read': False, 'os_isolation': False}
    try:
        with tempfile.TemporaryDirectory(prefix='frame-selftest-中文 ') as path:
            report.update(asyncio.run(exercise(Path(path).resolve())))
        report['result'] = 'passed'
    except Exception as exc:
        report.update(result='failed', error_type=type(exc).__name__)
    target = Path('windows-selftest-report.json')
    atomic_json(target, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print('报告已保存到 windows-selftest-report.json；不包含连接码或登录信息。')
    return 0 if report['result'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
