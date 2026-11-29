"""Project collaboration records. Kept separate from the GPU queue."""
from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, now, uid


class ProjectExecutor(Base):
    __tablename__ = 'project_executors'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    label: Mapped[str] = mapped_column(String)
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey('users.id'))
    accepting: Mapped[bool] = mapped_column(Boolean, default=True)
    connected_at: Mapped[int] = mapped_column(Integer, default=0)
    reported_at: Mapped[int] = mapped_column(Integer, default=0)
    runner_state: Mapped[str] = mapped_column(String, default='never_connected')
    models_json: Mapped[str] = mapped_column(Text, default='[]')
    models_at: Mapped[int] = mapped_column(Integer, default=0)


class ProjectMember(Base):
    __tablename__ = 'project_members'
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    executor_id: Mapped[str | None] = mapped_column(ForeignKey('project_executors.id'))
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    can_host: Mapped[bool] = mapped_column(Boolean, default=False)


class ProjectInvite(Base):
    __tablename__ = 'project_invites'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    code_hash: Mapped[str] = mapped_column(String, unique=True)
    label: Mapped[str] = mapped_column(String, default='')
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    expires_at: Mapped[int] = mapped_column(Integer)
    used_by: Mapped[str | None] = mapped_column(ForeignKey('users.id'))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    executor_id: Mapped[str | None] = mapped_column(ForeignKey('project_executors.id'))
    created_by: Mapped[str | None] = mapped_column(ForeignKey('users.id'))
    can_host: Mapped[bool] = mapped_column(Boolean, default=False)
    daily_limit: Mapped[int] = mapped_column(Integer, default=0)
    require_approval: Mapped[bool] = mapped_column(Boolean, default=True)


class ProjectGrant(Base):
    __tablename__ = 'project_grants'
    executor_id: Mapped[str] = mapped_column(ForeignKey('project_executors.id'), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    daily_limit: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now)


class ProjectUsage(Base):
    __tablename__ = 'project_usage'
    executor_id: Mapped[str] = mapped_column(ForeignKey('project_executors.id'), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), primary_key=True)
    day: Mapped[int] = mapped_column(Integer, primary_key=True)
    rounds: Mapped[int] = mapped_column(Integer, default=0)


class ProjectPairing(Base):
    __tablename__ = 'project_pairings'
    code_hash: Mapped[str] = mapped_column(String, primary_key=True)
    executor_id: Mapped[str] = mapped_column(ForeignKey('project_executors.id'), index=True)
    expires_at: Mapped[int] = mapped_column(Integer)
    nonce_hash: Mapped[str | None] = mapped_column(String)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Project(Base):
    __tablename__ = 'projects'
    __table_args__ = (UniqueConstraint('user_id', 'idem_key'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    executor_id: Mapped[str | None] = mapped_column(ForeignKey('project_executors.id'), index=True)
    execution_mode: Mapped[str] = mapped_column(String, server_default='computer', default='computer')
    title: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    brief: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default='draft', index=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    idem_key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[str] = mapped_column(String)
    claim_hash: Mapped[str | None] = mapped_column(String, unique=True)
    claim_active: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_until: Mapped[int] = mapped_column(Integer, default=0)
    input_seq: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    finish_hash: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    updated_at: Mapped[int] = mapped_column(Integer, default=now)
    selected_model: Mapped[str | None] = mapped_column(String)
    reasoning_effort: Mapped[str | None] = mapped_column(String)


class ProjectMessage(Base):
    __tablename__ = 'project_messages'
    __table_args__ = (UniqueConstraint('project_id', 'idem_key'),)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), index=True)
    author: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    body: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=0)
    idem_key: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer, default=now)
    model: Mapped[str | None] = mapped_column(String)
    reasoning_effort: Mapped[str | None] = mapped_column(String)


class ProjectFile(Base):
    __tablename__ = 'project_files'
    __table_args__ = (UniqueConstraint('project_id', 'idem_key'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), index=True)
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    run_hash: Mapped[str | None] = mapped_column(String)
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=0)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String)
    idem_key: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer, default=now)
