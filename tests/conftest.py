from pathlib import Path

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
import pytest

from remote_platform.app import create_app
from remote_platform.config import Settings

TEST_PASSWORD = "only-for-automated-tests-2026"
TEST_TOKEN = "worker-token-for-automated-tests-only"


@pytest.fixture
def app(tmp_path):
    return create_app(
        Settings(
            data_dir=tmp_path,
            origin="http://testserver",
            upload_min_free=0,
            admin_password_hash=PasswordHasher().hash(TEST_PASSWORD),
            worker_token=TEST_TOKEN,
            project_worker_token='project-worker-token-for-tests',
            stun_url="",
            web_dist=Path("/nonexistent"),
            _env_file=None,
        )
    )


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def guest(client):
    response = client.post("/api/v1/auth/guest")
    assert response.status_code == 200
    client.headers["x-csrf-token"] = response.json()["csrf"]
    return response.json()


def admin(client):
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": TEST_PASSWORD})
    assert response.status_code == 200
    client.headers["x-csrf-token"] = response.json()["csrf"]
    return response.json()


def job(client, prompt="A quiet forest", key=None, **extra):
    from uuid import uuid4

    return client.post(
        "/api/v1/jobs",
        json={"workflow_id": "h3-t2v", "prompt": prompt, **extra},
        headers={"Idempotency-Key": key or str(uuid4())},
    )
