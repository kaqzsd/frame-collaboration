"""Computer owners can share only their own execution scope; never OpenAI credentials."""
import secrets
import json
from typing import Literal

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .models import Actor, now
from .project_models import Project, ProjectExecutor, ProjectGrant, ProjectMember, ProjectPairing, ProjectUsage
from .service import Problem, digest


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class HostPermission(Input):
    can_host: bool


class ComputerSettings(Input):
    accepting: bool


class RecoveryConfirmation(Input):
    stopped_confirmed: bool


class GrantSettings(Input):
    active: bool
    daily_limit: int = Field(default=0, ge=0, le=100)


class PairRequest(Input):
    code: str = Field(min_length=20, max_length=100)
    nonce: str = Field(pattern=r'^[a-f0-9]{64}$')
    label: str | None = Field(default=None, min_length=1, max_length=80)


class Presence(Input):
    state: Literal['checked', 'ready', 'stopped', 'auth_required', 'error']


class ModelChoice(Input):
    id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$')
    name: str = Field(min_length=1, max_length=100)
    default: bool = False
    reasoning_efforts: list[str] = Field(default_factory=list, max_length=20)
    default_reasoning_effort: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{0,31}$')


class ModelCatalog(Input):
    models: list[ModelChoice] = Field(max_length=100)


def usage_day():
    # The site's daily round limit uses Asia/Shanghai. It is not a Plus quota estimate.
    return (now() + 8 * 3600) // 86400


class Hosts:
    def __init__(self, db, settings, throttle):
        self.db, self.settings, self.throttle = db, settings, throttle

    def can_host(self, s, actor):
        m = s.get(ProjectMember, actor.id)
        return actor.role == 'admin' or bool(actor.role == 'member' and m and m.active and m.can_host)

    def enabled(self, s, row):
        if not row or not row.active:
            return False
        owner = s.get(Actor, row.owner_id) if row.owner_id else None
        return self.can_host(s, owner) if owner else row.owner_id is None

    def managed(self, s, executor_id, actor, *, owner_only=False):
        row = s.get(ProjectExecutor, executor_id)
        if not self.can_host(s, actor) or not row or ((owner_only or actor.role != 'admin') and row.owner_id != actor.id):
            raise Problem('NOT_FOUND', '找不到你可管理的制作电脑', 404)
        return row

    def granted(self, s, executor_id, actor):
        row = s.get(ProjectExecutor, executor_id)
        if row and row.owner_id == actor.id and self.can_host(s, actor):
            return True
        grant = s.get(ProjectGrant, (executor_id, actor.id))
        return bool(grant and grant.active)

    def choose(self, s, executor_id, actor):
        if executor_id is None:
            m = s.get(ProjectMember, actor.id)
            if actor.role == 'admin' or (m and m.executor_id is None):
                return None
        elif self.granted(s, executor_id, actor):
            row = s.get(ProjectExecutor, executor_id)
            if self.enabled(s, row):
                return row
            raise Problem('EXECUTOR_UNAVAILABLE', '这台电脑已停用，请选择其他获准的电脑', 409)
        raise Problem('FORBIDDEN', '你没有使用这台制作电脑的权限', 403)

    def grant(self, s, executor_id, user_id, daily_limit=0, *, approved=True):
        if executor_id:
            row = s.get(ProjectGrant, (executor_id, user_id))
            if row:
                # Another invitation must not silently revoke an existing approval.
                row.active, row.daily_limit = row.active or approved, daily_limit
            else:
                s.add(ProjectGrant(executor_id=executor_id, user_id=user_id, daily_limit=daily_limit, active=approved))

    def available(self, s, actor):
        return [r for r in s.scalars(select(ProjectExecutor).order_by(ProjectExecutor.created_at))
                if self.enabled(s, r) and self.granted(s, r.id, actor)]

    def usage(self, s, executor_id, user_id):
        row = s.get(ProjectUsage, (executor_id, user_id, usage_day()))
        return row.rounds if row else 0

    def may_claim(self, s, row, actor):
        if not self.granted(s, row.id, actor):
            return False
        grant = s.get(ProjectGrant, (row.id, actor.id))
        return not grant or not grant.daily_limit or self.usage(s, row.id, actor.id) < grant.daily_limit

    def count_claim(self, s, executor_id, user_id):
        if executor_id:
            row = s.get(ProjectUsage, (executor_id, user_id, usage_day()))
            if row:
                row.rounds += 1
            else:
                s.add(ProjectUsage(executor_id=executor_id, user_id=user_id, day=usage_day(), rounds=1))

    def summary(self, s, row):
        active = self.enabled(s, row)
        online = active and bool(row.last_seen) and now() - row.last_seen < 90
        state = ('disabled' if not active else 'paused' if not row.accepting else
                 row.runner_state if row.runner_state in {'auth_required', 'error'} else
                 'ready' if online else 'never_connected' if not row.connected_at else
                 row.runner_state if row.runner_state in {'checked', 'stopped'} else 'offline')
        owner = s.get(Actor, row.owner_id) if row.owner_id else None
        return {'id': row.id, 'label': row.label, 'owner': owner.name if owner else '站主',
                'active': active, 'accepting': row.accepting, 'online': online, 'state': state,
                'last_seen': row.last_seen, 'connected_at': row.connected_at, 'reported_at': row.reported_at,
                'created_at': row.created_at, 'models': json.loads(row.models_json), 'models_at': row.models_at}

    def legacy(self, s):
        from .models import Setting
        setting = s.get(Setting, 'projects.last_seen')
        last = int(setting.value) if setting else 0
        disabled = s.get(Setting, 'projects.legacy_disabled')
        active = bool(self.settings.project_worker_token) and not (disabled and disabled.value == '1')
        online = bool(active and last and now() - last < 90)
        return {'id': None, 'label': '站主制作电脑', 'owner': '站主', 'active': active,
                'accepting': True, 'online': online,
                'state': 'ready' if online else 'offline' if active else 'unassigned',
                'last_seen': last, 'connected_at': last, 'reported_at': last, 'created_at': 0}

    def install(self, router, auth, member, admin, note):
        def host(actor=Depends(member)):
            with self.db.read() as s:
                if not self.can_host(s, actor):
                    raise Problem('HOST_PERMISSION_REQUIRED', '请让站主开启「接入电脑与邀请朋友」权限', 403)
            return actor
        self.host = host

        @router.get('/connection-options')
        def options(actor=Depends(member)):
            with self.db.read() as s:
                items = [self.summary(s, r) for r in self.available(s, actor)]
                m = s.get(ProjectMember, actor.id)
                legacy = self.legacy(s)
                if legacy['active'] and (actor.role == 'admin' or m and m.executor_id is None):
                    items.append(legacy)
                pending = s.scalar(select(func.count()).select_from(ProjectGrant).where(
                    ProjectGrant.user_id == actor.id, ProjectGrant.active.is_(False))) or 0
                available = self.settings.sub2api_available(actor)
                return {'items': items, 'default_executor_id': m.executor_id if m else None, 'pending_approvals': pending,
                        'sub2api': {'available': available, 'model': self.settings.sub2api_model if available else None}}

        @router.post('/members/{user_id}/hosting')
        def permission(user_id: str, data: HostPermission, actor=Depends(admin)):
            with self.db.write() as s:
                m = s.get(ProjectMember, user_id)
                if not m or not m.active:
                    raise Problem('NOT_FOUND', '找不到有效成员', 404)
                m.can_host = data.can_host
                if not data.can_host:
                    ids = list(s.scalars(select(ProjectExecutor.id).where(ProjectExecutor.owner_id == user_id)))
                    for p in s.scalars(select(Project).where(Project.executor_id.in_(ids), Project.claim_active.is_(True))):
                        p.cancel_requested = True
            return {'ok': True}

        @router.post('/executors/{executor_id}/settings')
        def computer_settings(executor_id: str, data: ComputerSettings, actor=Depends(host)):
            with self.db.write() as s:
                row = self.managed(s, executor_id, actor)
                row.accepting = data.accepting
            return {'ok': True}

        @router.post('/executors/{executor_id}/recover')
        def recover_computer(executor_id: str, data: RecoveryConfirmation, actor=Depends(host)):
            if not data.stopped_confirmed:
                raise Problem('CONFIRM_REQUIRED', '请先在电脑上确认旧任务进程已停止', 409)
            with self.db.write() as s:
                self.managed(s, executor_id, actor)
                claims = list(s.scalars(select(Project).where(Project.executor_id == executor_id, Project.claim_active.is_(True))))
                if any(p.lease_until >= now() for p in claims):
                    raise Problem('EXECUTOR_BUSY', '仍有有效任务心跳，不能解除占用', 409)
                for p in claims:
                    p.claim_active, p.cancel_requested, p.status = False, False, 'failed'
                    note(s, p, '电脑管理者已确认旧进程停止，可以重试本轮。')
            return {'ok': True, 'recovered': len(claims)}

        @router.get('/executors/{executor_id}/members')
        def shares(executor_id: str, actor=Depends(host)):
            with self.db.read() as s:
                self.managed(s, executor_id, actor)
                rows = s.execute(select(ProjectGrant, Actor).join(Actor, Actor.id == ProjectGrant.user_id)
                                 .where(ProjectGrant.executor_id == executor_id).order_by(ProjectGrant.created_at))
                return {'items': [{'id': a.id, 'name': a.name, 'active': r.active, 'daily_limit': r.daily_limit,
                                  'today_rounds': self.usage(s, executor_id, a.id)} for r, a in rows]}

        @router.post('/executors/{executor_id}/members/{user_id}')
        def change_share(executor_id: str, user_id: str, data: GrantSettings, actor=Depends(host)):
            with self.db.write() as s:
                self.managed(s, executor_id, actor)
                grant = s.get(ProjectGrant, (executor_id, user_id))
                if not grant:
                    raise Problem('NOT_FOUND', '此成员没有加入这台电脑', 404)
                grant.active, grant.daily_limit = data.active, data.daily_limit
                if not data.active:
                    for p in s.scalars(select(Project).where(Project.executor_id == executor_id, Project.user_id == user_id)):
                        if p.claim_active:
                            p.cancel_requested = True
                        elif p.status not in {'completed', 'cancelled'}:
                            p.status = 'cancelled'
                        note(s, p, '电脑主人已停止向此项目提供制作服务。')
            return {'ok': True}

        @router.post('/executors/{executor_id}/pairing')
        def pairing(executor_id: str, request: Request, actor=Depends(host)):
            self.throttle(('pair-create', actor.id), 20, 3600)
            with self.db.write() as s:
                row = self.managed(s, executor_id, actor, owner_only=True)
                if not self.enabled(s, row):
                    raise Problem('EXECUTOR_UNAVAILABLE', '电脑已停用，请先启用', 409)
                if s.scalar(select(Project.id).where(Project.executor_id == row.id, Project.claim_active.is_(True))):
                    raise Problem('EXECUTOR_BUSY', '先停止并处理当前任务，再重新连接电脑', 409)
                for old in s.scalars(select(ProjectPairing).where(ProjectPairing.executor_id == row.id)):
                    old.revoked = True
                code = 'FRAME-' + secrets.token_urlsafe(24)
                expiry = now() + 600
                s.add(ProjectPairing(code_hash=digest(code), executor_id=row.id, expires_at=expiry))
                return {'code': code, 'expires_at': expiry, 'label': row.label}

    def install_worker(self, worker, worker_auth, check_executor):
        @worker.post('/models', dependencies=[Depends(worker_auth)])
        def models(data: ModelCatalog, request: Request):
            if len({m.id for m in data.models}) != len(data.models) or sum(m.default for m in data.models) > 1:
                raise Problem('MODEL_CATALOG_INVALID', '模型列表格式不正确')
            import re
            for m in data.models:
                if (len(set(m.reasoning_efforts)) != len(m.reasoning_efforts)
                        or any(not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', e) for e in m.reasoning_efforts)
                        or m.default_reasoning_effort and m.default_reasoning_effort not in m.reasoning_efforts):
                    raise Problem('MODEL_CATALOG_INVALID', '推理强度列表格式不正确')
            with self.db.write() as s:
                executor_id = check_executor(s, request)
                if not executor_id:
                    raise Problem('SCOPED_COMPUTER_REQUIRED', '请使用独立电脑连接', 409)
                row = s.get(ProjectExecutor, executor_id)
                row.models_json = json.dumps([m.model_dump(exclude=set() if m.reasoning_efforts else
                    {'reasoning_efforts', 'default_reasoning_effort'}) for m in data.models], ensure_ascii=False)
                row.models_at = now()
            return {'ok': True}

        @worker.post('/connect')
        def connect(data: PairRequest, request: Request):
            self.throttle(('pair-redeem', request.client.host), 20, 900)
            with self.db.write() as s:
                pair = s.get(ProjectPairing, digest(data.code))
                row = s.get(ProjectExecutor, pair.executor_id) if pair else None
                if not pair or pair.revoked or pair.expires_at <= now() or not self.enabled(s, row):
                    raise Problem('PAIR_INVALID', '连接码已失效，请在网站重新生成', 400)
                nonce = digest(data.nonce)
                # The high-entropy pairing code and client nonce are only known at the two endpoints.
                # Determinism allows a lost HTTP response to be retried without storing a raw bearer token.
                token = digest('frame-pair-v1:' + data.code + ':' + data.nonce + ':' + row.id)
                if pair.nonce_hash:
                    if pair.nonce_hash != nonce or row.token_hash != digest(token):
                        raise Problem('PAIR_USED', '连接码已使用，请重新生成', 409)
                else:
                    if s.scalar(select(Project.id).where(Project.executor_id == row.id, Project.claim_active.is_(True))):
                        raise Problem('EXECUTOR_BUSY', '这台电脑仍有未结束任务，连接没有更换', 409)
                    pair.nonce_hash = nonce
                    row.token_hash, row.last_seen = digest(token), 0
                    row.connected_at, row.reported_at, row.runner_state = now(), now(), 'auth_required'
                    if data.label:
                        row.label = data.label
                return {'protocol': 2, 'executor_id': row.id, 'label': row.label, 'token': token}

        @worker.post('/presence', dependencies=[Depends(worker_auth)])
        def presence(data: Presence, request: Request):
            with self.db.write() as s:
                executor_id = check_executor(s, request)
                if not executor_id:
                    raise Problem('SCOPED_COMPUTER_REQUIRED', '请使用独立电脑连接', 409)
                row = s.get(ProjectExecutor, executor_id)
                # A read-only connection check must not mark an actively polling runner as stopped.
                if data.state != 'checked' or not row.last_seen or now() - row.last_seen >= 90:
                    row.runner_state = data.state
                    row.last_seen = now() if data.state == 'ready' else 0
                row.connected_at = row.connected_at or now()
                row.reported_at = now()
                return {'ok': True, 'accepting': row.accepting}
