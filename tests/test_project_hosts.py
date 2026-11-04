from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import admin, guest
from remote_platform.models import now
from remote_platform.project_models import Project, ProjectExecutor, ProjectPairing, ProjectUsage
from test_projects import BASE, WORKER, action, claim, create, member, finish, upload
from test_project_executors import computer, computer_client


def invite_member(app, issuer, name, **options):
    invitation = issuer.post(BASE + '/invitations', json=options)
    assert invitation.status_code == 201, invitation.text
    c = TestClient(app)
    guest(c)
    r = c.post(BASE + '/register', json={'username': name, 'password': 'project-test-password', 'invitation_code': invitation.json()['code']})
    assert r.status_code == 201, r.text
    c.headers['x-csrf-token'] = r.json()['csrf']
    if options.get('executor_id'):
        assert issuer.post(BASE + '/executors/' + options['executor_id'] + '/members/' + r.json()['id'], json={'active': True, 'daily_limit': options.get('daily_limit', 0)}).status_code == 200
    return c


def host(app, administrator, name):
    return invite_member(app, administrator, name, can_host=True)


def test_owner_permission_is_scoped_and_never_grants_site_admin(app, client):
    admin(client)
    with host(app, client, 'host_alpha') as a, host(app, client, 'host_beta') as b:
        ma, mb = computer(a), computer(b)
        aid = a.get('/api/v1/me').json()['id']
        assert a.get(BASE + '/access').json()['can_host']
        assert [c['id'] for c in a.get(BASE + '/executors').json()['items']] == [ma['id']]
        assert a.post(BASE + '/executors/' + mb['id'] + '/rotate').status_code == 404
        assert a.delete(BASE + '/executors/' + mb['id']).status_code == 404
        assert a.post(BASE + '/executors/' + mb['id'] + '/pairing').status_code == 404
        assert a.get(BASE + '/executors/' + mb['id'] + '/members').status_code == 404
        assert a.post(BASE + '/invitations', json={'executor_id': mb['id']}).status_code == 404
        assert a.post(BASE + '/invitations', json={'executor_id': ma['id'], 'can_host': True}).status_code == 403
        assert a.post(BASE + '/scheduler', json={'paused': True}).status_code == 403
        assert a.post(BASE + '/members/' + aid + '/hosting', json={'can_host': True}).status_code == 403
        assert a.get(BASE + '/members').status_code == 403
        with invite_member(app, a, 'friend_alpha', executor_id=ma['id']) as friend:
            p = create(friend)
            assert a.get(BASE + '/' + p['id']).status_code == 404
            assert b.get(BASE + '/' + p['id']).status_code == 404
            assert not friend.get(BASE + '/access').json()['can_host']
            assert friend.post(BASE + '/executors', json={'label': 'no'}).status_code == 403
            assert a.get(BASE + '/executors/' + ma['id'] + '/members').json()['items'][0]['name'] == 'friend_alpha'
        assert client.post(BASE + '/members/' + aid + '/hosting', json={'can_host': False}).status_code == 200
        with computer_client(app, ma) as w:
            assert w.get(WORKER + '/identity').status_code == 401
        assert a.get(BASE + '/executors').status_code == 403


def test_one_member_can_join_two_owners_and_revoking_one_does_not_touch_other(app, client):
    admin(client)
    with host(app, client, 'host_alpha') as a, host(app, client, 'host_beta') as b:
        ma, mb = computer(a), computer(b)
        with invite_member(app, a, 'shared_friend', executor_id=ma['id']) as f:
            invite = b.post(BASE + '/invitations', json={'executor_id': mb['id']}).json()
            assert f.post(BASE + '/join', json={'invitation_code': invite['code']}).status_code == 200
            assert b.post(BASE + '/executors/' + mb['id'] + '/members/' + f.get('/api/v1/me').json()['id'], json={'active': True}).status_code == 200
            assert {c['id'] for c in f.get(BASE + '/connection-options').json()['items']} == {ma['id'], mb['id']}
            pa = create(f)
            pb = f.post(BASE, json={'title': 'other computer', 'kind': 'other', 'brief': '独立电脑任务', 'executor_id': mb['id']}, headers={'Idempotency-Key': uuid4().hex}).json()
            for p in (pa, pb):assert action(f, p, 'submit').status_code == 200
            fid = f.get('/api/v1/me').json()['id']
            assert b.post(BASE + '/executors/' + ma['id'] + '/members/' + fid, json={'active': False}).status_code == 404
            assert a.post(BASE + '/executors/' + ma['id'] + '/members/' + fid, json={'active': False}).status_code == 200
            assert f.get(BASE + '/' + pa['id']).json()['status'] == 'cancelled'
            assert f.get(BASE + '/' + pb['id']).json()['status'] == 'queued'
            assert f.get(BASE + '/access').json()['admitted']
            assert f.get(BASE + '/' + pa['id']).json()['executor']['state'] == 'no_access'
            with computer_client(app, ma) as wa, computer_client(app, mb) as wb:
                assert claim(wa).json()['project'] is None
                assert claim(wb).json()['project']['id'] == pb['id']


def test_pairing_is_expiring_scoped_idempotent_and_does_not_leak_tokens(app, client):
    admin(client)
    with host(app, client, 'host_pair') as h:
        m = computer(h)
        data = h.post(BASE + '/executors/' + m['id'] + '/pairing').json()
        with TestClient(app) as installer, computer_client(app, m) as old:
            body = {'code': data['code'], 'nonce': uuid4().hex + uuid4().hex}
            r = installer.post(WORKER + '/connect', json=body)
            assert r.status_code == 200
            token = r.json()['token']
            assert installer.post(WORKER + '/connect', json=body).json()['token'] == token
            assert installer.post(WORKER + '/connect', json={**body, 'nonce': uuid4().hex + uuid4().hex}).status_code == 409
            assert old.get(WORKER + '/identity').status_code == 401
            old.headers['authorization'] = 'Bearer ' + token
            assert old.get(WORKER + '/identity').json()['executor_id'] == m['id']
            assert token not in h.get(BASE + '/executors').text
            with app.state.db.read() as s:
                assert s.get(ProjectExecutor, m['id']).token_hash != token
                assert not any(p.code_hash == data['code'] for p in s.scalars(select(ProjectPairing)))
            h.post(BASE + '/executors/' + m['id'] + '/rotate')
            assert installer.post(WORKER + '/connect', json=body).status_code == 400
            expired = h.post(BASE + '/executors/' + m['id'] + '/pairing').json()
            with app.state.db.write() as s:
                for p in s.scalars(select(ProjectPairing)):p.expires_at = 0
            assert installer.post(WORKER + '/connect', json={**body, 'code': expired['code']}).status_code == 400


def test_checked_is_not_online_and_pause_or_offline_is_explicit(app, client):
    admin(client)
    m = computer(client)
    def state():return client.get(BASE + '/executors').json()['items'][0]
    assert state()['state'] == 'never_connected'
    with computer_client(app, m) as w:
        assert w.post(WORKER + '/presence', json={'state': 'checked'}).status_code == 200
        assert state()['state'] == 'checked' and not state()['online']
        w.post(WORKER + '/presence', json={'state': 'ready'})
        w.post(WORKER + '/presence', json={'state': 'checked'})
        assert state()['state'] == 'ready' and state()['online']
        client.post(BASE + '/executors/' + m['id'] + '/settings', json={'accepting': False})
        assert state()['state'] == 'paused'
        assert claim(w).json()['project'] is None
        client.post(BASE + '/executors/' + m['id'] + '/settings', json={'accepting': True})
        w.post(WORKER + '/presence', json={'state': 'auth_required'})
        assert state()['state'] == 'auth_required' and not state()['online']
        w.post(WORKER + '/presence', json={'state': 'stopped'})
        assert state()['state'] == 'stopped'
        w.post(WORKER + '/presence', json={'state': 'ready'})
        with app.state.db.write() as s:s.get(ProjectExecutor, m['id']).last_seen = now() - 91
        assert state()['state'] == 'offline'


def test_limits_count_actual_new_claims_once_and_reset_by_site_day(app, client, monkeypatch):
    admin(client)
    with host(app, client, 'host_limit') as h:
        m = computer(h)
        with invite_member(app, h, 'friend_limit', executor_id=m['id'], daily_limit=1) as f, computer_client(app, m) as w:
            p = create(f);action(f, p, 'submit')
            first = claim(w).json()['project'];assert first['id'] == p['id']
            key = w.headers['x-project-claim']
            assert claim(w, key).json()['project']['id'] == p['id']
            assert h.post(BASE + '/executors/' + m['id'] + '/pairing').status_code == 409
            upload(w, p, worker=True);finish(w, p)
            assert f.post(BASE + '/' + p['id'] + '/chat', json={'body': '再修改', 'version': 1}, headers={'Idempotency-Key': uuid4().hex}).status_code == 200
            assert claim(w).json()['project'] is None
            assert f.get(BASE + '/' + p['id']).json()['executor']['state'] == 'daily_limit'
            with app.state.db.read() as s:
                usage = s.scalar(select(ProjectUsage));assert usage.rounds == 1;day = usage.day
            monkeypatch.setattr('remote_platform.project_hosts.usage_day', lambda: day + 1)
            assert claim(w).json()['project']['id'] == p['id']


def test_existing_member_accepts_host_invite_without_changing_previous_projects(app, client):
    admin(client)
    with member(app, client, 'existing_member') as m:
        p = create(m)
        invite = client.post(BASE + '/invitations', json={'can_host': True}).json()
        assert m.post(BASE + '/join', json={'invitation_code': invite['code']}).status_code == 200
        machine = computer(m)
        assert machine['id'] in {c['id'] for c in m.get(BASE + '/connection-options').json()['items']}
        assert m.get(BASE + '/' + p['id']).json()['executor_id'] is None
        assert m.post(BASE + '/' + p['id'] + '/executor', json={'executor_id': machine['id']}).status_code == 200
        assert m.post(BASE + '/' + p['id'] + '/executor', json={'executor_id': 'other-private-device'}).status_code == 403
