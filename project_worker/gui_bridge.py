"""Private stdin/stdout protocol for the Chinese Windows UI. Never log raw RPC or credentials."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import tempfile
from types import SimpleNamespace
from uuid import uuid4

import httpx

from . import desktop
from .isolation import IsolationError, atomic_json, read_regular, safe_directory
from .native import NativeWorkspace, find_codex, network_config_args
from .processes import ProcessTree, launch_command, release_process
from .worker import worker_lock

AUTH_URL = 'https://auth.openai.com/codex/device'


def emit(**event):
    sys.__stdout__.write(json.dumps(event, ensure_ascii=False) + '\n')
    sys.__stdout__.flush()


def error_message(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return {400: '连接码无效或已过期，请在网站重新生成电脑连接码。',
                401: '网站已撤销旧电脑连接，请填写新的连接码重新连接。',
                403: '这台电脑未获准接单，请在网站检查用户和电脑权限。',
                409: '电脑正在被使用或连接码已使用，请先停止旧接单窗口，再重新生成连接码。',
                429: '操作太频繁，请稍后重试。'}.get(exc.response.status_code, '网站暂时不可用，请稍后点击「检查连接」。')
    if isinstance(exc, (httpx.TransportError, TimeoutError)):
        return '网络连接超时或中断。请检查本机网络和现有系统代理，再重试。'
    if isinstance(exc, IsolationError):
        return str(exc)
    if isinstance(exc, BlockingIOError):
        return '已有接单或检查窗口正在使用这台电脑。请等检查结束，或先停止旧接单窗口。'
    if isinstance(exc, PermissionError):
        return '本机专用目录读写权限不足。请用当前 Windows 账户运行「安装 / 修复环境」，完成后普通打开助手。'
    return '操作未完成。请先点击「安装 / 修复环境」和「检查连接」；未显示任何登录凭据。'


def bind_account(home, fingerprint):
    old = home / 'account.json'
    if old.exists() and json.loads(read_regular(old, 4096))['fingerprint'] != fingerprint:
        raise IsolationError('登录账号与原绑定不同，已停止。请使用原账号，不能混用他人的任务和记忆。')
    atomic_json(old, {'fingerprint': fingerprint})


class LoginConnection:
    def __init__(self, home, binary):
        self.home, self.binary = home, binary
        self.number = 0
        self.notifications = []

    async def __aenter__(self):
        w = NativeWorkspace(self.home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex)
        login_home = safe_directory(self.home / 'login')
        env = w.environment()
        env.update({'HOME': str(login_home), 'USERPROFILE': str(login_home),
                    'CODEX_HOME': str(safe_directory(login_home / 'codex'))})
        self.process = await asyncio.create_subprocess_exec(*launch_command([
            str(self.binary), 'app-server', '--strict-config', *network_config_args(),
            '-c', 'forced_login_method="chatgpt"', '-c', 'cli_auth_credentials_store="file"']),
            env=env, cwd=login_home, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=2 * 1024 * 1024)
        try:
            self.tree = ProcessTree(self.process)
            await release_process(self.process)
            await self.request('initialize', {'clientInfo': {'name': 'frame_gui', 'version': '1.0.0'}})
            await self.send({'method': 'initialized'})
            return self
        except BaseException:
            if hasattr(self, 'tree'):
                await self.tree.stop()
            else:
                if self.process.returncode is None:
                    self.process.kill()
                await self.process.wait()
            raise

    async def __aexit__(self, *args):
        await self.tree.stop()

    async def send(self, message):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        await self.process.stdin.drain()

    async def message(self, timeout=45):
        line = await asyncio.wait_for(self.process.stdout.readline(), timeout)
        if not line:
            raise IsolationError('官方登录程序已关闭，请重新点击「登录 ChatGPT」。')
        value = json.loads(line)
        if 'id' in value and 'method' in value:
            await self.send({'id': value['id'], 'error': {'code': -32601, 'message': 'Not enabled during login'}})
        return value

    async def request(self, method, params):
        self.number += 1
        number = self.number
        await self.send({'id': number, 'method': method, 'params': params})
        async with asyncio.timeout(60):
            while True:
                msg = await self.message()
                if msg.get('id') == number and 'method' not in msg:
                    if 'error' in msg:
                        raise IsolationError('官方登录未成功。请检查网络，或在 ChatGPT 账户安全设置中允许设备代码登录。')
                    return msg.get('result', {})
                if msg.get('method') == 'account/login/completed':
                    self.notifications.append(msg)


async def login_subscription(home, output=emit, connection_factory=LoginConnection):
    binary = find_codex()
    atomic_json(home / 'runtime.json', {'codex_path': str(binary)})
    if desktop.source_path(home).exists():
        try:
            fingerprint = await desktop.verify_subscription(home, binary)
        except IsolationError:
            pass
        else:
            bind_account(home, fingerprint)
            output(type='login_complete', message='已复用这台电脑的专用 ChatGPT 登录，无需再次授权。')
            return
    async with connection_factory(home, binary) as rpc:
        value = await rpc.request('account/login/start', {'type': 'chatgptDeviceCode'})
        if value.get('type') != 'chatgptDeviceCode' or value.get('verificationUrl') != AUTH_URL:
            raise IsolationError('官方登录返回了无法识别的地址，已停止。')
        code, login_id = value.get('userCode', ''), value.get('loginId')
        if not re.fullmatch(r'[A-Z0-9]{4,8}-[A-Z0-9]{4,8}', code) or not isinstance(login_id, str):
            raise IsolationError('官方登录代码格式不正确，请重新发起登录。')
        output(type='device_code', url=AUTH_URL, code=code,
               message='点击「打开官方登录页」，用本人的 ChatGPT 账号登录并填写下方代码。')
        try:
            async with asyncio.timeout(900):
                while True:
                    msg = rpc.notifications.pop(0) if rpc.notifications else await rpc.message(900)
                    if msg.get('method') != 'account/login/completed':
                        continue
                    result = msg.get('params', {})
                    if result.get('loginId') != login_id:
                        continue
                    if not result.get('success'):
                        raise IsolationError('登录未完成或代码已过期，请重新点击「登录 ChatGPT」。')
                    break
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await rpc.request('account/login/cancel', {'loginId': login_id})
            raise
    fingerprint = await desktop.verify_subscription(home, binary)
    bind_account(home, fingerprint)
    output(type='login_complete', message='ChatGPT 登录成功，凭据只保存在本机专用目录。')


def local_status(home):
    value = {'type': 'status', 'connected': False, 'name': '', 'site': 'https://projects.zuichenji.cn',
             'login_present': desktop.source_path(home).exists()}
    if (home / 'connection.json').exists():
        config = desktop.load(home)
        value.update(connected=True, name=config['label'], site=config['site'])
    return value


def perform(home, request, stop, output=emit, cancel=None):
    action = request.get('action')
    if action == 'status':
        output(**local_status(home))
    elif action == 'pair':
        result = desktop.connect_values(home, str(request.get('site', '')), str(request.get('code', '')),
                                        str(request.get('name', '')))
        output(type='paired', name=result['label'], message='电脑已连接。下一步：登录 ChatGPT，再检查连接。')
    elif action == 'login':
        async def cancellable():
            task = asyncio.create_task(login_subscription(home, output))
            try:
                while not task.done():
                    if stop.is_set():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                        raise IsolationError('已取消登录。')
                    await asyncio.sleep(.2)
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        asyncio.run(cancellable())
    elif action == 'check':
        config, _ = desktop.check(home)
        models = json.loads(read_regular(home / 'model-catalog.json', 65536))['models']
        output(type='checked', name=config['label'], models=[m['name'] for m in models],
               message='网站连接和 ChatGPT 订阅检查通过。点击「开始接单」后朋友才能使用。')
    elif action == 'run':
        desktop.execute(home, SimpleNamespace(max_jobs=100, max_polls=2880, until_stopped=True,
            stop_requested=stop.is_set, cancel_requested=cancel.is_set if cancel else lambda: False,
            progress=lambda **event: output(type='progress', **event)))
        output(type='stopped', message='已停止接单，窗口保持打开也不会领取新需求。')
    elif action == 'selftest':
        from .selftest import exercise
        with tempfile.TemporaryDirectory(prefix='frame-gui-selftest-') as path:
            asyncio.run(exercise(Path(path).resolve()))
        output(type='selftest', message='离线自检通过：文件读写、单实例保护、任务超时和子进程退出均正常。')
    else:
        raise IsolationError('无法识别的操作，请更新连接助手。')


def main():
    # Input is a private inherited pipe, never a TCP service or command-line secret.
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8', line_buffering=True)
    request = json.loads(sys.stdin.readline(16385))
    stop = threading.Event()
    cancel = threading.Event()
    def controls():
        while line := sys.stdin.readline(1024):
            try:
                action = json.loads(line).get('action')
                if action in {'stop', 'cancel'}:
                    stop.set()
                if action == 'cancel':
                    cancel.set()
            except (ValueError, AttributeError):
                stop.set()
        stop.set()
    threading.Thread(target=controls, daemon=True).start()
    try:
        home = desktop.data_home()
        with worker_lock(home / 'gui-control'), open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink):
            perform(home, request, stop, cancel=cancel)
        emit(type='done', success=True)
        return 0
    except BaseException as exc:
        emit(type='error', message=error_message(exc))
        emit(type='done', success=False)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
