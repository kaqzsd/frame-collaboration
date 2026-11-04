"""Windows-friendly onboarding. Credentials are entered locally, never packaged or sent to the site."""
import argparse
import asyncio
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx

from .isolation import IsolationError, atomic_json, read_regular, safe_directory
from .native import NativeWorkspace, find_codex, network_config_args, validate_binary
from .worker import API


def data_home():
    if os.name != 'nt':
        raise IsolationError('此启动助手用于 Windows 10/11；Mac 请继续使用原隔离执行器。')
    return safe_directory(Path(os.environ['LOCALAPPDATA']) / 'FrameStudioWorker')


def account_binding(source, *, minimum_seconds=1800):
    try:
        auth = json.loads(read_regular(source, 128 * 1024))
        if auth.get('auth_mode') != 'chatgpt' or auth.get('OPENAI_API_KEY'):
            raise ValueError()
        tokens = auth['tokens']
        claims = json.loads(base64.urlsafe_b64decode(tokens['access_token'].split('.')[1] + '==='))
        if claims['exp'] < time.time() + minimum_seconds or not tokens['id_token'] or not tokens['account_id']:
            raise ValueError()
        return hashlib.sha256(tokens['account_id'].encode()).hexdigest()
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise IsolationError('请先运行「登录订阅」，完成或更新本人 ChatGPT 登录；不接受 API Key。') from None


async def identity(site, token):
    api = API(site, token)
    try:
        result = (await api.call('GET', '/identity')).json()
        if result.get('protocol') != 2 or not result.get('executor_id'):
            raise IsolationError('网站未启用独立制作电脑，或使用了站主管理凭据；请使用分配给你的专用连接码。')
        return result
    finally:
        await api.close()


async def presence(site, token, state):
    api = API(site, token)
    try:
        remote = (await api.call('GET', '/identity')).json()
        if 'presence' in remote.get('features', []):
            await api.call('POST', '/presence', json={'state': state})
    finally:
        await api.close()


async def verify_subscription(home, binary):
    """Ask the official client to refresh its own local login, without starting an inference turn."""
    workspace = NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex)
    login_home = safe_directory(home / 'login')
    login_codex = safe_directory(login_home / 'codex')
    env = workspace.environment()
    env.update({'HOME': str(login_home), 'USERPROFILE': str(login_home), 'CODEX_HOME': str(login_codex)})
    proc = await asyncio.create_subprocess_exec(str(binary), 'app-server', '--strict-config',
        *network_config_args(),
        '-c', 'forced_login_method="chatgpt"', '-c', 'cli_auth_credentials_store="file"',
        env=env, cwd=login_home, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=2 * 1024 * 1024)
    async def request(number, method, params):
        proc.stdin.write((json.dumps({'id': number, 'method': method, 'params': params}) + '\n').encode())
        await proc.stdin.drain()
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), 45)
            if not line:
                raise IsolationError('订阅登录检查中断，请重新运行接入向导。')
            message = json.loads(line)
            if message.get('id') == number and 'method' not in message:
                if 'error' in message:
                    raise IsolationError('官方客户端未能验证订阅登录，请重新登录。')
                return message.get('result', {})
            if 'id' in message and 'method' in message:
                proc.stdin.write((json.dumps({'id': message['id'], 'error': {'code': -32601, 'message': 'Not enabled during login check'}}) + '\n').encode())
                await proc.stdin.drain()
    try:
        await request(1, 'initialize', {'clientInfo': {'name': 'frame_connection_check', 'version': '0.2.0'}})
        proc.stdin.write(b'{"method":"initialized"}\n')
        result = await request(2, 'account/read', {'refreshToken': True})
        if (result.get('account') or {}).get('type') != 'chatgpt':
            raise IsolationError('请使用本人 ChatGPT 订阅登录；不接受 API Key。')
        from .model_catalog import discover_models
        number = 2
        async def models_request(method, params):
            nonlocal number
            number += 1
            return await request(number, method, params)
        choices = await discover_models(models_request)
        atomic_json(home / 'model-catalog.json', {'models': choices})
        return account_binding(source_path(home))
    finally:
        if proc.stdin:
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()


async def redeem(site, code, nonce, label=None):
    # API validates HTTPS and disables redirects, so connection codes cannot be forwarded elsewhere.
    api = API(site, '')
    try:
        payload = {'code': code, 'nonce': nonce}
        if label is not None:
            payload['label'] = label
        result = (await api.call('POST', '/connect', json=payload)).json()
        if result.get('protocol') != 2 or not result.get('executor_id') or not result.get('token'):
            raise IsolationError('网站没有完成电脑配对，请重新生成连接码。')
        return result
    finally:
        await api.close()


def load(home):
    try:
        config = json.loads(read_regular(home / 'connection.json', 4096))
    except (OSError, ValueError):
        raise IsolationError('请先运行「配置连接」。') from None
    if config.get('mode') != 'native' or not config.get('executor_id'):
        raise IsolationError('连接配置无效，请重新配置。')
    return config


def source_path(home):
    return home / 'login' / 'codex' / 'auth.json'


def configure(home):
    print('使用 Windows 直接执行：独立工作和记忆目录，但不限制任务访问本机文件与网络。')
    site = input('协作网站 [https://projects.zuichenji.cn]：').strip() or 'https://projects.zuichenji.cn'
    token = getpass.getpass('粘贴管理员提供的制作电脑连接码（不会显示）：').strip()
    path = input('codex.exe 完整路径（已安装官方 CLI 可直接回车）：').strip().strip('"')
    binary = find_codex(path or None)
    remote = asyncio.run(identity(site, token))
    config = {'site': site.rstrip('/'), 'executor_id': remote['executor_id'], 'label': remote['label'],
              'codex_path': str(binary), 'mode': 'native'}
    # Do not replace an existing connection while a task is unresolved, even if token rotation is intended.
    pending = list((home / 'work').glob('*/current.json')) if (home / 'work').exists() else []
    if pending:
        raise IsolationError('存在待恢复任务；先确认进程停止并处理任务记录，再更换连接配置。')
    atomic_json(home / 'connection.json', config)
    atomic_json(home / 'connection-secret.json', {'token': token})
    print(f"已连接：{remote['label']}。仅处理网站分配给这台电脑的任务。")


def connect(home):
    print('连接自己的 Windows 电脑。ChatGPT 登录信息不会上传到网站。')
    print('任务直接在 Windows 运行，没有系统沙箱；请仅接收你信任的朋友的需求。')
    if (home / 'work').exists() and list((home / 'work').glob('*/current.json')):
        raise IsolationError('存在未确认结束的任务，先处理任务记录再更换连接，不能重复启动。')
    site = input('协作网站 [https://projects.zuichenji.cn]：').strip() or 'https://projects.zuichenji.cn'
    code = getpass.getpass('粘贴网站生成的 10 分钟电脑连接码（不显示）：').strip()
    remote = connect_values(home, site, code)
    print(f"电脑已配对：{remote['label']}。下面检查这台电脑的本人订阅。")


def connect_values(home, site, code, label=None):
    """Shared by the CLI and graphical assistant; secrets never enter process arguments."""
    pending = list((home / 'work').glob('*/current.json')) if (home / 'work').exists() else []
    if pending:
        raise IsolationError('存在未确认结束的任务，先处理任务记录再更换连接，不能重复启动。')
    site = site.strip().rstrip('/')
    code = code.strip()
    if not code.startswith('FRAME-') or not 20 <= len(code) <= 100:
        raise IsolationError('请粘贴网站生成的完整电脑连接码，以 FRAME- 开头；它不是朋友邀请链接。')
    if label is not None:
        label = label.strip()
        if not 1 <= len(label) <= 80 or any(ord(c) < 32 for c in label):
            raise IsolationError('请输入 1–80 个字符的电脑名。')
    binary = find_codex()
    attempt_file = home / 'pairing-request.json'
    attempt = json.loads(read_regular(attempt_file, 4096)) if attempt_file.exists() else {}
    if attempt.get('code_hash') != hashlib.sha256(code.encode()).hexdigest() or attempt.get('site') != site:
        import secrets
        attempt = {'code_hash': hashlib.sha256(code.encode()).hexdigest(), 'nonce': secrets.token_hex(32), 'site': site}
        atomic_json(attempt_file, attempt)
    remote = asyncio.run(redeem(site, code, attempt['nonce'], label) if label is not None
                         else redeem(site, code, attempt['nonce']))
    atomic_json(home / 'connection.json', {'site': site.rstrip('/'), 'executor_id': remote['executor_id'],
                'label': remote['label'], 'codex_path': str(binary), 'mode': 'native'})
    atomic_json(home / 'connection-secret.json', {'token': remote['token']})
    attempt_file.unlink(missing_ok=True)
    return {key: remote[key] for key in ('executor_id', 'label')}


def setup(home):
    if (home / 'connection.json').exists():
        config = load(home)
        print(f"当前连接：{config['label']} · {config['site']}")
        valid = True
        secret = json.loads(read_regular(home / 'connection-secret.json', 4096))['token']
        try:
            asyncio.run(identity(config['site'], secret))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
            valid = False
            print('网站已清除或撤销旧电脑连接。请在网站添加电脑，生成新的连接码。')
        if not valid or input('保留现有连接？[Y/n]：').strip().lower() == 'n':
            connect(home)
    else:
        connect(home)
    binary = find_codex(load(home)['codex_path'])
    try:
        if not source_path(home).exists():
            raise IsolationError('需要本人登录')
        asyncio.run(verify_subscription(home, binary))
    except IsolationError:
        login(home, device_auth=True, codex_path=str(binary))
    check(home)
    print('连接和订阅检查完成。网站现在显示「已连接，尚未接单」。')
    print('保持接单窗口打开就会持续接单，每 5 秒查询。按 Ctrl+C 停止；不安装开机服务。')
    if input('现在开始接单？[Y/n]：').strip().lower() != 'n':
        execute(home, SimpleNamespace(max_jobs=100, max_polls=2880, until_stopped=True))
    else:
        print('以后双击 05-start.cmd 开始接单。只打开 ChatGPT 软件不会接收网站任务。')


def login(home, *, device_auth=False, codex_path=None):
    runtime = home / 'runtime.json'
    path = codex_path or (json.loads(read_regular(runtime, 4096))['codex_path'] if runtime.exists() else None)
    try:
        binary = find_codex(path)
    except IsolationError:
        if codex_path:
            raise
        binary = find_codex(input('请输入官方 codex.exe 的完整路径：').strip().strip('"'))
    atomic_json(runtime, {'codex_path': str(binary)})
    w = NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex)
    login_home = safe_directory(home / 'login')
    login_codex = safe_directory(login_home / 'codex')
    env = w.environment()
    env.update({'HOME': str(login_home), 'USERPROFILE': str(login_home), 'CODEX_HOME': str(login_codex)})
    print('请在浏览器中登录你本人的 ChatGPT 账号。登录只保存在本机专用目录。')
    command = [str(binary), *network_config_args(), '-c', 'forced_login_method="chatgpt"',
               '-c', 'cli_auth_credentials_store="file"', 'login']
    if device_auth:
        command.append('--device-auth')
    try:
        result = subprocess.run(command, env=env)
    except OSError:
        raise IsolationError('Windows 无法启动所选 Codex 程序。请使用官方独立 CLI 的 codex.exe，'
                             '通过 login --codex-path 指定；不要修改 WindowsApps 的权限。') from None
    if result.returncode:
        raise IsolationError('登录未完成，未开始领取任务。')
    fingerprint = account_binding(source_path(home))
    old = home / 'account.json'
    if old.exists() and json.loads(read_regular(old, 4096))['fingerprint'] != fingerprint:
        raise IsolationError('登录账号与原绑定不同，已停止。若确需换账号，请使用新的本地数据目录重新配置。')
    atomic_json(old, {'fingerprint': fingerprint})
    print('本人订阅登录已保存；不会使用 API Key 后备。')


def check(home):
    config = load(home)
    binary = find_codex(config['codex_path'])
    w = NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex)
    validate_binary(binary, w)
    try:
        fingerprint = asyncio.run(verify_subscription(home, binary))
    except IsolationError:
        secret = json.loads(read_regular(home / 'connection-secret.json', 4096))['token']
        try:
            asyncio.run(presence(config['site'], secret, 'auth_required'))
        except Exception:
            pass
        raise
    if not (home / 'account.json').exists() or json.loads(read_regular(home / 'account.json', 4096))['fingerprint'] != fingerprint:
        raise IsolationError('登录账号与连接配置不一致，请运行「登录订阅」核对。')
    secret = json.loads(read_regular(home / 'connection-secret.json', 4096))['token']
    remote = asyncio.run(identity(config['site'], secret))
    if remote['executor_id'] != config['executor_id']:
        raise IsolationError('连接码对应另一台制作电脑，请重新配置。')
    if 'model-selection' in remote.get('features', []):
        async def publish_models():
            api = API(config['site'], secret)
            try:
                catalog = json.loads(read_regular(home / 'model-catalog.json', 65536))
                await api.call('POST', '/models', json=catalog)
            finally:
                await api.close()
        asyncio.run(publish_models())
    asyncio.run(presence(config['site'], secret, 'checked'))
    report = {'result': 'passed', 'system': platform.system(), 'python': platform.python_version(),
              'execution_mode': 'native', 'os_isolation': False, 'subscription_login_present': True,
              'site_protocol': 2, 'executor_id': remote['executor_id'], 'model_called': False,
              'site_tasks_claimed': False, 'checked_at': int(time.time())}
    atomic_json(home / 'check-report.json', report)
    print('检查通过：独立连接范围、订阅登录、工作目录、Codex 配置。检查未调用模型或领取需求。')
    return config, secret


def execute(home, args):
    config, token = check(home)
    root = safe_directory(home / 'work' / config['executor_id'])
    token_file = home / ('worker-token-' + uuid4().hex)
    # Token is only consumed by the trusted controller; never included in the child's environment.
    from .native_files import write_new
    write_new(token_file, token.encode())
    from .__main__ import run
    async def before_poll():
        try:
            fingerprint = account_binding(source_path(home), minimum_seconds=1800)
        except IsolationError:
            # Refresh only this worker's dedicated login, before claiming another project.
            fingerprint = await verify_subscription(home, Path(config['codex_path']))
        expected = json.loads(read_regular(home / 'account.json', 4096))['fingerprint']
        if fingerprint != expected:
            raise IsolationError('专用订阅账号与原绑定不同，已停止接单，请运行接入向导核对。')
    params = SimpleNamespace(root=root, site=config['site'], token_file=token_file,
                             auth_source=source_path(home), execution_mode='native',
                             codex_path=config['codex_path'], executor_id=config['executor_id'],
                             timeout=1200, max_jobs=args.max_jobs, max_polls=args.max_polls,
                             poll_seconds=5, all_projects=True, project_id=None,
                             until_stopped=getattr(args, 'until_stopped', False), before_poll=before_poll,
                             stop_requested=getattr(args, 'stop_requested', lambda: False),
                             cancel_requested=getattr(args, 'cancel_requested', lambda: False),
                             progress=getattr(args, 'progress', lambda **event: None))
    print('接单已启动，每 5 秒查询。保持窗口打开；按 Ctrl+C 停止，关闭后不会自动重启。')
    try:
        asyncio.run(run(params))
    finally:
        token_file.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description='Windows 项目制作端：本人订阅、独立任务范围、直接调用 Codex')
    parser.add_argument('action', choices=['configure', 'connect', 'setup', 'login', 'check', 'run'])
    parser.add_argument('--max-jobs', type=int, default=1)
    parser.add_argument('--max-polls', type=int, default=10)
    parser.add_argument('--until-stopped', action='store_true', help='保持本窗口接单，直到按 Ctrl+C；不创建后台服务')
    parser.add_argument('--device-auth', action='store_true', help='登录时使用官方设备代码流程，适用于 SSH')
    parser.add_argument('--codex-path', help='登录时指定官方独立 codex.exe 的路径')
    args = parser.parse_args()
    if args.until_stopped and args.action != 'run':
        parser.error('--until-stopped 仅用于 run')
    if (args.device_auth or args.codex_path) and args.action != 'login':
        parser.error('--device-auth 和 --codex-path 仅用于 login')
    if not (1 <= args.max_jobs <= 100 and 1 <= args.max_polls <= 2880):
        parser.error('任务次数或查询次数超出允许范围')
    try:
        home = data_home()
        if args.action == 'run':
            execute(home, args)
        elif args.action == 'login':
            login(home, device_auth=args.device_auth, codex_path=args.codex_path)
        else:
            {'configure': configure, 'connect': connect, 'setup': setup, 'check': check}[args.action](home)
    except KeyboardInterrupt:
        print('已请求停止，任务记录保留。再次启动前请检查是否存在未完成任务。')
        return 130
    except IsolationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        print(f'网站连接未通过（HTTP {exc.response.status_code}）；请检查网站版本或专用连接码。', file=sys.stderr)
        return 1
    except Exception:
        print('未能完成操作。请检查网络、Codex 安装和连接配置；登录凭据不会显示在诊断中。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
