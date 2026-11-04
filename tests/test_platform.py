from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select

from remote_platform.models import Actor, Artifact, Attempt, Transfer, now, uid
from remote_platform.service import Problem
from conftest import admin, guest, job


def online(app):
    service = app.state.service
    epoch = service.hello("ai-server", service.registry.capabilities())["epoch"]
    service.heartbeat("ai-server", epoch, "idle", {})
    return service, epoch


def report(service, epoch, assignment, status, seq, **extra):
    event = {
        "attempt_id": assignment["attempt_id"],
        "fence": assignment["fence"],
        "event_id": uid(),
        "seq": seq,
        "status": status,
        **extra,
    }
    return service.worker_event("ai-server", epoch, event), event


def ready_artifact(app, client):
    j = job(client).json()
    service, epoch = online(app)
    a = service.claim("ai-server", epoch)
    metadata = {"id": uid(), "name": "video.mp4", "mime": "video/mp4", "size": 100, "sha256": "a" * 64}
    report(service, epoch, a, "ready", 1, artifacts=[metadata])
    return j, metadata, service, epoch


def test_guest_needs_no_account_and_session_is_stable(client):
    first = guest(client)
    second = guest(client)
    assert first["id"] == second["id"]
    assert first["role"] == "guest"
    assert "HttpOnly" in next(iter(client.cookies.jar))._rest


def test_no_daily_or_active_job_quota(client):
    guest(client)
    for n in range(24):
        assert job(client, prompt=f"scene {n}").status_code == 201
    assert len(client.get("/api/v1/jobs").json()["items"]) == 24


def test_idempotent_submission_and_conflict(client):
    guest(client)
    first = job(client, key="same").json()
    assert job(client, key="same").json()["id"] == first["id"]
    assert job(client, prompt="different", key="same").status_code == 409


def test_csrf_and_foreign_origin_are_rejected(client):
    guest(client)
    client.headers.pop("x-csrf-token")
    assert job(client).status_code == 403
    assert (
        client.post("/api/v1/auth/guest", headers={"Origin": "https://attacker.example"}).status_code == 403
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"workflow": {}},
        {"node_id": "1"},
        {"seed": "9223372036854775808"},
        {"seed": 123},
        {"input_id": "../../etc/passwd"},
    ],
)
def test_reject_arbitrary_nodes_paths_and_unsafe_seed(client, extra):
    guest(client)
    assert job(client, **extra).status_code in {400, 422}


def test_guest_cannot_see_or_cancel_another_guest(app, client):
    guest(client)
    first = job(client).json()
    with TestClient(app) as other:
        guest(other)
        assert other.get(f"/api/v1/jobs/{first['id']}").status_code == 404
        assert other.post(f"/api/v1/jobs/{first['id']}/cancel").status_code == 404
        assert other.get("/api/v1/jobs?all=true").json()["items"] == []


def test_admin_automatically_prioritized_and_never_preempts(app, client):
    guest(client)
    first, second = job(client).json(), job(client).json()
    service, epoch = online(app)
    current = service.claim("ai-server", epoch)
    assert current["job_id"] == first["id"]
    admin(client)
    priority = job(client).json()
    assert priority["priority"] == 100
    assert service.claim("ai-server", epoch)["job_id"] == first["id"]
    report(service, epoch, current, "cancelled", 1)
    service.heartbeat("ai-server", epoch, "idle", {})
    assert service.claim("ai-server", epoch)["job_id"] == priority["id"]
    assert client.get(f"/api/v1/jobs/{second['id']}").json()["prompt"] == "其他访客的任务"


def test_manual_promote_and_guest_forbidden(app, client):
    guest(client)
    first, last = job(client).json(), job(client).json()
    assert client.post(f"/api/v1/jobs/{last['id']}/promote").status_code == 403
    admin(client)
    assert client.post(f"/api/v1/jobs/{last['id']}/promote").status_code == 200
    service, epoch = online(app)
    assert service.claim("ai-server", epoch)["job_id"] == last["id"]
    assert client.get(f"/api/v1/jobs/{first['id']}").json()["queue_position"] == 1


def test_concurrent_claims_share_one_persistent_slot(app, client):
    guest(client)
    for _ in range(8):
        job(client)
    service, epoch = online(app)
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda _: service.claim("ai-server", epoch), range(12)))
    assert len({r["attempt_id"] for r in results}) == 1
    with app.state.db.read() as s:
        assert s.scalar(select(func.count()).select_from(Attempt).where(Attempt.released_at.is_(None))) == 1


def test_expired_lease_never_requeues_or_duplicates(app, client):
    guest(client)
    job(client)
    service, epoch = online(app)
    assigned = service.claim("ai-server", epoch)
    with app.state.db.write() as s:
        s.get(Attempt, assigned["attempt_id"]).lease_until = now() - 1
    service.maintenance()
    assert client.get(f"/api/v1/jobs/{assigned['job_id']}").json()["status"] == "recovery_required"
    assert service.claim("ai-server", epoch)["attempt_id"] == assigned["attempt_id"]


def test_old_worker_epoch_is_rejected(app, client):
    guest(client)
    service, old = online(app)
    service.hello("ai-server", service.registry.capabilities())
    with pytest.raises(Problem, match="Stale"):
        service.claim("ai-server", old)


def test_event_replay_does_not_duplicate_output(app, client):
    guest(client)
    job(client)
    service, epoch = online(app)
    assigned = service.claim("ai-server", epoch)
    output = {"id": uid(), "name": "video.mp4", "mime": "video/mp4", "size": 1234, "sha256": "b" * 64}
    _, event = report(service, epoch, assigned, "ready", 1, artifacts=[output])
    assert service.worker_event("ai-server", epoch, event)["acked"] == event["event_id"]
    with app.state.db.read() as s:
        assert s.scalar(select(func.count()).select_from(Artifact)) == 1
        artifact = s.get(Artifact, output["id"])
        assert abs(artifact.expires_at - now() - 15 * 86400) < 3


def test_cancel_queued_and_pause_scheduler(app, client):
    guest(client)
    j = job(client).json()
    assert client.post(f"/api/v1/jobs/{j['id']}/cancel").json()["status"] == "cancelled"
    admin(client)
    assert client.post("/api/v1/admin/scheduler/pause", json={"paused": True}).status_code == 200
    privileged = job(client).json()
    service, epoch = online(app)
    assert service.claim("ai-server", epoch)["job_id"] == privileged["id"]


def image_bytes():
    buffer = BytesIO()
    Image.new("RGB", (64, 64), "blue").save(buffer, "PNG")
    return buffer.getvalue()


def test_input_is_private_and_can_only_bind_once(app, client):
    guest(client)
    upload = client.post("/api/v1/uploads", content=image_bytes()).json()
    first = job(client, workflow_id="h3-i2v", input_id=upload["id"], key="image-job")
    assert first.status_code == 201
    assert job(client, workflow_id="h3-i2v", input_id=upload["id"], key="image-job").status_code == 201
    assert job(client, workflow_id="h3-i2v", input_id=upload["id"]).status_code == 400
    assert client.delete(f"/api/v1/uploads/{upload['id']}").status_code == 409


def test_invalid_upload_and_capacity_release(app, client):
    guest(client)
    assert client.post("/api/v1/uploads", content=b"not an image").status_code == 400
    for _ in range(10):
        assert client.post("/api/v1/uploads", content=image_bytes()).status_code == 201
    assert client.post("/api/v1/uploads", content=image_bytes()).status_code == 429
    with app.state.db.read() as s:
        assert s.scalar(select(func.sum(Artifact.reserved))) == 0


def test_transfer_ticket_once_bound_and_refreshable(app, client):
    who = guest(client)
    _, metadata, service, epoch = ready_artifact(app, client)
    with app.state.db.read() as s:
        actor = s.get(Actor, who["id"])
    transfer = service.create_transfer(actor, metadata["id"])
    with app.state.db.write() as s:
        s.get(Transfer, transfer["id"]).fingerprint = "FP"
    request = {
        "type": "transfer.redeem",
        "transfer_id": transfer["id"],
        "generation": 1,
        "ticket": transfer["ticket"],
        "redemption_id": "connection-1",
        "fingerprint": "FP",
    }
    assert service.transfer_authorize("ai-server", request)["artifact"]["id"] == metadata["id"]
    assert service.transfer_authorize("ai-server", request)["lease_seconds"] == 90
    with pytest.raises(Problem):
        service.transfer_authorize("ai-server", {**request, "redemption_id": "connection-2"})
    with app.state.db.write() as s:
        s.get(Transfer, transfer["id"]).ticket_until = now() - 5
    assert (
        service.transfer_authorize(
            "ai-server", {"type": "transfer.renew", "transfer_id": transfer["id"], "generation": 1}
        )["lease_seconds"]
        == 90
    )
    new = service.create_transfer(actor, metadata["id"], transfer["id"])
    assert new["generation"] == 2
    with pytest.raises(Problem):
        service.transfer_authorize("ai-server", request)


def test_transfer_ownership_and_expiration(app, client):
    guest(client)
    _, metadata, _, _ = ready_artifact(app, client)
    with TestClient(app) as other:
        guest(other)
        assert other.post("/api/v1/transfers", json={"artifact_id": metadata["id"]}).status_code == 404
    with app.state.db.write() as s:
        s.get(Artifact, metadata["id"]).expires_at = now() - 1
    assert client.post("/api/v1/transfers", json={"artifact_id": metadata["id"]}).status_code == 410


def test_pending_input_is_not_cleaned_for_active_job(app, client):
    guest(client)
    upload = client.post("/api/v1/uploads", content=image_bytes()).json()
    j = job(client, workflow_id="h3-i2v", input_id=upload["id"]).json()
    with app.state.db.write() as s:
        s.get(Artifact, upload["id"]).expires_at = now() - 1
    assert app.state.service.maintenance() == []
    client.post(f"/api/v1/jobs/{j['id']}/cancel")
    assert app.state.service.maintenance() == [upload["id"]]


def test_admin_queue_over_one_page_still_shows_oldest_waiting_first(app, client):
    guest(client)
    ids = [job(client, prompt=f"waiting {i}").json()["id"] for i in range(55)]
    admin(client)
    first = client.get("/api/v1/jobs?all=true").json()
    assert [j["id"] for j in first["items"]] == ids[:50]
    second = client.get(f"/api/v1/jobs?all=true&before={first['next_cursor']}").json()
    assert [j["id"] for j in second["items"]] == ids[50:]


def test_submission_permission_revoked_on_cancel_and_expired_lease(app, client):
    guest(client)
    j = job(client).json()
    service, epoch = online(app)
    a = service.claim("ai-server", epoch)
    assert service.submit_permission("ai-server", epoch, a)["allowed"]
    client.post(f"/api/v1/jobs/{j['id']}/cancel")
    assert not service.submit_permission("ai-server", epoch, a)["allowed"]
    with app.state.db.write() as s:
        s.get(Attempt, a["attempt_id"]).lease_until = now() - 1
    with pytest.raises(Problem):
        service.submit_permission("ai-server", epoch, a)


def test_late_progress_cannot_regress_completed_job_or_block_outbox(app, client):
    guest(client)
    j, metadata, service, epoch = ready_artifact(app, client)
    with app.state.db.read() as s:
        from remote_platform.models import Job

        job_row = s.scalar(select(Job).where(Job.id == j["id"]))
        attempt = s.get(Attempt, job_row.attempt_id)
        assignment = {"attempt_id": attempt.id, "fence": attempt.fence}
    ack, event = report(service, epoch, assignment, "generating", 2)
    assert ack["acked"] == event["event_id"]
    assert client.get(f"/api/v1/jobs/{j['id']}").json()["status"] == "ready"
