from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from conftest import admin, guest
from remote_platform.project_models import Project, ProjectInvite
from test_shopping import member as ordinary_member

BASE = '/api/v1/projects'
WORKER = '/api/v1/project-worker'
TOKEN = 'project-worker-token-for-tests'


def invite(c):
    r = c.post(BASE + '/invitations', json={'label': '给朋友的邀请'})
    assert r.status_code == 201, r.text
    return r.json()


def member(app, administrator, username='creator_one'):
    code = invite(administrator)['code']
    c = TestClient(app)
    guest(c)
    r = c.post(BASE + '/register', json={
        'username': username, 'password': 'project-test-password', 'invitation_code': code})
    assert r.status_code == 201, r.text
    c.headers['x-csrf-token'] = r.json()['csrf']
    return c


def create(c, title='摄影作品展示网站', key=None):
    r = c.post(BASE, json={'title': title, 'kind': 'website', 'brief': '做一个摄影作品展示网站，包含作品分类、关于我和联系方式。'},
               headers={'Idempotency-Key': key or str(uuid4())})
    assert r.status_code == 201, r.text
    return r.json()


def action(c, p, value, version=0, **extra):
    return c.post(BASE + '/' + p['id'] + '/actions', json={'action': value, 'version': version, **extra})


def upload(c, p, kind='input', key=None, content=b'hello', name='reference.txt', worker=False):
    path = WORKER if worker else BASE
    return c.post(path + '/' + p['id'] + '/files' + ('' if worker else '?kind=' + kind), content=content,
                  headers={'X-Filename': name, 'Idempotency-Key': key or str(uuid4()),
                           'Content-Type': 'application/octet-stream'})


def executor(app):
    c = TestClient(app)
    c.headers['Authorization'] = 'Bearer ' + TOKEN
    return c


def claim(c, key=None):
    key = key or uuid4().hex
    c.headers['X-Project-Claim'] = key
    return c.post(WORKER + '/claim', json={'claim_key': key, 'auth_mode': 'chatgpt'})


def finish(c, p, outcome='review', version=0):
    return c.post(WORKER + '/' + p['id'] + '/finish', json={
        'outcome': outcome, 'body': '本轮制作已完成，文件经过检查。', 'version': version})


def test_invites_are_separate_single_use_expiring_and_revocable(app, client):
    guest(client)
    assert client.get(BASE + '/access').json()['admitted'] is False
    assert client.get(BASE).status_code == 403
    assert client.post(BASE + '/invitations', json={}).status_code == 403
    admin(client)
    with ordinary_member(app, client, 'existing') as a, ordinary_member(app, client, 'existing2') as b:
        assert a.get(BASE).status_code == 403
        code = invite(client)
        assert code['code'] not in client.get(BASE + '/invitations').text
        assert a.post(BASE + '/join', json={'invitation_code': code['code']}).status_code == 200
        assert a.get(BASE + '/access').json()['admitted'] is True
        assert b.post(BASE + '/join', json={'invitation_code': code['code']}).status_code == 400
        expired = invite(client)
        with app.state.db.write() as s:
            s.get(ProjectInvite, expired['id']).expires_at = 0
        assert b.post(BASE + '/join', json={'invitation_code': expired['code']}).status_code == 400
        revoked = invite(client)
        assert client.delete(BASE + '/invitations/' + revoked['id']).status_code == 200
        assert b.post(BASE + '/join', json={'invitation_code': revoked['code']}).status_code == 400
        assert a.get(BASE + '/members').status_code == 403


def test_new_registration_rotates_session_and_preserves_login(app, client):
    admin(client)
    with member(app, client) as a:
        who = a.get('/api/v1/me').json()
        assert who['role'] == 'member'
        assert a.get(BASE + '/access').json()['admitted'] is True
        a.post('/api/v1/auth/logout')
        assert a.get(BASE).status_code == 401
        signed_in = a.post('/api/v1/auth/login', json={'username': 'creator_one', 'password': 'project-test-password'})
        assert signed_in.status_code == 200
        a.headers['x-csrf-token'] = signed_in.json()['csrf']
        assert a.get(BASE).status_code == 200


def test_project_privacy_idempotency_csrf_and_file_download(app, client):
    admin(client)
    with member(app, client) as a, member(app, client, 'creator_two') as b:
        key = str(uuid4())
        p = create(a, key=key)
        assert create(a, key=key)['id'] == p['id']
        assert b.get(BASE).json()['items'] == []
        assert b.get(BASE + '/' + p['id']).status_code == 404
        assert action(b, p, 'cancel').status_code == 404
        f = upload(a, p).json()
        file_url = BASE + '/' + p['id'] + '/files/' + f['id']
        result = a.get(file_url)
        assert result.content == b'hello'
        assert 'attachment;' in result.headers['content-disposition']
        assert result.headers['cache-control'] == 'no-store'
        assert b.get(file_url).status_code == 404
        assert upload(a, p, 'output').status_code == 403
        assert upload(a, p, name='../secret').status_code == 400
        assert upload(a, p, content=b'').status_code == 400
        assert upload(a, p, content=b'x' * (10 * 1024 * 1024 + 1)).status_code == 413
        assert a.get('/api/v1/jobs').json()['items'] == []
        a.headers['x-csrf-token'] = 'bad'
        assert action(a, p, 'submit').status_code == 403
        assert upload(a, p).status_code == 403


def test_delivery_feedback_versions_and_acceptance_remain_private(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = create(a)
        assert action(a, p, 'submit').status_code == 200
        url = BASE + '/' + p['id']
        data = {'outcome': 'review', 'body': '第一版已完成并检查', 'version': 0}
        assert a.post(url + '/delivery', json=data).status_code == 403
        assert client.post(url + '/delivery', json=data).status_code == 404
        assert claim(w).json()['project']['id'] == p['id']
        f = upload(w, p, worker=True).json()
        assert not a.get(url).json()['files']
        assert a.get(url + '/files/' + f['id']).status_code == 404
        assert finish(w, p).json()['version'] == 1
        assert a.get(url + '/files/' + f['id']).status_code == 200
        assert client.get(url + '/files/' + f['id']).status_code == 404
        assert action(a, p, 'accept', 0).status_code == 409
        headers = {'Idempotency-Key': str(uuid4())}
        feedback = {'body': '请改成浅色背景', 'version': 1}
        assert a.post(url + '/messages', json=feedback, headers=headers).status_code == 200
        assert a.post(url + '/messages', json=feedback, headers=headers).status_code == 200
        claim(w)
        assert upload(w, p, worker=True, name='v2.txt').status_code == 201
        assert finish(w, p, version=1).json()['version'] == 2
        assert action(a, p, 'accept', 2).json()['status'] == 'completed'
        assert action(a, p, 'accept', 2).status_code == 200
        assert a.post(url + '/messages', json={'body': '再改一点', 'version': 2}, headers={'Idempotency-Key': str(uuid4())}).status_code == 409
        assert upload(a, p).status_code == 409
        detail = a.get(url).json()
        assert len([m for m in detail['messages'] if m['kind'] == 'feedback']) == 1
        assert {f['version'] for f in detail['files']} == {1, 2}


def test_worker_single_slot_idempotent_claim_and_requeued_feedback(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w, executor(app) as other:
        p, second = create(a), create(a, '第二个项目')
        action(a, p, 'submit')
        # Give the first project a deterministic queue order.
        with app.state.db.write() as s:
            s.get(Project, p['id']).updated_at = 1
        action(a, second, 'submit')
        key = uuid4().hex
        r = claim(w, key)
        assert r.status_code == 200, r.text
        assert r.json()['project']['id'] == p['id']
        assert claim(w, key).json()['project']['id'] == p['id']
        assert claim(other).json()['project'] is None
        assert other.post(WORKER + '/' + p['id'] + '/heartbeat').status_code == 409
        assert upload(w, p, worker=True).status_code == 201
        assert finish(w, p, version=1).status_code == 409
        assert a.post(BASE + '/' + p['id'] + '/messages', json={'body': '补充：增加联系方式', 'version': 0}, headers={'Idempotency-Key': str(uuid4())}).status_code == 200
        assert finish(w, p).json()['status'] == 'queued'
        assert finish(w, p).json()['version'] == 1
        assert finish(w, p, 'failed').status_code == 409
        assert claim(w, key).json()['already_finished'] is True


def test_expired_claim_never_duplicates_and_cancellation_fences_worker(app, client):
    admin(client)
    with executor(app) as w, executor(app) as other:
        a = client
        p = create(a)
        action(a, p, 'submit')
        claim(w)
        with app.state.db.write() as s:
            s.get(Project, p['id']).lease_until = 0
        assert a.get(BASE + '/' + p['id']).json()['connection_lost'] is True
        assert claim(other).json()['project'] is None
        assert action(client, p, 'recover').status_code == 409
        assert action(client, p, 'recover', stopped_confirmed=True).status_code == 200
        assert finish(w, p, 'failed').status_code == 409
        assert action(a, p, 'retry').status_code == 200
        assert claim(other).json()['project']['id'] == p['id']
        assert action(a, p, 'cancel').json()['cancel_requested'] is True
        assert other.post(WORKER + '/' + p['id'] + '/heartbeat').json()['cancel_requested'] is True
        assert finish(other, p, 'failed').status_code == 409
        assert finish(other, p, 'cancelled').json()['status'] == 'cancelled'


def test_revocation_removes_access_and_stops_queue(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = create(a)
        action(a, p, 'submit')
        f = upload(a, p).json()
        user = a.get('/api/v1/me').json()['id']
        assert client.delete(BASE + '/members/' + user).status_code == 200
        assert a.get(BASE + '/access').json()['admitted'] is False
        assert a.get(BASE + '/' + p['id']).status_code == 403
        assert a.get(BASE + '/' + p['id'] + '/files/' + f['id']).status_code == 403
        assert claim(w).json()['project'] is None
        assert client.get(BASE + '/' + p['id']).status_code == 404
        with app.state.db.read() as s:
            assert s.get(Project, p['id']).status == 'cancelled'


def test_worker_credentials_are_separate_and_pause_is_persistent(app, client):
    admin(client)
    p = create(client)
    action(client, p, 'submit')
    assert client.post(WORKER + '/claim', json={'claim_key': uuid4().hex, 'auth_mode': 'chatgpt'}).status_code == 401
    with executor(app) as w:
        assert client.post(BASE + '/scheduler', json={'paused': True}).status_code == 200
        assert claim(w).json()['project'] is None
        assert client.get(BASE + '/access').json()['paused'] is True
        client.post(BASE + '/scheduler', json={'paused': False})
        assert w.post(WORKER + '/claim', json={'claim_key': uuid4().hex, 'auth_mode': 'api_key'}).status_code == 422
        assert claim(w).json()['project']['id'] == p['id']


def test_upload_idempotency_and_parallel_claims(app, client):
    admin(client)
    p = create(client)
    key = str(uuid4())
    assert upload(client, p, key=key).json()['id'] == upload(client, p, key=key).json()['id']
    assert upload(client, p, key=key, content=b'changed').status_code == 409
    action(client, p, 'submit')
    def run_claim(_):
        with executor(app) as w:
            return claim(w).json()['project']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run_claim, [1, 2]))
    assert len([r for r in results if r]) == 1


def test_status_filter_keeps_owner_scope(app, client):
    admin(client)
    with member(app, client) as a, member(app, client, 'creator_two') as b:
        first, second = create(a), create(b)
        action(a, first, 'submit')
        assert [p['id'] for p in client.get(BASE + '?status=queued').json()['items']] == []
        assert [p['id'] for p in client.get(BASE + '?status=draft').json()['items']] == []
        assert b.get(BASE + '?status=queued').json()['items'] == []
        assert a.get(BASE + '?status=invalid').status_code == 422
        assert a.get(BASE + '?offset=-1').status_code == 422


def test_failed_run_outputs_cannot_be_published_by_another_run(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = create(a)
        action(a, p, 'submit')
        claim(w)
        failed_file = upload(w, p, worker=True).json()
        assert finish(w, p, 'failed').status_code == 200
        action(a, p, 'retry')
        claim(w)
        assert finish(w, p).status_code == 409
        assert upload(w, p, worker=True, name='correct.txt').status_code == 201
        assert finish(w, p).status_code == 200
        detail = a.get(BASE + '/' + p['id']).json()
        assert len(detail['files']) == 1
        assert detail['files'][0]['name'] == 'correct.txt'
        assert a.get(BASE + '/' + p['id'] + '/files/' + failed_file['id']).status_code == 404
