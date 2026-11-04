import time
from uuid import uuid4

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return int(time.time())


def uid():
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class Actor(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    role: Mapped[str] = mapped_column(String, default="guest")
    name: Mapped[str] = mapped_column(String, default="游客")
    created_at: Mapped[int] = mapped_column(Integer, default=now)


class LoginSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    csrf: Mapped[str] = mapped_column(String)
    expires_at: Mapped[int] = mapped_column(Integer)


class Account(Base):
    __tablename__ = "accounts"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str] = mapped_column(String)


class Invitation(Base):
    __tablename__ = "invitations"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    code_hash: Mapped[str] = mapped_column(String, unique=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    expires_at: Mapped[int] = mapped_column(Integer)
    used_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    used_at: Mapped[int | None] = mapped_column(Integer)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Worker(Base):
    __tablename__ = "workers"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    last_seen: Mapped[int] = mapped_column(Integer, default=0)
    availability: Mapped[str] = mapped_column(String, default="offline")
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    telemetry: Mapped[dict] = mapped_column(JSON, default=dict)


class Workflow(Base):
    __tablename__ = "workflows"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    template_hash: Mapped[str] = mapped_column(String)
    spec: Mapped[dict] = mapped_column(JSON)


class Job(Base):
    __tablename__ = "jobs"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String, unique=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    workflow_id: Mapped[str] = mapped_column(ForeignKey("workflows.id"))
    template_hash: Mapped[str] = mapped_column(String)
    prompt: Mapped[str] = mapped_column(Text)
    seed: Mapped[str] = mapped_column(String)
    generation_parameters: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    input_id: Mapped[str | None] = mapped_column(String)
    input_ids: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    status: Mapped[str] = mapped_column(String, default="queued")
    phase: Mapped[str] = mapped_column(String, default="queued")
    progress: Mapped[dict] = mapped_column(JSON, default=dict)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    attempt_id: Mapped[str | None] = mapped_column(String)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    idem_key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[str] = mapped_column(String)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    started_at: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String)
    __table_args__ = (
        UniqueConstraint("user_id", "idem_key"),
        Index("ix_queue", "status", "priority", "seq"),
    )


class Attempt(Base):
    __tablename__ = "job_attempts"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    worker_id: Mapped[str] = mapped_column(ForeignKey("workers.id"))
    epoch: Mapped[int] = mapped_column(Integer)
    fence: Mapped[int] = mapped_column(Integer, default=1)
    lease_until: Mapped[int] = mapped_column(Integer)
    released_at: Mapped[int | None] = mapped_column(Integer)
    prompt_id: Mapped[str] = mapped_column(String, default=uid)
    last_seq: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (
        Index("one_gpu_slot", "worker_id", unique=True, sqlite_where=text("released_at IS NULL")),
        Index("one_job_attempt", "job_id", unique=True, sqlite_where=text("released_at IS NULL")),
    )


class JobEvent(Base):
    __tablename__ = "job_events"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String, unique=True, default=uid)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    type: Mapped[str] = mapped_column(String)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer, default=now)


class Artifact(Base):
    __tablename__ = "artifacts"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    attempt_id: Mapped[str | None] = mapped_column(String)
    worker_id: Mapped[str | None] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    availability: Mapped[str] = mapped_column(String, default="pending")
    name: Mapped[str] = mapped_column(String, default="input.jpg")
    mime: Mapped[str] = mapped_column(String, default="image/jpeg")
    size: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String, default="")
    expires_at: Mapped[int] = mapped_column(Integer)
    localized: Mapped[bool] = mapped_column(Boolean, default=False)
    media_info: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")


class Transfer(Base):
    __tablename__ = "transfer_sessions"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id"))
    worker_id: Mapped[str] = mapped_column(String)
    generation: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String, default="connecting")
    ticket_hash: Mapped[str] = mapped_column(String)
    ticket_until: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str | None] = mapped_column(String)
    redemption_id: Mapped[str | None] = mapped_column(String)
    last_activity: Mapped[int] = mapped_column(Integer, default=now)
    browser_id: Mapped[str | None] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String, default="download", server_default="download")


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


class ShoppingRequest(Base):
    __tablename__ = 'shopping_requests'
    __table_args__ = (UniqueConstraint('user_id', 'idem_key'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    idem_key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[str] = mapped_column(String)
    items: Mapped[list] = mapped_column(JSON)
    contact: Mapped[str] = mapped_column(String)
    delivery: Mapped[str] = mapped_column(String)
    address: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default='pending')
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    updated_at: Mapped[int] = mapped_column(Integer, default=now)
