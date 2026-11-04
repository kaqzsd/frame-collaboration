from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from argon2 import PasswordHasher

from conftest import admin, guest, TEST_PASSWORD
from remote_platform.app import create_app
from remote_platform.config import Settings
from test_projects import BASE, WORKER, create, upload, action
from test_project_hosts import host
from test_project_executors import computer, computer_client


@pytest.mark.parametrize('status', [401, 503])
def test_setup_reconnects_revoked_device_but_does_not_replace_on_outage(tmp_path, monkeypatch, status):
    import json
    import httpx
    from project_worker import desktop
    (tmp_path / 'connection.json').write_text('{}')
    (tmp_path / 'connection-secret.json').write_text(json.dumps({'token': 'test-only'}))
    monkeypatch.setattr(desktop, 'load', lambda home: {'label': 'old', 'site': 'https://example.test'})
    async def reject(*args):
        response = httpx.Response(status, request=httpx.Request('GET', 'https://example.test/identity'))
        response.raise_for_status()
    monkeypatch.setattr(desktop, 'identity', reject)
    connected = []
    def connect(home):
        connected.append(home)
        raise RuntimeError('new pairing requested')
    monkeypatch.setattr(desktop, 'connect', connect)
    with pytest.raises(RuntimeError if status == 401 else httpx.HTTPStatusError):
        desktop.setup(tmp_path)
    assert connected == ([tmp_path] if status == 401 else [])


def test_new_invitation_requires_approval_and_admin_cannot_read_or_take_credentials(app, client):
    admin(client)
    with host(app, client, 'private_host') as h:
        machine = computer(h)
        invitation = h.post(BASE + '/invitations', json={'executor_id': machine['id']}).json()
        with TestClient(app) as friend, computer_client(app, machine) as w:
            guest(friend)
            who = friend.post(BASE + '/register', json={'username': 'private_friend', 'password': 'private-test-password',
                                                        'invitation_code': invitation['code']}).json()
            friend.headers['x-csrf-token'] = who['csrf']
            assert friend.get(BASE + '/connection-options').json()['items'] == []
            assert friend.get(BASE + '/connection-options').json()['pending_approvals'] == 1
            assert friend.post(BASE, json={'title': 'private', 'kind': 'other', 'executor_id': machine['id']},
                               headers={'Idempotency-Key': uuid4().hex}).status_code == 403
            assert h.post(BASE + '/executors/' + machine['id'] + '/members/' + who['id'], json={'active': True}).status_code == 200
            p = create(friend, 'SECRET_TITLE'); f = upload(friend, p, content=b'SECRET_FILE').json()
            for observer in (h, client):
                assert observer.get(BASE).json()['items'] == []
                assert observer.get(BASE + '/' + p['id']).status_code == 404
                assert observer.get(BASE + '/' + p['id'] + '/files/' + f['id']).status_code == 404
                assert action(observer, p, 'cancel').status_code == 404
                assert 'SECRET' not in observer.get(BASE + '/executors').text
            assert client.post(BASE + '/executors/' + machine['id'] + '/pairing').status_code == 404
            assert client.post(BASE + '/executors/' + machine['id'] + '/rotate').status_code == 404
            assert client.get(BASE + '/members').status_code == 200
            assert client.get(BASE + '/executors/' + machine['id'] + '/members').status_code == 200
            choices = [{'id': 'model-a', 'name': 'Model A', 'default': True}, {'id': 'model-b', 'name': 'Model B', 'default': False}]
            assert friend.post(WORKER + '/models', json={'models': choices}).status_code == 401
            assert w.post(WORKER + '/models', json={'models': choices}).status_code == 200
            assert friend.get(BASE + '/' + p['id']).json()['executor']['models'] == choices
            assert friend.post(BASE + '/' + p['id'] + '/model', json={'model': 'made-up'}).status_code == 409
            assert friend.post(BASE + '/' + p['id'] + '/model', json={'model': 'model-b'}).status_code == 200
            action(friend, p, 'submit')
            assert w.post(WORKER + '/claim', json={'claim_key': uuid4().hex, 'auth_mode': 'chatgpt'}).json()['project'] is None
            claim = uuid4().hex
            result = w.post(WORKER + '/claim', json={'claim_key': claim, 'auth_mode': 'chatgpt', 'features': ['model-selection']})
            assert result.json()['project']['selected_model'] == 'model-b'
            assert friend.post(BASE + '/' + p['id'] + '/model', json={'model': 'model-a'}).status_code == 409
            assert w.post(WORKER + '/' + p['id'] + '/finish', json={'outcome': 'waiting_input', 'body': '真实模型回执', 'version': 0, 'model': 'model-b'}, headers={'X-Project-Claim': claim}).status_code == 200
            assert friend.get(BASE + '/' + p['id']).json()['messages'][-1]['model'] == 'model-b'


def test_admin_credentials_change_disables_bootstrap_and_all_old_sessions(app, client):
    identity = admin(client)
    old_cookie = client.cookies.get('rp_session')
    with TestClient(app) as second:
        admin(second)
        bad = {'username': 'new_admin', 'current_password': 'wrong', 'new_password': 'new-password-2026'}
        assert client.post('/api/v1/account', json=bad).status_code == 403
        response = client.post('/api/v1/account', json={**bad, 'current_password': TEST_PASSWORD})
        assert response.status_code == 200
        who = response.json()
        assert who['id'] == identity['id'] and who['role'] == 'admin' and who['name'] == 'new_admin'
        assert client.cookies.get('rp_session') != old_cookie
        assert second.get('/api/v1/me').status_code == 401
        assert second.post('/api/v1/auth/login', json={'username': 'admin', 'password': TEST_PASSWORD}).status_code == 401
        assert second.post('/api/v1/auth/login', json={'username': 'new_admin', 'password': TEST_PASSWORD}).status_code == 401
        assert second.post('/api/v1/auth/login', json={'username': 'NEW_ADMIN', 'password': 'new-password-2026'}).status_code == 200
        client.headers['x-csrf-token'] = who['csrf']
        assert client.post('/api/v1/account', json={'username': 'renamed_admin', 'current_password': 'new-password-2026'}).status_code == 200


def test_member_changes_keep_identity_and_cannot_take_other_names(app, client):
    admin(client)
    with host(app, client, 'one_host') as a, host(app, client, 'two_host') as b:
        original = a.get('/api/v1/me').json()['id']
        payload = {'username': 'two_host', 'current_password': 'project-test-password'}
        assert a.post('/api/v1/account', json=payload).status_code == 409
        assert a.post('/api/v1/account', json={**payload, 'username': 'admin'}).status_code == 409
        result = a.post('/api/v1/account', json={**payload, 'username': 'new_host', 'new_password': 'updated-private-password'})
        assert result.status_code == 200
        assert result.json()['id'] == original and result.json()['role'] == 'member'
        assert b.post('/api/v1/auth/login', json={'username': 'one_host', 'password': 'project-test-password'}).status_code == 401


def test_one_secure_session_works_across_owned_subsites_and_logout_revokes_it(tmp_path):
    settings = Settings(data_dir=tmp_path, origin='https://ai.zuichenji.cn',
        additional_origins='https://pdl.zuichenji.cn,https://projects.zuichenji.cn',
        secure_cookies=True, cookie_domain='.zuichenji.cn', admin_password_hash=PasswordHasher().hash(TEST_PASSWORD), _env_file=None)
    app = create_app(settings)
    with TestClient(app, base_url='https://ai.zuichenji.cn') as c:
        response = c.post('/api/v1/auth/login', json={'username': 'admin', 'password': TEST_PASSWORD})
        assert response.status_code == 200
        cookie = response.headers['set-cookie'].lower()
        assert 'domain=.zuichenji.cn' in cookie and 'secure' in cookie and 'httponly' in cookie and 'samesite=strict' in cookie
        c.headers['x-csrf-token'] = response.json()['csrf']
        for host in ('ai', 'pdl', 'projects'):
            assert c.get(f'https://{host}.zuichenji.cn/api/v1/me').json()['id'] == response.json()['id']
        assert c.get('https://unrelated.example/api/v1/me').status_code == 401
        assert c.post('https://projects.zuichenji.cn/api/v1/auth/logout').status_code == 200
        assert c.get('https://pdl.zuichenji.cn/api/v1/me').status_code == 401


@pytest.mark.asyncio
async def test_model_discovery_pages_and_filters_without_exposing_config():
    from project_worker.model_catalog import discover_models
    calls = []
    async def request(method, params):
        calls.append((method, params))
        return {'data': [{'model': 'model-a', 'displayName': 'A', 'isDefault': True, 'secret': 'never publish'},
                         {'model': 'hidden', 'hidden': True}], 'nextCursor': 'page2'} if len(calls) == 1 else {
            'data': [{'model': 'model-b', 'displayName': 'B'}, {'model': 'bad\nconfig'}], 'nextCursor': None}
    assert await discover_models(request) == [{'id': 'model-a', 'name': 'A', 'default': True}, {'id': 'model-b', 'name': 'B', 'default': False}]
    assert calls[1][1]['cursor'] == 'page2'


def test_collaboration_reset_archives_files_and_preserves_main_accounts(app, client, tmp_path):
    from tools.reset_project_collaboration import reset, TABLES
    import sqlite3
    admin(client)
    machine = computer(client)
    p = create(client)
    upload(client, p, content=b'original-private-attachment')
    before_identity = client.get('/api/v1/me').json()
    result = reset(tmp_path, tmp_path / 'reset-backup')
    assert result['database_and_files_new_restore_verified']
    assert result['removed_rows']['projects'] == 1 and result['removed_rows']['project_executors'] == 1
    assert result['archived_files'] == 1
    assert client.get('/api/v1/me').json() == before_identity
    assert client.get(BASE).json()['items'] == []
    assert client.get(BASE + '/executors').json()['items'] == []
    assert client.get(BASE + '/connection-options').json()['items'] == []
    assert client.get(BASE + '/' + p['id']).status_code == 404
    with computer_client(app, machine) as w:
        assert w.get(WORKER + '/identity').status_code == 401
    with sqlite3.connect(tmp_path / 'reset-backup/NEW-restore.db') as restored:
        assert restored.execute('select count(*) from projects').fetchone()[0] == 1
    with sqlite3.connect(tmp_path / 'platform.db') as current:
        assert all(current.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] == 0 for t in TABLES)
    assert not list((tmp_path / 'project-files').iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize('chosen, effort', [('model-b', None), ('model-b', 'high'), ('model-b', 'unsupported'), ('unavailable-model', None)])
async def test_selected_model_reaches_real_protocol_process_or_stops_before_turn(tmp_path, monkeypatch, chosen, effort):
    from project_worker.native import NativeWorkspace
    from project_worker.executor import CodexExecutor
    from project_worker.isolation import IsolationError
    w = NativeWorkspace(tmp_path / 'worker', uuid4().hex, uuid4().hex, uuid4().hex)
    fake = tmp_path / 'fake-model-client'
    fake.write_text('''#!/usr/bin/python3
import json,sys,os
from pathlib import Path
for line in sys.stdin:
 m=json.loads(line)
 if 'id' not in m: continue
 method=m['method']; result={}
 if method=='account/read': result={'account':{'type':'chatgpt'}}
 if method=='model/list': result={'data':[{'model':'model-a','isDefault':True},{'model':'model-b','supportedReasoningEfforts':[{'reasoningEffort':'low'},{'reasoningEffort':'high'}],'defaultReasoningEffort':'low'}]}
 if method=='thread/start':
  assert m['params']['model']=='model-b'
  result={'thread':{'id':'test-thread'},'model':'model-b'}
 if method=='turn/start':
  assert not (Path(os.environ['CODEX_HOME'])/'auth.json').exists()
  Path('started.txt').write_text(json.dumps({'model':'model-b','effort':m['params'].get('effort')}))
  result={'turn':{'id':'test-turn'}}
 print(json.dumps({'id':m['id'],'result':result}),flush=True)
 if method=='turn/start':
  print(json.dumps({'method':'item/completed','params':{'item':{'type':'agentMessage','phase':'final_answer','text':json.dumps({'outcome':'waiting_input','summary':'test reply','checks':[]})}}}),flush=True)
  print(json.dumps({'method':'turn/completed','params':{'turn':{'id':'test-turn','status':'completed'}}}),flush=True)
''')
    fake.chmod(0o700)
    monkeypatch.setattr(w, 'stage_auth', lambda _: (w.codex / 'auth.json').write_text('fake credentials'))
    executor = CodexExecutor(tmp_path / 'unused', timeout=10, binary=fake)
    async def heartbeat(): pass
    snapshot = {'title': 'test', 'kind': 'other', 'brief': 'test', 'version': 0, 'input_seq': 0, 'messages': [], 'selected_model': chosen, 'reasoning_effort': effort}
    if chosen == 'model-b' and effort != 'unsupported':
        result = await executor.run(w, snapshot, heartbeat, lambda _: None)
        import json
        assert result['model'] == chosen and result['reasoning_effort'] == effort
        assert json.loads((w.work / 'started.txt').read_text()) == {'model': chosen, 'effort': effort}
    else:
        with pytest.raises(IsolationError, match='不可用'):
            await executor.run(w, snapshot, heartbeat, lambda _: None)
        assert not (w.work / 'started.txt').exists()
    assert not (w.codex / 'auth.json').exists()
