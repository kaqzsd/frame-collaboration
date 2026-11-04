from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import admin, guest, job
from remote_platform.models import Account, Actor, Invitation, now
from test_platform import online, report

PASSWORD = 'member-test-password-2026'


def register(client, code, username='member_one'):
    return client.post('/api/v1/auth/register', json={
        'username': username, 'password': PASSWORD, 'invitation_code': code})


def invite(client):
    return client.post('/api/v1/admin/invitations').json()


def test_registration_preserves_guest_tasks_and_login_across_sessions(app, client):
    admin(client)
    code = invite(client)['code']
    with TestClient(app) as member:
        identity = guest(member)
        old_cookie = member.cookies.get('rp_session')
        old_job = job(member).json()
        response = register(member, code, 'Member_One')
        assert response.status_code == 201
        who = response.json()
        assert who['id'] == identity['id'] and who['role'] == 'member' and who['name'] == 'member_one'
        member.headers['x-csrf-token'] = who['csrf']
        assert member.get(f"/api/v1/jobs/{old_job['id']}").json()['queue_tier'] == 'member'
        assert job(member).json()['priority'] == 50
        assert member.get('/api/v1/admin/invitations').status_code == 403
        assert member.post('/api/v1/admin/scheduler/pause', json={'paused': True}).status_code == 403
        assert member.post('/api/v1/auth/logout').status_code == 200
        signed_in = member.post('/api/v1/auth/login', json={'username': 'MEMBER_ONE', 'password': PASSWORD})
        assert signed_in.json()['id'] == identity['id']
        assert len(member.get('/api/v1/jobs').json()['items']) == 2
        member.cookies.clear()
        member.cookies.set('rp_session', old_cookie)
        assert member.get('/api/v1/me').status_code == 401
    with app.state.db.read() as s:
        account = s.scalar(select(Account))
        assert account.password_hash.startswith('$argon2') and PASSWORD not in account.password_hash
        assert code not in s.scalar(select(Invitation)).code_hash
    listed = client.get('/api/v1/admin/invitations').json()
    assert listed[0]['state'] == 'used' and 'code' not in listed[0] and 'code_hash' not in listed[0]
    assert client.post(f"/api/v1/admin/invitations/{listed[0]['id']}/revoke").status_code == 409
    with TestClient(app) as stranger:
        guest(stranger)
        assert register(stranger, code, 'other_user').status_code == 400
        assert stranger.get(f"/api/v1/jobs/{old_job['id']}").status_code == 404


def test_invitation_revocation_expiry_csrf_and_username_validation(app, client):
    admin(client)
    revoked, expired, available = invite(client), invite(client), invite(client)
    assert client.post(f"/api/v1/admin/invitations/{revoked['id']}/revoke").status_code == 200
    with app.state.db.write() as s:
        s.get(Invitation, expired['id']).expires_at = now() - 1
    with TestClient(app) as visitor:
        guest(visitor)
        assert visitor.post('/api/v1/admin/invitations').status_code == 403
        assert register(visitor, revoked['code']).status_code == 400
        assert register(visitor, expired['code']).status_code == 400
        assert register(visitor, available['code'], 'ADMIN').status_code == 409
        assert register(visitor, available['code'], 'bad name').status_code == 422
        assert visitor.post('/api/v1/auth/register', json={
            'username': 'someone', 'password': 'short', 'invitation_code': available['code']}).status_code == 422
        csrf = visitor.headers.pop('x-csrf-token')
        assert register(visitor, available['code']).status_code == 403
        visitor.headers['x-csrf-token'] = csrf
        assert register(visitor, available['code']).status_code == 201
    with TestClient(app) as other:
        guest(other)
        unused = invite(client)
        assert register(other, unused['code'], 'MEMBER_ONE').status_code == 409
        assert register(other, unused['code'], 'another_member').status_code == 201
        assert other.post('/api/v1/auth/login', json={'username': 'another_member', 'password': 'wrong'}).status_code == 401


def test_concurrent_invitation_can_only_register_one_account(app, client):
    admin(client)
    code = invite(client)['code']
    with TestClient(app) as a, TestClient(app) as b:
        guest(a)
        guest(b)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: register(pair[0], code, pair[1]).status_code,
                                    [(a, 'person_a'), (b, 'person_b')]))
        assert sorted(results) == [201, 400]
    with app.state.db.read() as s:
        assert len(list(s.scalars(select(Account)))) == 1


def test_three_priority_tiers_pause_and_non_preemption(app, client):
    admin(client)
    code = invite(client)['code']
    with TestClient(app) as visitor, TestClient(app) as member:
        guest(visitor)
        guest(member)
        running = job(visitor).json()
        waiting_guest = job(visitor).json()
        service, epoch = online(app)
        active = service.claim('ai-server', epoch)
        assert active['job_id'] == running['id']
        who = register(member, code).json()
        member.headers['x-csrf-token'] = who['csrf']
        first_member, second_member = job(member).json(), job(member).json()
        top = job(client).json()
        # Even explicitly promoting a guest cannot bypass the higher identity tiers.
        client.post(f"/api/v1/jobs/{waiting_guest['id']}/promote")
        assert [j['id'] for j in client.get('/api/v1/jobs?all=true').json()['items']][:5] == [
            running['id'], top['id'], first_member['id'], second_member['id'], waiting_guest['id']]
        assert client.post('/api/v1/admin/scheduler/pause', json={'paused': True}).status_code == 200
        assert service.claim('ai-server', epoch)['job_id'] == running['id']
        report(service, epoch, active, 'cancelled', 1)
        for expected in (top, first_member, second_member):
            service.heartbeat('ai-server', epoch, 'idle', {})
            assigned = service.claim('ai-server', epoch)
            assert assigned['job_id'] == expected['id']
            report(service, epoch, assigned, 'cancelled', 1)
        service.heartbeat('ai-server', epoch, 'idle', {})
        assert service.claim('ai-server', epoch) is None
        assert visitor.get(f"/api/v1/jobs/{waiting_guest['id']}").json()['status'] == 'queued'
        # A new registered user can still submit and run while paused.
        fresh = job(member).json()
        assigned = service.claim('ai-server', epoch)
        assert assigned['job_id'] == fresh['id']
        report(service, epoch, assigned, 'cancelled', 1)
        client.post('/api/v1/admin/scheduler/pause', json={'paused': False})
        service.heartbeat('ai-server', epoch, 'idle', {})
        assert service.claim('ai-server', epoch)['job_id'] == waiting_guest['id']


def test_registration_upgrades_existing_waiting_guest_during_pause(app, client):
    admin(client)
    code = invite(client)['code']
    client.post('/api/v1/admin/scheduler/pause', json={'paused': True})
    with TestClient(app) as visitor:
        guest(visitor)
        queued = job(visitor).json()
        service, epoch = online(app)
        assert service.claim('ai-server', epoch) is None
        assert register(visitor, code).status_code == 201
        assert service.claim('ai-server', epoch)['job_id'] == queued['id']
        with app.state.db.read() as s:
            assert s.scalar(select(Actor).where(Actor.name == 'member_one')).role == 'member'
