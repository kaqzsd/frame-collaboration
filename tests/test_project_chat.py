from uuid import uuid4

from conftest import admin
from test_projects import BASE, WORKER, action, claim, create, executor, finish, member, upload
from test_project_executors import assigned_member, computer, computer_client


def staged(c, p, content=b'attachment', key=None):
    return c.post(f"{BASE}/{p['id']}/files?staged=true", content=content, headers={
        'Content-Type': 'application/octet-stream', 'X-Filename': 'reference.txt',
        'Idempotency-Key': key or uuid4().hex})


def chat(c, p, body='请帮我整理资料', files=None, version=0, key=None):
    return c.post(f"{BASE}/{p['id']}/chat", json={'body': body, 'file_ids': files or [], 'version': version},
                  headers={'Idempotency-Key': key or uuid4().hex})


def test_empty_project_waits_for_one_send_and_retries_do_not_duplicate(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = a.post(BASE, json={'title': '测试协助', 'kind': 'other'}, headers={'Idempotency-Key': uuid4().hex}).json()
        assert a.get(f"{BASE}/{p['id']}").json()['messages'] == []
        assert action(a, p, 'submit').status_code == 400
        assert chat(a, p, body='').status_code == 400
        assert claim(w).json()['project'] is None
        key = uuid4().hex
        for _ in range(2):
            assert chat(a, p, body='你好', key=key).status_code == 200
        d = a.get(f"{BASE}/{p['id']}").json()
        assert d['status'] == 'queued' and d['brief'] == '你好'
        assert len(d['messages']) == 1
        assert chat(a, p, body='changed', key=key).status_code == 409
        assert claim(w).json()['project']['id'] == p['id']


def test_files_are_not_claimed_until_atomic_chat_commit_and_retry_is_safe(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = create(a)
        key = uuid4().hex
        file = staged(a, p, key=key).json()
        assert staged(a, p, key=key).json()['id'] == file['id']
        assert a.get(f"{BASE}/{p['id']}").json()['files'] == []
        assert a.get(f"{BASE}/{p['id']}/files/{file['id']}").status_code == 404
        # A running worker must not see an upload that has not been sent in chat yet.
        action(a, p, 'submit')
        assert claim(w).json()['project']['files'] == []
        assert w.get(f"{WORKER}/{p['id']}/files/{file['id']}").status_code == 404
        key = uuid4().hex
        assert chat(a, p, body='', files=[file['id']], key=key).status_code == 200
        assert chat(a, p, body='', files=[file['id']], key=key).status_code == 200
        d = a.get(f"{BASE}/{p['id']}").json()
        assert d['messages'][-1]['files'][0]['id'] == file['id']
        assert a.get(f"{BASE}/{p['id']}/files/{file['id']}").content == b'attachment'
        assert upload(w, p, worker=True).status_code == 201
        assert finish(w, p).json()['status'] == 'queued'
        assert chat(a, p, body='', files=[file['id']], key=key).status_code == 200
        assert chat(a, p, files=[file['id']], version=1).status_code == 409
        snapshot = claim(w).json()['project']
        assert any(f['id'] == file['id'] and f['kind'] == 'input' for f in snapshot['files'])


def test_chat_rejects_foreign_files_and_preserves_staged_upload_on_stale_version(app, client):
    admin(client)
    with member(app, client) as a, member(app, client, 'chat_other') as b:
        p, other = create(a), create(b)
        f = staged(b, other).json()
        assert chat(a, p, files=[f['id']]).status_code == 409
        assert chat(b, p).status_code == 404
        own = staged(a, p).json()
        assert chat(a, p, files=[own['id']], version=1).status_code == 409
        assert a.get(f"{BASE}/{p['id']}").json()['status'] == 'draft'
        assert chat(a, p, files=[own['id']]).status_code == 200


def test_completed_project_can_continue_in_chat_but_cancelled_cannot(app, client):
    admin(client)
    with member(app, client) as a, executor(app) as w:
        p = create(a)
        chat(a, p)
        claim(w)
        upload(w, p, worker=True)
        assert finish(w, p).status_code == 200
        action(a, p, 'accept', 1)
        assert upload(a, p).status_code == 409  # Legacy endpoint retains its closed-project contract.
        f = staged(a, p).json()
        assert chat(a, p, files=[f['id']], version=1).status_code == 200
        d = a.get(f"{BASE}/{p['id']}").json()
        assert d['version'] == 1 and d['status'] == 'queued'
        assert any(f['kind'] == 'output' for f in d['files'])
        action(a, p, 'cancel', 1)
        assert chat(a, p, version=1).status_code == 409
        assert staged(a, p).status_code == 409


def test_project_computer_visibility_and_unstarted_admin_assignment(app, client):
    admin(client)
    machine = computer(client)
    with assigned_member(app, client, machine, 'chat_assigned') as a, computer_client(app, machine) as w:
        p = create(a)
        detail = a.get(f"{BASE}/{p['id']}").json()
        assert detail['executor']['id'] == machine['id'] and not detail['executor']['online']
        assert a.post(f"{BASE}/{p['id']}/executor", json={'executor_id': None}).status_code == 403
        assert a.post(BASE, json={'title': 'invalid', 'kind': 'other', 'executor_id': 'unshared-computer'},
                      headers={'Idempotency-Key': uuid4().hex}).status_code == 403
        admin_project = client.post(BASE, json={'title': 'admin chat', 'kind': 'other', 'executor_id': machine['id']},
                                    headers={'Idempotency-Key': uuid4().hex}).json()
        assert admin_project['executor_id'] == machine['id']
        assert client.post(f"{BASE}/{admin_project['id']}/executor", json={'executor_id': None}).status_code == 200
        assert client.post(f"{BASE}/{admin_project['id']}/executor", json={'executor_id': machine['id']}).status_code == 200
        chat(a, p)
        assert claim(w).json()['project']['id'] == p['id']
        assert a.get(f"{BASE}/{p['id']}").json()['executor']['online']
        assert client.post(f"{BASE}/{p['id']}/executor", json={'executor_id': None}).status_code == 404
