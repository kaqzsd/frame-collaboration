from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import select

from conftest import admin
from remote_platform import project_files
from remote_platform.database import Database
from remote_platform.models import Setting
from remote_platform.project_models import Project, ProjectFile, ProjectMessage
from test_project_chat import chat, staged
from test_project_executors import computer, computer_client
from test_project_worker import setup_worker
from test_projects import BASE, action, claim, create, executor, finish, member, upload


def test_owner_deletes_only_their_project_messages_and_all_its_files(app, client, tmp_path):
    admin(client)
    with member(app, client) as a, member(app, client, 'another_owner') as b, executor(app) as worker:
        p, other = create(a), create(b)
        other_file = upload(b, other).json()
        committed = upload(a, p).json()
        staged_file = staged(a, p).json()
        assert action(a, p, 'submit').status_code == 200
        assert claim(worker).json()['project']['id'] == p['id']
        abandoned = upload(worker, p, worker=True, name='first-output.txt').json()
        assert finish(worker, p, 'failed').status_code == 200
        assert action(a, p, 'retry').status_code == 200
        assert claim(worker).json()['project']['id'] == p['id']
        published = upload(worker, p, worker=True).json()
        assert finish(worker, p).json()['version'] == 1
        url = f"{BASE}/{p['id']}"
        assert b.delete(url).status_code == 404
        assert client.delete(url).status_code == 404
        assert a.delete(url, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
        assert a.get(f"{url}/files/{published['id']}").status_code == 200
        deleted = a.delete(url)
        assert deleted.status_code == 200 and deleted.json() == {'ok': True}
        assert a.get(url).status_code == 404 and a.delete(url).status_code == 404
        assert a.get(BASE).json()['items'] == [] and chat(a, p, version=1).status_code == 404
        for f in (committed, staged_file, abandoned, published):
            assert not (tmp_path / 'project-files' / f['id']).exists()
            assert a.get(f"{url}/files/{f['id']}").status_code == 404
        assert b.get(f"{BASE}/{other['id']}/files/{other_file['id']}").content == b'hello'
        with app.state.db.read() as s:
            assert s.get(Project, p['id']) is None
            for table in (ProjectMessage, ProjectFile):
                assert not s.scalars(select(table).where(table.project_id == p['id'])).all()


def test_live_computer_requires_stop_but_queued_project_can_be_deleted(app, client):
    admin(client)
    p, queued = create(client), create(client)
    assert action(client, p, 'submit').status_code == 200
    with executor(app) as worker:
        assert claim(worker).json()['project']['id'] == p['id']
        assert action(client, queued, 'submit').status_code == 200
        assert client.delete(f"{BASE}/{queued['id']}").json() == {'ok': True}
        url = f"{BASE}/{p['id']}"
        assert client.delete(url).status_code == 409
        with app.state.db.write() as s:
            s.get(Project, p['id']).lease_until = 0
        assert client.delete(url).status_code == 409
        assert action(client, p, 'cancel').json()['cancel_requested']
        assert client.delete(url).status_code == 409
        assert finish(worker, p, 'cancelled').status_code == 200
        assert client.delete(url).json() == {'ok': True}
        assert claim(worker).json()['project'] is None


def test_running_direct_project_cannot_be_revived_by_late_reply(app, client, monkeypatch):
    admin(client)
    direct = app.state.direct_replies
    monkeypatch.setattr(direct.settings, 'sub2api_api_key', SecretStr('synthetic-gateway-credential'))
    monkeypatch.setattr(direct.settings, 'sub2api_model', 'unit-model')
    p = client.post(BASE, json={'title': '直连接口', 'kind': 'other', 'execution_mode': 'sub2api'},
                    headers={'Idempotency-Key': uuid4().hex}).json()
    with monkeypatch.context() as patch:
        patch.setattr(direct, 'respond', AsyncMock())
        assert chat(client, p).status_code == 200
    run = direct._reserve(p['id'])
    assert run and client.delete(f"{BASE}/{p['id']}").json() == {'ok': True}
    assert not direct._finish(p['id'], run, reply='late response')
    assert direct._reserve(p['id']) is None
    assert client.get(f"{BASE}/{p['id']}").status_code == 404


def test_rolled_back_deletion_keeps_downloads_and_messages(app, client, monkeypatch):
    admin(client)
    p = create(client)
    metadata = upload(client, p).json()
    url = f"{BASE}/{p['id']}"
    previous = client.get(url).json()
    write = app.state.db.write

    @contextmanager
    def failed_write():
        with write() as session:
            yield session
            raise RuntimeError('simulated transaction failure')

    with monkeypatch.context() as patch:
        patch.setattr(app.state.db, 'write', failed_write)
        with pytest.raises(RuntimeError, match='simulated transaction failure'):
            client.delete(url)
    assert client.get(url).json() == previous
    assert client.get(f"{url}/files/{metadata['id']}").content == b'hello'


def test_committed_file_cleanup_retries_after_restart(app, client, tmp_path, monkeypatch):
    admin(client)
    p = create(client)
    f = upload(client, p).json()
    target = tmp_path / 'project-files' / f['id']
    original_unlink = Path.unlink

    def fail_once(path, **kwargs):
        if path == target:
            raise PermissionError('simulated temporarily locked file')
        return original_unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', fail_once)
        assert client.delete(f"{BASE}/{p['id']}").json() == {'ok': True}
    assert target.is_file() and client.get(f"{BASE}/{p['id']}/files/{f['id']}").status_code == 404
    new_db = Database(tmp_path / 'platform.db')
    try:
        key = project_files.DELETED_FILES + p['id']
        with new_db.read() as s:
            assert s.get(Setting, key) is not None and s.get(Project, p['id']) is None
        project_files.cleanup_deleted(new_db, target.parent)
        project_files.cleanup_deleted(new_db, target.parent)
        assert not target.exists()
        with new_db.read() as s:
            assert s.get(Setting, key) is None
    finally:
        new_db.engine.dispose()


@pytest.mark.asyncio
async def test_lost_finish_then_deleted_confirms_only_original_worker_receipt(app, client, tmp_path):
    admin(client)
    p = create(client)
    assert action(client, p, 'submit').status_code == 200
    worker, model = setup_worker(app, tmp_path)
    original_call = worker.api.call

    async def lose_finish(method, path, **kwargs):
        response = await original_call(method, path, **kwargs)
        if path.endswith('/finish'):
            raise httpx.ReadError('simulated lost finish response')
        return response

    worker.api.call = lose_finish
    try:
        with pytest.raises(httpx.ReadError):
            await worker.once()
        old_key = worker.api.claim_key
        assert client.delete(f"{BASE}/{p['id']}").json() == {'ok': True}
        queued = create(client)
        assert action(client, queued, 'submit').status_code == 200
        with computer_client(app, computer(client)) as another:
            assert claim(another, old_key).status_code == 409
        worker.api.call = original_call
        assert await worker.once() and not worker.journal_path.exists()
        assert len(model.calls) == 1 and client.get(f"{BASE}/{queued['id']}").json()['status'] == 'queued'
        assert await worker.once() and len(model.calls) == 2
    finally:
        await worker.api.close()


def test_deleted_failure_receipt_keeps_original_computer_after_reassignment(app, client):
    admin(client)
    p = create(client)
    machine = computer(client)
    assert action(client, p, 'submit').status_code == 200
    key = uuid4().hex
    with executor(app) as original, computer_client(app, machine) as replacement:
        assert claim(original, key).json()['project']['id'] == p['id']
        assert finish(original, p, 'failed').status_code == 200
        assert client.post(f"{BASE}/{p['id']}/executor", json={'executor_id': machine['id']}).status_code == 200
        assert client.delete(f"{BASE}/{p['id']}").json() == {'ok': True}
        assert claim(replacement, key).status_code == 409
        assert claim(original, key).json() == {'already_finished': True, 'project': None}
