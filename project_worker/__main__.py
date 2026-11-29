import argparse
import asyncio
import json
from itertools import count
from pathlib import Path
import signal
import sys

import httpx

from .executor import CodexExecutor
from .isolation import IsolationError, Workspace, read_regular
from .worker import API, Worker, worker_lock


async def run(args):
    current = asyncio.current_task()
    if sys.platform != 'win32':
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, current.cancel)
    root = args.root.absolute()
    owner_home = Path.home()
    if root == owner_home or root.is_relative_to(owner_home / '.codex'):
        raise IsolationError('项目执行目录不能使用个人主目录或个人 Codex 目录')
    # Before fetching any request, verify confinement and the authentication mode without staging credentials.
    import base64
    import time
    auth = json.loads(args.auth_source.read_text())
    if auth.get('auth_mode') != 'chatgpt' or auth.get('OPENAI_API_KEY'):
        raise IsolationError('只允许 ChatGPT 订阅登录')
    claims = json.loads(base64.urlsafe_b64decode(auth['tokens']['access_token'].split('.')[1] + '==='))
    if claims['exp'] < time.time() + max(1800, args.timeout + 300):
        raise IsolationError('请先更新 Codex 订阅登录，再启动自动领取')
    del auth, claims
    token = read_regular(args.token_file, 4096).decode().strip()
    if len(token) < 24:
        raise IsolationError('网站内部执行凭据无效')
    native = getattr(args, 'execution_mode', 'isolated') == 'native'
    factory, binary = Workspace, None
    if native:
        from .native import NativeWorkspace, find_codex, validate_binary
        factory = NativeWorkspace
        binary = find_codex(getattr(args, 'codex_path', None))
    gateway = None
    gateway_model = getattr(args, 'sub2api_model', None)
    if gateway_model is not None:
        from .sub2api import Sub2API
        gateway = Sub2API.from_env()
        if gateway_model not in await gateway.models():
            raise IsolationError('指定的模型不在当前 Sub2API 密钥的模型清单中，未领取任务。')
    with worker_lock(root):
        from uuid import uuid4
        check = factory(root, uuid4().hex, uuid4().hex, uuid4().hex)
        if native:
            validate_binary(binary, check)
        else:
            check.preflight()
        api = API(args.site, token)
        completed = 0
        announce = False
        terminal_state = 'stopped'
        stop_requested = getattr(args, 'stop_requested', lambda: False)
        progress = getattr(args, 'progress', lambda **event: None)
        try:
            identity = (await api.call('GET', '/identity')).json()
            if identity.get('protocol') != 2:
                raise IsolationError('网站尚未更新到支持独立制作电脑的版本，未领取任务')
            expected = getattr(args, 'executor_id', None)
            if expected and identity.get('executor_id') != expected:
                raise IsolationError('连接凭据不属于配置中的制作电脑，未领取任务')
            announce = bool(identity.get('executor_id') and 'presence' in identity.get('features', []))
            from .isolation import atomic_json
            binding = root / 'executor.json'
            assignment = {'executor_id': identity['executor_id'], 'site': str(api.client.base_url).rstrip('/')}
            if binding.exists():
                if json.loads(read_regular(binding, 4096)) != assignment:
                    raise IsolationError('执行目录已绑定其他网站或制作电脑，不能混用记忆')
            else:
                atomic_json(binding, assignment)
            worker = Worker(root, api, CodexExecutor(args.auth_source, args.timeout, binary=binary,
                            gateway=gateway, gateway_model=gateway_model,
                            cancel_requested=getattr(args, 'cancel_requested', lambda: False)),
                            None if args.all_projects else args.project_id, workspace_factory=factory)
            if announce:
                await api.call('POST', '/presence', json={'state': 'ready'})
            continuous = getattr(args, 'until_stopped', False)
            progress(state='ready', processed=0)
            for index in count() if continuous else range(args.max_polls):
                if stop_requested():
                    break
                try:
                    before_poll = getattr(args, 'before_poll', None)
                    if before_poll:
                        try:
                            await before_poll()
                        except IsolationError:
                            terminal_state = 'auth_required'
                            raise
                    if stop_requested():
                        break
                    did_work = await worker.once()
                except httpx.TransportError:
                    progress(state='waiting_for_connection', processed=completed)
                    print(json.dumps({'poll': index + 1, 'state': 'waiting_for_connection',
                                      'existing_claim_preserved': True}), flush=True)
                    did_work = False
                completed += int(did_work)
                if did_work:
                    progress(state='processed', processed=completed)
                if did_work or index % 12 == 0:
                    print(json.dumps({'poll': index + 1, 'processed': completed}, ensure_ascii=False), flush=True)
                if not continuous and completed >= args.max_jobs:
                    break
                if continuous or index + 1 < args.max_polls:
                    # The GUI stops new claims immediately while allowing an active turn to finish.
                    for _ in range(max(1, int(args.poll_seconds * 5))):
                        if stop_requested():
                            break
                        await asyncio.sleep(.2)
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except BaseException:
            if terminal_state != 'auth_required':
                terminal_state = 'error'
            raise
        finally:
            if announce:
                try:
                    await api.call('POST', '/presence', json={'state': terminal_state})
                except Exception:
                    pass  # A disconnected runner becomes offline after the existing freshness timeout.
            await api.close()


def main():
    p = argparse.ArgumentParser(description='隔离项目执行端：默认有限次轮询，不修改个人 Codex 记忆')
    p.add_argument('--execution-mode', choices=['isolated', 'native'], default='isolated',
                   help='native 明确选择直接执行，不限制本机文件或网络访问')
    p.add_argument('--codex-path', type=Path)
    p.add_argument('--sub2api-model', metavar='MODEL_ID',
                   help='使用 Sub2API 推理，填写网关实际列出的模型；网站指定模型时沿用网站选择')
    p.add_argument('--executor-id', help='要求网站连接凭据匹配此制作电脑')
    p.add_argument('--site', required=True)
    p.add_argument('--token-file', type=Path, required=True)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--auth-source', type=Path, default=Path.home() / '.codex/auth.json')
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument('--project-id', action='append', help='只领取指定的测试项目，可重复')
    scope.add_argument('--all-projects', action='store_true', help='明确允许领取此凭据获准范围内的全部排队项目')
    p.add_argument('--max-jobs', type=int, default=1)
    p.add_argument('--max-polls', type=int, default=1)
    p.add_argument('--poll-seconds', type=float, default=30)
    p.add_argument('--timeout', type=int, default=1200)
    args = p.parse_args()
    if not (1 <= args.max_jobs <= 100 and 1 <= args.max_polls <= 2880
            and 5 <= args.poll_seconds <= 300 and 30 <= args.timeout <= 3600):
        p.error('轮询次数、间隔或单任务时限超出允许范围')
    try:
        asyncio.run(run(args))
    except IsolationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Do not echo HTTP exception objects, auth file contents, token headers, or raw model output.
        print('执行端已停止，保留领取记录；请检查本机连接或待恢复任务，不要重复启动未知状态任务。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
