"""Opt-in Windows subscription acceptance against a local copy of the real website routes."""
import argparse
import asyncio
import hashlib
import json
import secrets
from uuid import uuid4

import httpx

from .desktop import account_binding, data_home, source_path
from .executor import CodexExecutor
from .isolation import IsolationError, atomic_json, read_regular
from .native import NativeWorkspace, find_codex, validate_binary
from .worker import API, Worker, worker_lock

BASE = '/api/v1/projects'


async def exercise(root, auth_source, binary, *, executor=None):
    # Import only for the opt-in test; normal production runner needs just httpx.
    from argon2 import PasswordHasher
    from fastapi.testclient import TestClient
    from remote_platform.app import create_app
    from remote_platform.config import Settings
    root.mkdir(parents=True, exist_ok=False)
    password = secrets.token_urlsafe(32)
    login_before = hashlib.sha256(read_regular(auth_source, 128 * 1024)).hexdigest()
    app = create_app(Settings(data_dir=root / 'local-site', origin='http://testserver', upload_min_free=0,
                             admin_password_hash=PasswordHasher().hash(password), worker_token='',
                             project_worker_token='', web_dist=root / 'no-web', _env_file=None))
    report = {'result': 'running', 'mode': 'native', 'os_isolation': False,
              'site': 'in-process local test website', 'production_accessed': False,
              'model': 'real_subscription' if executor is None else 'synthetic_test',
              'completed_rounds': 0, 'checks': [], 'stage': 'website_setup'}
    api = None
    try:
        with TestClient(app) as admin:
            signed = admin.post('/api/v1/auth/login', json={'username': 'admin', 'password': password})
            assert signed.status_code == 200
            admin.headers['x-csrf-token'] = signed.json()['csrf']
            machine = admin.post(BASE + '/executors', json={'label': 'Windows 本机测试'}).json()
            other = admin.post(BASE + '/executors', json={'label': '其他电脑，不能领取'}).json()
            def register(name, computer):
                invitation = admin.post(BASE + '/invitations', json={'executor_id': computer['id']}).json()
                c = TestClient(app)
                c.headers['x-csrf-token'] = c.post('/api/v1/auth/guest').json()['csrf']
                signed = c.post(BASE + '/register', json={'username': name, 'password': secrets.token_urlsafe(24),
                                                         'invitation_code': invitation['code']})
                assert signed.status_code == 201
                c.headers['x-csrf-token'] = signed.json()['csrf']
                approved = admin.post(BASE + '/executors/' + computer['id'] + '/members/' + signed.json()['id'], json={'active': True})
                assert approved.status_code == 200
                return c

            def create(c, title, brief):
                response = c.post(BASE, json={'title': title, 'kind': 'website', 'brief': brief},
                                  headers={'Idempotency-Key': uuid4().hex})
                assert response.status_code == 201
                p = response.json()
                assert c.post(BASE + '/' + p['id'] + '/actions', json={'action': 'submit', 'version': 0}).status_code == 200
                return p

            with register('native_alpha', machine) as member, register('native_beta', other) as other_member:
                p = create(member, 'Windows 本机测试', '仅制作一个自包含 HTML 小页面，output/index.html 的 h1 为 '
                           'Windows Test v1；output/README.txt 写中文说明。工作区 MEMORY.md 记录标记 NATIVE_WIN_123。'
                           '不安装依赖，不访问工作区外文件，不联网检索。检查文件后交付。')
                foreign = create(other_member, '其他电脑的任务', '这是范围检查数据，不要实际执行或调用模型。')
                api = API('http://testserver', machine['token'], transport=httpx.ASGITransport(app=app))
                w = Worker(root / 'worker', api, executor or CodexExecutor(auth_source, 300, binary=binary),
                           None, workspace_factory=NativeWorkspace)
                with worker_lock(w.root):
                    for version in (1, 2):
                        report['stage'] = f'model_round_{version}'
                        print(f'制作第 {version}/2 轮（真实测试时消耗当前订阅额度）…', flush=True)
                        assert await w.once()
                        detail = member.get(BASE + '/' + p['id']).json()
                        if detail['status'] != 'review' or detail['version'] != version:
                            raise IsolationError('该轮未交付；请查看本地任务记录，不会自动重试消耗额度。')
                        outputs = [f for f in detail['files'] if f['kind'] == 'output' and f['version'] == version]
                        file = next(f for f in outputs if f['name'] == 'index.html')
                        response = member.get(BASE + '/' + p['id'] + '/files/' + file['id'],
                                              params={'member': file['member']} if file.get('member') else {})
                        assert response.status_code == 200
                        payload = response.content
                        if file.get('sha256'):
                            assert hashlib.sha256(payload).hexdigest() == file['sha256']
                        assert len(payload) == file['size'] and f'Windows Test v{version}' in payload.decode('utf-8')
                        assert not any('auth.json' in f['name'] or 'MEMORY.md' in f['name'] for f in outputs)
                        (root / f'delivery-v{version}.html').write_bytes(payload)
                        assert other_member.get(BASE + '/' + p['id']).status_code == 404
                        assert not await w.once()  # The queued foreign project must stay untouched.
                        assert other_member.get(BASE + '/' + foreign['id']).json()['status'] == 'queued'
                        report['completed_rounds'] = version
                        report['checks'].append(f'round_{version}_content_hash_download_and_scope')
                        if version == 1:
                            response = member.post(BASE + '/' + p['id'] + '/messages',
                                json={'body': '把 h1 改为 Windows Test v2，保留 MEMORY.md 的标记 NATIVE_WIN_123。', 'version': 1},
                                headers={'Idempotency-Key': uuid4().hex})
                            assert response.status_code == 200
                    memories = list((w.root / 'users').glob('*/*/workspace/MEMORY.md'))
                    assert len(memories) == 1 and 'NATIVE_WIN_123' in memories[0].read_text(encoding='utf-8')
                    response = member.post(BASE + '/' + p['id'] + '/actions', json={'action': 'accept', 'version': 2})
                    assert response.json()['status'] == 'completed'
                    report['checks'] += ['same_project_memory_continues', 'acceptance_completed']
        report.update(result='passed', stage='complete')
    except BaseException as exc:
        report.update(result='failed', error_type=type(exc).__name__)
        raise
    finally:
        if api:
            await api.close()
        report['login_source_unchanged'] = hashlib.sha256(read_regular(auth_source, 128 * 1024)).hexdigest() == login_before
        report['temporary_credentials_removed'] = not list((root / 'worker' / 'runs').glob('*/codex/auth.json'))
        if not report['login_source_unchanged'] or not report['temporary_credentials_removed']:
            report['result'] = 'failed'
        atomic_json(root / 'subscription-test-report.json', report)
        app.state.db.engine.dispose()
    return report


def main():
    parser = argparse.ArgumentParser(description='两轮真实订阅测试：仅在 Windows 本机临时网站运行')
    parser.add_argument('--execute-subscription-test', action='store_true', required=True)
    parser.parse_args()
    try:
        home = data_home()
        source = source_path(home)
        fingerprint = account_binding(source)
        if not (home / 'account.json').exists() or json.loads(read_regular(home / 'account.json', 4096))['fingerprint'] != fingerprint:
            raise IsolationError('请先运行 03-login.cmd，使用本人账号完成登录。')
        runtime = home / 'runtime.json'
        binary = find_codex(json.loads(read_regular(runtime, 4096))['codex_path'] if runtime.exists() else None)
        check = NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex)
        validate_binary(binary, check)
        root = home / 'subscription-tests' / uuid4().hex
        print('本次最多制作 2 轮，会消耗这台电脑登录账号的订阅额度，不连接正式站。')
        print(f'报告和两轮交付文件保存位置：{root}', flush=True)
        report = asyncio.run(exercise(root, source, binary))
        print('本机订阅测试通过。' if report['result'] == 'passed' else '本机订阅测试未通过，请保留报告。')
        return 0 if report['result'] == 'passed' else 1
    except IsolationError as exc:
        print(str(exc))
    except KeyboardInterrupt:
        print('测试已停止；已完成的交付和诊断报告保留。')
    except Exception as exc:
        print('测试未通过，错误类型：' + type(exc).__name__ + '。请保留报告，不要发送登录目录。')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
