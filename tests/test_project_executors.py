from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from conftest import admin, guest
from remote_platform.project_models import Project, ProjectExecutor
from test_projects import BASE, WORKER, action, claim, create, executor, finish, member, upload


def computer(client, label='朋友电脑'):
    response = client.post(BASE + '/executors', json={'label': label})
    assert response.status_code == 201, response.text
    return response.json()


def assigned_member(app, client, computer, name):
    invitation = client.post(BASE + '/invitations', json={'executor_id': computer['id']}).json()
    c = TestClient(app)
    guest(c)
    response = c.post(BASE + '/register', json={'username': name, 'password': 'project-test-password',
                                               'invitation_code': invitation['code']})
    assert response.status_code == 201
    c.headers['x-csrf-token'] = response.json()['csrf']
    assert client.post(BASE + '/executors/' + computer['id'] + '/members/' + response.json()['id'], json={'active': True}).status_code == 200
    return c


def computer_client(app, machine):
    c = TestClient(app)
    c.headers['authorization'] = 'Bearer ' + machine['token']
    return c


def test_credentials_are_hashed_private_revocable_and_scoped(app, client):
    admin(client)
    machine = computer(client)
    assert machine['token'] not in client.get(BASE + '/executors').text
    with app.state.db.read() as s:
        assert s.get(ProjectExecutor, machine['id']).token_hash != machine['token']
    with member(app, client) as ordinary, computer_client(app, machine) as w:
        assert ordinary.get(BASE + '/executors').status_code == 403
        assert ordinary.post(BASE + '/executors', json={'label': 'bad'}).status_code == 403
        assert ordinary.post(BASE + '/invitations', json={'executor_id': machine['id']}).status_code == 403
        assert w.get(WORKER + '/identity').json()['executor_id'] == machine['id']
        assert w.get(BASE + '/members').status_code == 401
        replacement = client.post(BASE + '/executors/' + machine['id'] + '/rotate').json()
        assert w.get(WORKER + '/identity').status_code == 401
        w.headers['authorization'] = 'Bearer ' + replacement['token']
        assert w.get(WORKER + '/identity').status_code == 200
        assert client.delete(BASE + '/executors/' + machine['id']).status_code == 200
        assert w.get(WORKER + '/identity').status_code == 401


def test_two_computers_and_owner_cannot_cross_claim_read_upload_or_finish(app, client):
    admin(client)
    a, b = computer(client, '甲电脑'), computer(client, '乙电脑')
    with assigned_member(app, client, a, 'alpha') as ca, assigned_member(app, client, b, 'beta') as cb, member(app, client, 'owner_member') as co, computer_client(app, a) as wa, computer_client(app, b) as wb, executor(app) as wo:
        pa, pb, po = create(ca), create(cb), create(co)
        file_a = upload(ca, pa).json()
        for c, p in ((ca, pa), (cb, pb), (co, po)):
            action(c, p, 'submit')
        assert claim(wa).json()['project']['id'] == pa['id']
        assert claim(wb).json()['project']['id'] == pb['id']
        assert claim(wo).json()['project']['id'] == po['id']
        # Even a stolen claim key and explicit project ID cannot override server-side scope.
        stolen = wa.headers['x-project-claim']
        for intruder in (wb, wo):
            own = intruder.headers['x-project-claim']
            intruder.headers['x-project-claim'] = stolen
            assert claim(intruder, stolen).status_code == 409
            assert intruder.post(WORKER + '/' + pa['id'] + '/heartbeat').status_code == 409
            assert intruder.get(WORKER + '/' + pa['id'] + '/files/' + file_a['id']).status_code == 409
            assert upload(intruder, pa, worker=True).status_code == 409
            assert finish(intruder, pa, 'failed').status_code == 409
            intruder.headers['x-project-claim'] = own
        assert upload(wa, pa, worker=True).status_code == 201
        assert finish(wa, pa).json()['status'] == 'review'
        assert ca.get(BASE + '/' + pa['id']).json()['version'] == 1
        assert cb.get(BASE + '/' + pa['id']).status_code == 404
        assert wb.get(WORKER + '/identity').json()['executor_id'] == b['id']


def test_whitelist_can_only_narrow_scope_and_claim_is_single_slot_per_computer(app, client):
    admin(client)
    a, b = computer(client, '甲'), computer(client, '乙')
    with assigned_member(app, client, a, 'alpha') as ca, assigned_member(app, client, b, 'beta') as cb:
        pa, pb = create(ca), create(cb)
        action(ca, pa, 'submit')
        action(cb, pb, 'submit')
        with computer_client(app, a) as w:
            assert w.post(WORKER + '/claim', json={'claim_key': uuid4().hex, 'auth_mode': 'chatgpt', 'project_ids': [pb['id']]}).json()['project'] is None
        def take(_):
            with computer_client(app, a) as w:
                return claim(w).json()['project']
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(take, range(2)))
        assert sum(p is not None for p in results) == 1
        with computer_client(app, b) as w:
            assert claim(w).json()['project']['id'] == pb['id']


def test_invitation_disabled_computer_and_assignment_only_affects_new_projects(app, client):
    admin(client)
    a, b = computer(client, '甲'), computer(client, '乙')
    with assigned_member(app, client, a, 'alpha') as ca:
        old = create(ca)
        who = ca.get('/api/v1/me').json()['id']
        assert ca.post(BASE + '/members/' + who + '/executor', json={'executor_id': b['id']}).status_code == 403
        assert client.post(BASE + '/members/' + who + '/executor', json={'executor_id': b['id']}).status_code == 200
        assert create(ca)['executor_id'] == b['id']
        assert ca.get(BASE + '/' + old['id']).json()['executor_id'] == a['id']
        code = client.post(BASE + '/invitations', json={'executor_id': b['id']}).json()['code']
        client.delete(BASE + '/executors/' + b['id'])
        assert client.post(BASE + '/invitations', json={'executor_id': b['id']}).status_code == 409
        c = TestClient(app)
        guest(c)
        assert c.post(BASE + '/register', json={'username': 'blocked', 'password': 'project-test-password', 'invitation_code': code}).status_code == 409
        assert ca.post(BASE, json={'title': 'new', 'kind': 'tool', 'brief': 'disabled computer test'}, headers={'Idempotency-Key': uuid4().hex}).status_code == 409


def test_revocation_stops_heartbeat_keeps_claim_fenced_until_confirmed_recovery(app, client):
    admin(client)
    a = computer(client)
    with assigned_member(app, client, a, 'alpha') as ca, computer_client(app, a) as wa:
        p = create(ca)
        action(ca, p, 'submit')
        claim(wa)
        assert client.post(BASE + '/executors/' + a['id'] + '/rotate').status_code == 409
        client.delete(BASE + '/executors/' + a['id'])
        assert wa.post(WORKER + '/' + p['id'] + '/heartbeat').status_code == 401
        assert finish(wa, p, 'failed').status_code == 401
        assert client.post(BASE + '/executors/' + a['id'] + '/rotate').status_code == 409
        with app.state.db.write() as s:
            row = s.get(Project, p['id'])
            assert row.claim_active and row.cancel_requested
            row.lease_until = 0
        assert action(client, p, 'recover', stopped_confirmed=True).status_code == 404
        assert client.post(BASE + '/executors/' + a['id'] + '/recover', json={'stopped_confirmed': False}).status_code == 409
        assert client.post(BASE + '/executors/' + a['id'] + '/recover', json={'stopped_confirmed': True}).json()['recovered'] == 1
        assert client.post(BASE + '/executors/' + a['id'] + '/rotate').status_code == 200


def test_executor_mutations_require_csrf_and_invalid_scope_is_rejected(client):
    admin(client)
    assert client.post(BASE + '/invitations', json={'executor_id': 'missing'}).status_code == 409
    client.headers['x-csrf-token'] = 'bad'
    assert client.post(BASE + '/executors', json={'label': 'bad'}).status_code == 403
