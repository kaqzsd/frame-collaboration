"""Authenticated project inbox and a private, single-slot executor protocol."""
import asyncio
import hashlib
import secrets
import shutil
import json
from urllib.parse import unquote, quote
from typing import Literal

from argon2 import PasswordHasher
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, update

from .models import Account, Actor, Job, LoginSession, Setting, now, uid
from .project_models import Project, ProjectExecutor, ProjectFile, ProjectInvite, ProjectMember, ProjectMessage, ProjectPairing
from .project_hosts import Hosts
from .service import Problem, digest
from . import project_files
from .direct_replies import DirectReplies, FILE_BYTES, TEXT_EXTENSIONS, decode_attachment
from .sub2api_chat import Sub2APIError

FILE_LIMIT = 10 * 1024 * 1024
PROJECT_BUDGET = 200 * 1024 * 1024
GLOBAL_BUDGET = 1024 * 1024 * 1024
CLOSED_CLAIM = 'projects.closed-claim:'
STATES = Literal['draft', 'queued', 'running', 'waiting_input', 'review', 'completed', 'cancelled', 'failed']


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class ExecutorInput(Input):
    label: str = Field(min_length=1, max_length=80)


class AssignmentInput(Input):
    executor_id: str | None = Field(default=None, max_length=36)


class InviteInput(AssignmentInput):
    label: str = Field(default='', max_length=80)
    can_host: bool = False
    daily_limit: int = Field(default=0, ge=0, le=100)
    require_approval: bool = True


class ModelInput(Input):
    model: str | None = Field(default=None, pattern=r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$')


class ReasoningInput(Input):
    reasoning_effort: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{0,31}$')


class JoinInput(Input):
    invitation_code: str = Field(min_length=16, max_length=128)


class RegisterInput(JoinInput):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=False)
    username: str = Field(pattern=r'^[A-Za-z0-9_]{3,32}$')
    password: str = Field(min_length=8, max_length=128)


class ProjectInput(Input):
    execution_mode: Literal['computer', 'sub2api'] = 'computer'
    title: str = Field(min_length=1, max_length=100)
    kind: Literal['website', 'tool', 'document', 'other']
    brief: str = Field(default='', max_length=12000)
    executor_id: str | None = Field(default=None, max_length=36)


class MessageInput(Input):
    body: str = Field(min_length=1, max_length=8000)
    version: int = Field(ge=0)


class ChatInput(Input):
    body: str = Field(default='', max_length=8000)
    version: int = Field(ge=0)
    file_ids: list[str] = Field(default_factory=list, max_length=20)


class ActionInput(Input):
    action: Literal['submit', 'accept', 'cancel', 'retry', 'recover']
    version: int = Field(ge=0)
    stopped_confirmed: bool = False


class DeliveryInput(Input):
    outcome: Literal['review', 'waiting_input', 'failed', 'cancelled']
    body: str = Field(min_length=1, max_length=8000)
    version: int = Field(ge=0)
    model: str | None = Field(default=None, pattern=r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$')
    reasoning_effort: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{0,31}$')


class ClaimInput(Input):
    claim_key: str = Field(min_length=32, max_length=128)
    auth_mode: Literal['chatgpt']
    project_ids: list[str] | None = Field(default=None, max_length=20)
    features: list[Literal['model-selection', 'reasoning-effort']] = Field(default_factory=list, max_length=2)


class PauseInput(Input):
    paused: bool


def as_project(p, owner=None):
    return {**{k: getattr(p, k) for k in ['id', 'title', 'kind', 'brief', 'status', 'version',
            'cancel_requested', 'created_at', 'updated_at', 'executor_id', 'execution_mode', 'selected_model', 'reasoning_effort']}, 'owner': owner,
            'connection_lost': p.claim_active and p.lease_until < now()}


def as_file(f):
    return {k: getattr(f, k) for k in ['id', 'name', 'kind', 'published', 'version', 'size', 'sha256', 'created_at']}


def install_projects(app, db, settings, auth, admin, session_response, throttle):
    router = APIRouter(prefix='/api/v1/projects')
    worker = APIRouter(prefix='/api/v1/project-worker')
    files_dir = settings.data_dir / 'project-files'
    files_dir.mkdir(exist_ok=True)
    upload_slot = asyncio.Semaphore(1)
    hosts = Hosts(db, settings, throttle)
    direct = app.state.direct_replies = DirectReplies(db, settings)

    def require_direct(actor):
        if not settings.sub2api_available(actor):
            raise Problem('SUB2API_UNAVAILABLE', '当前账号的 Sub2API 直连不可用。', 403)

    def computer_project(p):
        if p.execution_mode == 'sub2api':
            raise Problem('DIRECT_PROJECT', '此项目由网站直接调用 Sub2API。', 409)

    def allowed(s, actor):
        membership = s.get(ProjectMember, actor.id)
        return actor.role == 'admin' or (actor.role == 'member' and membership is not None and membership.active)

    def member(actor=Depends(auth)):
        with db.read() as s:
            if not allowed(s, actor):
                raise Problem('PROJECT_INVITE_REQUIRED', '请先使用项目协作邀请码加入', 403)
        return actor

    def owned(s, project_id, actor):
        if not allowed(s, actor):
            raise Problem('PROJECT_INVITE_REQUIRED', '项目协作访问权限已关闭', 403)
        p = s.get(Project, project_id)
        if not p or p.user_id != actor.id:
            raise Problem('NOT_FOUND', '找不到这个项目', 404)
        return p

    def setting(s, key, default='0'):
        row = s.get(Setting, 'projects.' + key)
        return row.value if row else default

    def set_setting(s, key, value):
        s.merge(Setting(key='projects.' + key, value=str(value)))

    def idem(request):
        key = request.headers.get('idempotency-key', '')
        if not 8 <= len(key) <= 128:
            raise Problem('KEY_REQUIRED', '请刷新页面后重试')
        return key

    def note(s, p, body, kind='system', author='系统', key=None):
        msg = ProjectMessage(project_id=p.id, author=author, body=body, kind=kind,
                             version=p.version, idem_key=key)
        s.add(msg)
        p.updated_at = now()
        return msg

    def invite_row(s, code):
        row = s.scalar(select(ProjectInvite).where(ProjectInvite.code_hash == digest(code)))
        if not row or row.revoked or row.used_by or row.expires_at <= now():
            raise Problem('INVITATION_INVALID', '邀请码无效、已使用或已过期')
        if row.created_by:
            creator = s.get(Actor, row.created_by)
            if not creator or not hosts.can_host(s, creator):
                raise Problem('INVITATION_INVALID', '邀请人的接入权限已关闭')
        if row.executor_id is not None:
            enabled_executor(s, row.executor_id)
        return row

    def enabled_executor(s, executor_id):
        if executor_id is None:
            return None
        row = s.get(ProjectExecutor, executor_id)
        if not hosts.enabled(s, row):
            raise Problem('EXECUTOR_UNAVAILABLE', '该制作电脑已停用，请联系管理员', 409)
        return row

    hosts.install(router, auth, member, admin, note)

    @router.get('/executors')
    def executors(actor=Depends(hosts.host)):
        with db.read() as s:
            query = select(ProjectExecutor).order_by(ProjectExecutor.created_at.desc())
            if actor.role != 'admin':
                query = query.where(ProjectExecutor.owner_id == actor.id)
            items = []
            for r in s.scalars(query):
                counts = dict(s.execute(select(Project.status, func.count()).where(Project.executor_id == r.id).group_by(Project.status)).all())
                items.append({**hosts.summary(s, r), 'queued': counts.get('queued', 0), 'running': counts.get('running', 0),
                              'mine': r.owner_id == actor.id})
            return {'items': items}

    @router.post('/executors', status_code=201)
    def create_executor(data: ExecutorInput, actor=Depends(hosts.host)):
        throttle(('project-executor', actor.id), 20, 3600)
        token = secrets.token_urlsafe(48)
        with db.write() as s:
            if actor.role != 'admin' and s.scalar(select(func.count()).select_from(ProjectExecutor).where(ProjectExecutor.owner_id == actor.id)) >= 5:
                raise Problem('COMPUTER_LIMIT', '每位电脑主人最多接入 5 台电脑')
            row = ProjectExecutor(label=data.label, token_hash=digest(token), owner_id=actor.id)
            s.add(row)
            s.flush()
            return {'id': row.id, 'label': row.label, 'token': token}

    @router.post('/executors/{executor_id}/rotate')
    def rotate_executor(executor_id: str, actor=Depends(hosts.host)):
        with db.write() as s:
            row = hosts.managed(s, executor_id, actor, owner_only=True)
            if s.scalar(select(Project.id).where(Project.executor_id == row.id, Project.claim_active.is_(True))):
                raise Problem('EXECUTOR_BUSY', '先停止并恢复占用的任务，再更换连接凭据', 409)
            token = secrets.token_urlsafe(48)
            row.token_hash, row.active, row.last_seen = digest(token), True, 0
            row.runner_state, row.connected_at = 'never_connected', 0
            for pair in s.scalars(select(ProjectPairing).where(ProjectPairing.executor_id == row.id)):
                pair.revoked = True
            return {'id': row.id, 'label': row.label, 'token': token}

    @router.delete('/executors/{executor_id}')
    def revoke_executor(executor_id: str, actor=Depends(hosts.host)):
        with db.write() as s:
            row = hosts.managed(s, executor_id, actor)
            row.active = False
            # Keep claims fenced until the old process is confirmed stopped.
            for p in s.scalars(select(Project).where(Project.executor_id == row.id, Project.claim_active.is_(True))):
                p.cancel_requested = True
        return {'ok': True}

    @router.post('/members/{user_id}/executor')
    def assign_executor(user_id: str, data: AssignmentInput, actor=Depends(admin)):
        with db.write() as s:
            enabled_executor(s, data.executor_id)
            m = s.get(ProjectMember, user_id)
            if not m:
                raise Problem('NOT_FOUND', '找不到成员', 404)
            m.executor_id = data.executor_id
            hosts.grant(s, data.executor_id, user_id)
        return {'ok': True, 'applies_to': 'new_projects'}

    @router.get('/access')
    def access(actor=Depends(auth)):
        with db.read() as s:
            admitted = bool(allowed(s, actor))
            m = s.get(ProjectMember, actor.id)
            assigned = s.get(ProjectExecutor, m.executor_id) if m and m.executor_id else None
            state = hosts.summary(s, assigned) if assigned else hosts.legacy(s)
            return {'admitted': admitted, 'executor_label': state['label'],
                    'can_host': bool(admitted and hosts.can_host(s, actor)),
                    'paused': setting(s, 'paused') == '1' if admitted else False,
                    'worker_online': state['online'] if admitted else False}

    @router.post('/register', status_code=201)
    async def register(data: RegisterInput, request: Request, actor=Depends(auth)):
        throttle(('project-register', request.client.host), 10, 900)
        if actor.role != 'guest':
            raise Problem('ALREADY_REGISTERED', '已有账户请直接使用邀请码加入', 409)
        username = data.username.lower()
        if username == settings.admin_username.lower():
            raise Problem('USERNAME_UNAVAILABLE', '此用户名不可用', 409)
        with db.read() as s:
            invite_row(s, data.invitation_code)
        hashed = await asyncio.to_thread(PasswordHasher().hash, data.password)
        with db.write() as s:
            row = invite_row(s, data.invitation_code)
            actor = s.get(Actor, actor.id)
            if actor.role != 'guest' or s.scalar(select(Account).where(Account.username == username)):
                raise Problem('USERNAME_UNAVAILABLE', '此用户名不可用或当前账户已注册', 409)
            actor.role, actor.name = 'member', username
            s.add(Account(user_id=actor.id, username=username, password_hash=hashed))
            s.add(ProjectMember(user_id=actor.id, executor_id=row.executor_id, can_host=row.can_host))
            hosts.grant(s, row.executor_id, actor.id, row.daily_limit, approved=not row.require_approval)
            row.used_by = actor.id
            s.execute(update(Job).where(Job.user_id == actor.id, Job.status == 'queued').values(priority=50))
            s.execute(delete(LoginSession).where(LoginSession.user_id == actor.id))
        response = session_response(actor)
        response.status_code = 201
        return response

    @router.post('/join')
    def join(data: JoinInput, request: Request, actor=Depends(auth)):
        throttle(('project-join', request.client.host), 10, 900)
        if actor.role != 'member':
            raise Problem('LOGIN_REQUIRED', '请先注册或登录账户', 403)
        with db.write() as s:
            row = invite_row(s, data.invitation_code)
            row.used_by = actor.id
            membership = s.get(ProjectMember, actor.id)
            if membership:
                membership.active = True
                if membership.executor_id is None:
                    membership.executor_id = row.executor_id
                membership.can_host = membership.can_host or row.can_host
            else:
                s.add(ProjectMember(user_id=actor.id, executor_id=row.executor_id, can_host=row.can_host))
            hosts.grant(s, row.executor_id, actor.id, row.daily_limit, approved=not row.require_approval)
        return {'ok': True}

    @router.get('/invitations')
    def invitations(actor=Depends(hosts.host)):
        with db.read() as s:
            query = select(ProjectInvite).order_by(ProjectInvite.created_at.desc(), ProjectInvite.id)
            if actor.role != 'admin':
                query = query.where(ProjectInvite.created_by == actor.id)
            rows = s.scalars(query.limit(100))
            return {'items': [{'id': r.id, 'label': r.label, 'executor_id': r.executor_id, 'expires_at': r.expires_at,
                    'can_host': r.can_host, 'daily_limit': r.daily_limit, 'require_approval': r.require_approval,
                    'used_by': s.get(Actor, r.used_by).name if r.used_by else None,
                    'state': 'used' if r.used_by else 'revoked' if r.revoked else
                    'expired' if r.expires_at <= now() else 'available'} for r in rows]}

    @router.post('/invitations', status_code=201)
    def create_invite(data: InviteInput, request: Request, actor=Depends(hosts.host)):
        throttle(('project-invite', actor.id), 30, 3600)
        code = secrets.token_urlsafe(24)
        with db.write() as s:
            if actor.role != 'admin':
                hosts.managed(s, data.executor_id, actor)
                if data.can_host:
                    raise Problem('FORBIDDEN', '只有站主可以授予接入电脑权限', 403)
            enabled_executor(s, data.executor_id)
            row = ProjectInvite(code_hash=digest(code), label=data.label, expires_at=now() + 7 * 86400,
                                executor_id=data.executor_id, created_by=actor.id,
                                can_host=data.can_host, daily_limit=data.daily_limit, require_approval=data.require_approval)
            s.add(row)
            s.flush()
            return {'id': row.id, 'code': code, 'expires_at': row.expires_at}

    @router.delete('/invitations/{invite_id}')
    def revoke_invite(invite_id: str, actor=Depends(hosts.host)):
        with db.write() as s:
            row = s.get(ProjectInvite, invite_id)
            if not row or (actor.role != 'admin' and row.created_by != actor.id):
                raise Problem('NOT_FOUND', '找不到邀请码', 404)
            row.revoked = True
        return {'ok': True}

    @router.get('/members')
    def members(actor=Depends(admin)):
        with db.read() as s:
            return {'items': [{'id': a.id, 'name': a.name, 'active': m.active, 'executor_id': m.executor_id, 'can_host': m.can_host} for m, a in s.execute(
                select(ProjectMember, Actor).join(Actor, Actor.id == ProjectMember.user_id)
                .order_by(ProjectMember.created_at.desc()).limit(200))]}

    @router.delete('/members/{user_id}')
    def revoke_member(user_id: str, actor=Depends(admin)):
        with db.write() as s:
            m = s.get(ProjectMember, user_id)
            if not m:
                raise Problem('NOT_FOUND', '找不到成员', 404)
            m.active = False
            for p in s.scalars(select(Project).where(Project.user_id == user_id)):
                if p.claim_active:
                    p.cancel_requested = True
                elif p.status not in {'completed', 'cancelled'}:
                    p.status = 'cancelled'
                note(s, p, '管理员已关闭该成员的项目协作权限。')
        return {'ok': True}

    @router.post('/scheduler')
    def pause(data: PauseInput, background: BackgroundTasks, actor=Depends(admin)):
        with db.write() as s:
            set_setting(s, 'paused', int(data.paused))
        if not data.paused:
            background.add_task(direct.recover)
        return {'paused': data.paused}

    @router.get('')
    def list_projects(status: STATES | None = None, offset: int = Query(default=0, ge=0), actor=Depends(member)):
        with db.read() as s:
            query = select(Project, Actor.name).join(Actor, Actor.id == Project.user_id)
            query = query.where(Project.user_id == actor.id)
            if status:
                query = query.where(Project.status == status)
            rows = s.execute(query.order_by(Project.updated_at.desc(), Project.id).offset(offset).limit(31)).all()
            return {'items': [as_project(p, owner) for p, owner in rows[:30]],
                    'next_offset': offset + 30 if len(rows) > 30 else None}

    @router.post('', status_code=201)
    def create(data: ProjectInput, request: Request, actor=Depends(member)):
        key = idem(request)
        excluded = {'executor_id'} if data.executor_id is None else set()
        if data.execution_mode == 'computer':
            excluded.add('execution_mode')  # Preserve hashes of existing idempotent creates.
        hashed = digest(data.model_dump_json(exclude=excluded))
        with db.write() as s:
            if not allowed(s, actor):
                raise Problem('FORBIDDEN', '访问权限已关闭', 403)
            old = s.scalar(select(Project).where(Project.user_id == actor.id, Project.idem_key == key))
            if old:
                if old.request_hash != hashed:
                    raise Problem('KEY_CONFLICT', '提交内容已变化，请重试', 409)
                return as_project(old, actor.name)
            m = s.get(ProjectMember, actor.id)
            executor_id = data.executor_id if 'executor_id' in data.model_fields_set else (m.executor_id if m else None)
            if data.execution_mode == 'sub2api':
                require_direct(actor)
                if data.executor_id is not None:
                    raise Problem('INVALID_EXECUTOR', '直连项目不使用制作电脑。')
                executor_id = None
            else:
                hosts.choose(s, executor_id, actor)
            p = Project(user_id=actor.id, executor_id=executor_id, execution_mode=data.execution_mode,
                        selected_model=settings.sub2api_model if data.execution_mode == 'sub2api' else None,
                        title=data.title, kind=data.kind, brief=data.brief,
                        idem_key=key, request_hash=hashed)
            s.add(p)
            s.flush()
            if data.brief:
                note(s, p, data.brief, 'request', actor.name)
            return as_project(p, actor.name)

    def displayed_files(files):
        result = []
        for f in files:
            value = as_file(f)
            if f.kind == 'output' and project_files.BUNDLE.fullmatch(f.name):
                try:
                    for name, length in project_files.entries(files_dir / f.id):
                        result.append({**value, 'name': name, 'size': length, 'member': name, 'sha256': None})
                except (OSError, ValueError, project_files.zipfile.BadZipFile):
                    # Keep an unreadable historical bundle in storage, never advertise a broken preview.
                    continue
            else:
                result.append(value)
        return result

    def detail(s, p, administrator=False, expand_bundles=True):
        msgs = s.scalars(select(ProjectMessage).where(ProjectMessage.project_id == p.id)
                         .order_by(ProjectMessage.seq)).all()
        files = s.scalars(select(ProjectFile).where(ProjectFile.project_id == p.id)
                          .order_by(ProjectFile.created_at, ProjectFile.id)).all()
        computer = s.get(ProjectExecutor, p.executor_id) if p.executor_id else None
        visible = [f for f in files if f.kind == 'input' and f.run_hash != 'chat-pending' or f.kind == 'output' and
                   (f.published or administrator and f.run_hash == (p.claim_hash if p.claim_active else None))]
        return {**as_project(p, s.get(Actor, p.user_id).name),
                'executor': None if p.execution_mode == 'sub2api' else hosts.summary(s, computer) if computer else hosts.legacy(s),
                'paused': setting(s, 'paused') == '1',
                'messages': [{**{k: getattr(m, k) for k in ['seq', 'author', 'kind', 'body', 'version', 'created_at', 'model', 'reasoning_effort']},
                              'files': [as_file(f) for f in visible if f.kind == 'input' and m.idem_key and
                                        m.idem_key.startswith('chat:') and f.run_hash == 'chat-' + digest(m.idem_key)]}
                             for m in msgs],
                'files': displayed_files(visible) if expand_bundles else [as_file(f) for f in visible]}

    def remember_closed_claim(s, p):
        # The worker can still be confirming a finish after a delete, reassignment, or new round.
        if p.claim_hash and not p.claim_active:
            key = CLOSED_CLAIM + p.claim_hash
            if s.get(Setting, key) is None:
                s.add(Setting(key=key, value=p.executor_id or ''))

    @router.delete('/{project_id}')
    def delete_project(project_id: str, actor=Depends(member)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            if p.execution_mode == 'computer':
                if p.claim_active or p.status == 'running' or p.cancel_requested:
                    raise Problem('PROJECT_RUNNING', '请先停止制作并等待执行端确认，再删除项目。', 409)
                remember_closed_claim(s, p)
            file_ids = s.scalars(select(ProjectFile.id).where(ProjectFile.project_id == p.id)).all()
            if file_ids:
                s.add(Setting(key=project_files.DELETED_FILES + p.id, value=json.dumps(file_ids)))
            s.execute(delete(ProjectFile).where(ProjectFile.project_id == p.id))
            s.execute(delete(ProjectMessage).where(ProjectMessage.project_id == p.id))
            s.delete(p)
        if file_ids:
            project_files.cleanup_deleted(db, files_dir, project_id)
        return {'ok': True}

    @router.get('/{project_id}')
    def get_project(project_id: str, actor=Depends(member)):
        with db.read() as s:
            p = owned(s, project_id, actor)
            result = detail(s, p, actor.role == 'admin')
            if p.executor_id and not hosts.granted(s, p.executor_id, actor):
                result['executor']['state'] = 'no_access'
            elif p.executor_id and not hosts.may_claim(s, s.get(ProjectExecutor, p.executor_id), actor):
                result['executor']['state'] = 'daily_limit'
            return result

    @router.post('/{project_id}/executor')
    def select_project_executor(project_id: str, data: AssignmentInput, actor=Depends(member)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            computer_project(p)
            if p.claim_active or p.version or p.status not in {'draft', 'queued', 'failed'}:
                raise Problem('STATE_CONFLICT', '只能为尚未制作的项目选择电脑', 409)
            hosts.choose(s, data.executor_id, actor)
            if p.executor_id != data.executor_id:
                remember_closed_claim(s, p)
                p.executor_id = data.executor_id
                p.selected_model = None
                p.reasoning_effort = None
                computer = s.get(ProjectExecutor, p.executor_id) if p.executor_id else None
                note(s, p, '处理电脑已选择：' + (computer.label if computer else '站主制作电脑'))
            return as_project(p)

    @router.post('/{project_id}/model')
    def select_model(project_id: str, data: ModelInput, actor=Depends(member)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            computer_project(p)
            if p.claim_active:
                raise Problem('MODEL_BUSY', '等待本轮回复结束后再切换模型', 409)
            computer = hosts.choose(s, p.executor_id, actor)
            choices = json.loads(computer.models_json) if computer else []
            if data.model and data.model not in {m['id'] for m in choices}:
                raise Problem('MODEL_UNAVAILABLE', '这台电脑尚未提供该模型，请刷新或运行连接检查', 409)
            p.selected_model = data.model
            p.reasoning_effort = None
            return as_project(p)

    @router.post('/{project_id}/reasoning')
    def select_reasoning(project_id: str, data: ReasoningInput, actor=Depends(member)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            computer_project(p)
            if p.claim_active:
                raise Problem('MODEL_BUSY', '等待本轮回复结束后再调整推理强度', 409)
            computer = hosts.choose(s, p.executor_id, actor)
            choices = json.loads(computer.models_json) if computer else []
            selected = next((m for m in choices if m['id'] == p.selected_model), None) if p.selected_model else next((m for m in choices if m.get('default')), None)
            if data.reasoning_effort and (not selected or data.reasoning_effort not in selected.get('reasoning_efforts', [])):
                raise Problem('REASONING_UNAVAILABLE', '该模型尚未提供此强度，请更新连接助手并检查连接', 409)
            p.reasoning_effort = data.reasoning_effort
            return as_project(p)

    @router.post('/{project_id}/chat')
    def chat(project_id: str, data: ChatInput, background: BackgroundTasks, request: Request, actor=Depends(member)):
        # Attachments stay invisible to the worker until the message and queue update commit together.
        key = 'chat:' + idem(request)
        batch = 'chat-' + digest(key)
        body = data.body or '请查看本次附件，并根据项目需求处理。'
        with db.write() as s:
            p = owned(s, project_id, actor)
            if p.execution_mode == 'sub2api':
                require_direct(actor)
                background.add_task(direct.respond, p.id)
            if p.executor_id and not hosts.granted(s, p.executor_id, actor):
                raise Problem('COMPUTER_ACCESS_REVOKED', '这台电脑的使用授权已停止，请联系电脑主人或新建项目选择其他电脑', 403)
            if len(set(data.file_ids)) != len(data.file_ids) or not (data.body or data.file_ids):
                raise Problem('EMPTY_MESSAGE', '请填写需求或添加文件')
            old = s.scalar(select(ProjectMessage).where(ProjectMessage.project_id == p.id, ProjectMessage.idem_key == key))
            if old:
                committed = set(s.scalars(select(ProjectFile.id).where(ProjectFile.project_id == p.id,
                                     ProjectFile.kind == 'input', ProjectFile.run_hash == batch)))
                if old.body != body or old.version != data.version or committed != set(data.file_ids):
                    raise Problem('KEY_CONFLICT', '本次消息内容已变化，请重新发送', 409)
                return {'ok': True}
            if p.status == 'cancelled' or p.cancel_requested:
                raise Problem('PROJECT_CLOSED', '项目已取消或正在取消', 409)
            if p.version != data.version:
                raise Problem('VERSION_CHANGED', '已有新回复，请查看后再发送', 409)
            if s.scalar(select(func.count()).select_from(ProjectMessage).where(ProjectMessage.project_id == p.id)) >= 250:
                raise Problem('HISTORY_LIMIT', '本项目记录已达上限，请另建项目继续', 409)
            files = list(s.scalars(select(ProjectFile).where(ProjectFile.id.in_(data.file_ids))))
            if len(files) != len(data.file_ids) or any(f.project_id != p.id or f.kind != 'input' or
                                                    f.run_hash != 'chat-pending' for f in files):
                raise Problem('ATTACHMENT_INVALID', '附件不可用，请重新添加', 409)
            for f in files:
                f.run_hash, f.version = batch, p.version
            first = not p.brief
            if first:
                p.brief = body
            note(s, p, body, 'feedback', actor.name, key)
            if p.status in {'draft', 'review', 'waiting_input', 'failed', 'completed'}:
                p.status = 'queued'
            return {'ok': True}

    @router.post('/{project_id}/messages')
    def message(project_id: str, data: MessageInput, background: BackgroundTasks, request: Request, actor=Depends(member)):
        key = idem(request)
        with db.write() as s:
            p = owned(s, project_id, actor)
            if p.execution_mode == 'sub2api':
                key = 'direct-user:' + digest(key)
                require_direct(actor)
                background.add_task(direct.respond, p.id)
            old = s.scalar(select(ProjectMessage).where(ProjectMessage.project_id == p.id, ProjectMessage.idem_key == key))
            if old:
                if old.body != data.body or old.version != data.version:
                    raise Problem('KEY_CONFLICT', '这条反馈的内容已变化', 409)
                return {'ok': True}
            if p.status in {'completed', 'cancelled'} or p.cancel_requested:
                raise Problem('PROJECT_CLOSED', '项目已结束或正在取消', 409)
            if p.version != data.version:
                raise Problem('VERSION_CHANGED', '已有新版本，请刷新查看后再提交意见', 409)
            if s.scalar(select(func.count()).select_from(ProjectMessage).where(ProjectMessage.project_id == p.id)) >= 250:
                raise Problem('HISTORY_LIMIT', '本项目记录已达上限，请另建项目继续', 409)
            note(s, p, data.body, 'feedback', actor.name, key)
            if p.status in {'review', 'waiting_input', 'failed'}:
                p.status = 'queued'
        return {'ok': True}

    @router.post('/{project_id}/actions')
    def action(project_id: str, data: ActionInput, background: BackgroundTasks, actor=Depends(member)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            if p.execution_mode == 'sub2api' and data.action in {'submit', 'retry'}:
                require_direct(actor)
                background.add_task(direct.respond, p.id)
            if p.version != data.version:
                raise Problem('VERSION_CHANGED', '项目版本已变化，请刷新后操作', 409)
            if data.action == 'accept' and p.status == 'completed':
                return as_project(p)
            if data.action == 'cancel' and p.status == 'cancelled':
                return as_project(p)
            if data.action == 'submit' and p.status == 'draft':
                if not p.brief and not s.scalar(select(ProjectMessage.seq).where(ProjectMessage.project_id == p.id,
                                                                                ProjectMessage.kind.in_(['request', 'feedback']))):
                    raise Problem('EMPTY_MESSAGE', '请先填写需求或在对话框添加文件')
                p.status = 'queued'
                note(s, p, '需求已提交，等待制作。')
            elif data.action == 'accept' and p.status == 'review':
                p.status = 'completed'
                note(s, p, f'已验收 V{p.version}，项目完成。', author=actor.name)
            elif data.action == 'cancel' and p.status not in {'completed', 'cancelled'}:
                if p.claim_active:
                    if not p.cancel_requested:
                        note(s, p, '已请求停止，等待执行端确认。')
                    p.cancel_requested = True
                else:
                    p.status = 'cancelled'
                    note(s, p, '项目已取消。', author=actor.name)
            elif data.action == 'retry' and p.status == 'failed' and not p.claim_active:
                p.status = 'queued'
                note(s, p, '已重新排队。', author=actor.name)
            elif data.action == 'recover' and actor.role == 'admin' and p.claim_active and p.lease_until < now():
                if not data.stopped_confirmed:
                    raise Problem('CONFIRM_REQUIRED', '请先确认旧执行进程已停止', 409)
                p.claim_active, p.cancel_requested, p.status = False, False, 'failed'
                note(s, p, '管理员已确认旧进程停止，可重新排队。')
            else:
                raise Problem('STATE_CONFLICT', '当前状态不支持此操作，请刷新', 409)
            return as_project(p)

    def worker_auth(request: Request):
        header = request.headers.get('authorization', '')
        token = header[7:] if header.startswith('Bearer ') else ''
        if token and settings.project_worker_token and secrets.compare_digest(token, settings.project_worker_token):
            with db.read() as s:
                if setting(s, 'legacy_disabled') != '1':
                    request.state.executor_id = None
                    return
        with db.read() as s:
            row = s.scalar(select(ProjectExecutor).where(ProjectExecutor.token_hash == digest(token))) if token else None
            if row and row.active:
                request.state.executor_id = row.id
                return
        raise Problem('WORKER_AUTH', '项目执行端身份验证失败', 401)

    def check_executor(s, request):
        executor_id = request.state.executor_id
        if executor_id is not None:
            row = s.get(ProjectExecutor, executor_id)
            token = request.headers.get('authorization', '')[7:]
            if not hosts.enabled(s, row) or not secrets.compare_digest(row.token_hash, digest(token)):
                raise Problem('WORKER_AUTH', '项目执行端凭据已撤销', 401)
        return executor_id

    def seen(s, executor_id):
        if executor_id is None:
            set_setting(s, 'last_seen', now())
        else:
            row = s.get(ProjectExecutor, executor_id)
            row.last_seen, row.reported_at, row.runner_state = now(), now(), 'ready'
            row.connected_at = row.connected_at or now()

    def claimed(s, project_id, request, active=True):
        executor_id = check_executor(s, request)
        p = s.get(Project, project_id)
        key = request.headers.get('x-project-claim', '')
        if not p or p.execution_mode != 'computer' or p.executor_id != executor_id or not p.claim_hash or not secrets.compare_digest(p.claim_hash, digest(key)):
            raise Problem('CLAIM_INVALID', '任务领取凭据无效', 409)
        if active and not p.claim_active:
            raise Problem('CLAIM_CLOSED', '本次执行已结束', 409)
        return p

    @worker.get('/identity', dependencies=[Depends(worker_auth)])
    def worker_identity(request: Request):
        with db.read() as s:
            executor_id = check_executor(s, request)
            row = s.get(ProjectExecutor, executor_id) if executor_id else None
            return {'protocol': 2, 'executor_id': executor_id,
                    'label': row.label if row else '站主制作电脑', 'auth_mode': 'chatgpt',
                    'features': ['presence', 'pairing', 'scoped-sharing', 'model-selection', 'reasoning-effort']}

    hosts.install_worker(worker, worker_auth, check_executor)

    @worker.post('/claim', dependencies=[Depends(worker_auth)])
    def claim(data: ClaimInput, request: Request):
        hashed = digest(data.claim_key)
        def snapshot(s, p):
            return {**detail(s, p, True, expand_bundles=False), 'owner_id': p.user_id, 'input_seq': p.input_seq}
        with db.write() as s:
            executor_id = check_executor(s, request)
            seen(s, executor_id)
            closed = s.get(Setting, CLOSED_CLAIM + hashed)
            if closed is not None:
                if closed.value != (executor_id or ''):
                    raise Problem('CLAIM_INVALID', '任务领取凭据无效', 409)
                return {'project': None, 'already_finished': True}
            previous = s.scalar(select(Project).where(Project.claim_hash == hashed))
            if previous:
                if previous.execution_mode != 'computer' or previous.executor_id != executor_id:
                    raise Problem('CLAIM_INVALID', '任务领取凭据无效', 409)
                return {'project': snapshot(s, previous) if previous.claim_active else None,
                        'already_finished': not previous.claim_active}
            computer = s.get(ProjectExecutor, executor_id) if executor_id else None
            if (computer and not computer.accepting) or setting(s, 'paused') == '1' or s.scalar(select(Project.id).where(
                    Project.execution_mode == 'computer', Project.executor_id == executor_id, Project.claim_active.is_(True))):
                return {'project': None}
            query = (select(Project).join(Actor, Actor.id == Project.user_id)
                     .outerjoin(ProjectMember, ProjectMember.user_id == Project.user_id)
                     .where(Project.execution_mode == 'computer', Project.executor_id == executor_id, Project.status == 'queued',
                            (Actor.role == 'admin') | ProjectMember.active.is_(True))
                     .order_by(Project.updated_at, Project.id))
            if data.project_ids is not None:
                query = query.where(Project.id.in_(data.project_ids))
            p = next((candidate for candidate in s.scalars(query)
                      if (not computer or hosts.may_claim(s, computer, s.get(Actor, candidate.user_id)))
                      and (not candidate.selected_model or 'model-selection' in data.features)
                      and (not candidate.reasoning_effort or 'reasoning-effort' in data.features)), None)
            if not p:
                return {'project': None}
            hosts.count_claim(s, executor_id, p.user_id)
            remember_closed_claim(s, p)
            p.claim_hash, p.claim_active, p.status = hashed, True, 'running'
            p.lease_until, p.finish_hash, p.cancel_requested = now() + 180, None, False
            p.input_seq = s.scalar(select(func.max(ProjectMessage.seq)).where(ProjectMessage.project_id == p.id)) or 0
            note(s, p, '执行端已开始处理本轮需求。')
            s.flush()
            return {'project': snapshot(s, p)}

    @worker.post('/{project_id}/heartbeat', dependencies=[Depends(worker_auth)])
    def heartbeat(project_id: str, request: Request):
        with db.write() as s:
            p = claimed(s, project_id, request)
            p.lease_until = now() + 180
            seen(s, p.executor_id)
            return {'cancel_requested': p.cancel_requested}

    def deliver(s, p, data, author):
        if p.version != data.version:
            raise Problem('VERSION_CHANGED', '交付对应的版本已变化', 409)
        if p.cancel_requested and data.outcome != 'cancelled':
            raise Problem('CANCEL_REQUESTED', '请先停止执行并确认取消', 409)
        if data.outcome == 'review':
            outputs = s.scalars(select(ProjectFile).where(ProjectFile.project_id == p.id,
                                ProjectFile.kind == 'output', ProjectFile.version == p.version + 1,
                                ProjectFile.run_hash == (p.claim_hash if p.claim_active else None),
                                ProjectFile.published.is_(False))).all()
            if not outputs:
                raise Problem('OUTPUT_REQUIRED', '请先上传本轮交付文件', 409)
            for f in outputs:
                f.published = True
            p.version += 1
        next_round = p.claim_active and s.scalar(select(ProjectMessage.seq).where(
            ProjectMessage.project_id == p.id, ProjectMessage.seq > p.input_seq,
            ProjectMessage.kind.in_(['feedback', 'attachment']))) is not None
        p.status = 'queued' if next_round and data.outcome in {'review', 'waiting_input'} else data.outcome
        message = note(s, p, data.body, 'delivery' if data.outcome == 'review' else 'question' if data.outcome == 'waiting_input'
                       else 'system', author)
        message.model = data.model
        message.reasoning_effort = data.reasoning_effort
        if next_round and p.status == 'queued':
            note(s, p, '已收到制作期间的补充内容，下一轮已排队。')
        p.claim_active, p.cancel_requested = False, False

    @worker.post('/{project_id}/finish', dependencies=[Depends(worker_auth)])
    def finish(project_id: str, data: DeliveryInput, request: Request):
        hashed = digest(data.model_dump_json(exclude={'reasoning_effort'} if data.reasoning_effort is None else set()))
        with db.write() as s:
            p = claimed(s, project_id, request, active=False)
            if p.finish_hash:
                if p.finish_hash != hashed:
                    raise Problem('RESULT_CONFLICT', '本轮结果已经提交', 409)
                return as_project(p)
            if not p.claim_active:
                raise Problem('CLAIM_CLOSED', '本轮已关闭', 409)
            deliver(s, p, data, '制作助手')
            p.finish_hash = hashed
            return as_project(p)

    @router.post('/{project_id}/delivery')
    def manual_delivery(project_id: str, data: DeliveryInput, actor=Depends(admin)):
        with db.write() as s:
            p = owned(s, project_id, actor)
            computer_project(p)
            if p.claim_active or p.status not in {'queued', 'waiting_input', 'failed'}:
                raise Problem('STATE_CONFLICT', '请等待当前执行结束，或先提交项目', 409)
            deliver(s, p, data, '管理员')
            return as_project(p)

    async def upload(project_id, request, kind, actor=None, staged=False):
        key = idem(request)
        name = unquote(request.headers.get('x-filename', '')).strip()
        if not name or len(name) > 180 or any(ord(c) < 32 for c in name) or '/' in name or '\\' in name:
            raise Problem('FILENAME_INVALID', '文件名无效')

        def check(s):
            p = owned(s, project_id, actor) if actor else claimed(s, project_id, request)
            if p.execution_mode == 'sub2api':
                require_direct(actor)
                if kind != 'input' or not any(name.lower().endswith(ext) for ext in TEXT_EXTENSIONS):
                    raise Problem('DIRECT_TEXT_ONLY', 'Sub2API 直连支持 UTF-8 文本附件。', 400)
            if kind == 'output' and actor and actor.role != 'admin':
                raise Problem('FORBIDDEN', '只有制作端可以上传交付文件', 403)
            if p.status == 'cancelled' or p.status == 'completed' and not staged or p.cancel_requested:
                raise Problem('PROJECT_CLOSED', '项目已结束或正在取消', 409)
            if kind == 'output' and actor and p.claim_active:
                raise Problem('STATE_CONFLICT', '执行端正在制作，请等待本轮完成', 409)
            return p

        async with upload_slot:
            with db.read() as s:
                direct_input = check(s).execution_mode == 'sub2api'
            file_id, length, hasher = uid(), 0, hashlib.sha256()
            path = files_dir / file_id
            try:
                with path.open('xb') as out:
                    async for chunk in request.stream():
                        length += len(chunk)
                        if direct_input and length > FILE_BYTES:
                            raise Problem('FILE_TOO_LARGE', '直连文本附件最大 64 KiB。', 413)
                        if length > FILE_LIMIT:
                            raise Problem('FILE_TOO_LARGE', '单个文件不能超过 10 MB', 413)
                        if shutil.disk_usage(files_dir).free < settings.upload_min_free + len(chunk):
                            raise Problem('DISK_FULL', '存储空间不足，请联系管理员', 507)
                        hasher.update(chunk)
                        out.write(chunk)
                if not length:
                    raise Problem('EMPTY_FILE', '不能上传空文件')
                if direct_input:
                    try:
                        decode_attachment(path.read_bytes())
                    except Sub2APIError as exc:
                        raise Problem('DIRECT_TEXT_ONLY', str(exc)) from None
                with db.write() as s:
                    p = check(s)
                    old = s.scalar(select(ProjectFile).where(ProjectFile.project_id == p.id, ProjectFile.idem_key == key))
                    if old:
                        if old.sha256 != hasher.hexdigest() or old.name != name or old.kind != kind:
                            raise Problem('KEY_CONFLICT', '文件提交内容已变化', 409)
                        path.unlink()
                        return as_file(old)
                    total = s.scalar(select(func.coalesce(func.sum(ProjectFile.size), 0)))
                    used = s.scalar(select(func.coalesce(func.sum(ProjectFile.size), 0)).where(ProjectFile.project_id == p.id))
                    count = s.scalar(select(func.count()).select_from(ProjectFile).where(ProjectFile.project_id == p.id))
                    if used + length > PROJECT_BUDGET or total + length > GLOBAL_BUDGET or count >= 100:
                        raise Problem('STORAGE_LIMIT', '项目或网站的文件容量已达上限，请联系管理员', 413)
                    f = ProjectFile(id=file_id, project_id=p.id, name=name, kind=kind, size=length,
                                    run_hash='chat-pending' if staged else p.claim_hash if not actor else None,
                                    version=p.version + 1 if kind == 'output' else p.version,
                                    sha256=hasher.hexdigest(), idem_key=key)
                    s.add(f)
                    if kind == 'input' and not staged:
                        if direct_input:
                            f.run_hash = 'direct-file:' + f.id
                        note(s, p, f'添加附件：{name}', 'attachment', actor.name, f.run_hash if direct_input else None)
                    s.flush()
                    result = as_file(f)
                return result
            except BaseException:
                path.unlink(missing_ok=True)
                raise

    @router.post('/{project_id}/files', status_code=201)
    async def upload_input(project_id: str, request: Request, kind: Literal['input', 'output'] = 'input',
                           staged: bool = False,
                           actor=Depends(member)):
        if staged and kind != 'input':
            raise Problem('INVALID_UPLOAD', '只能暂存需求附件')
        return await upload(project_id, request, kind, actor, staged)

    @worker.post('/{project_id}/files', dependencies=[Depends(worker_auth)], status_code=201)
    async def upload_output(project_id: str, request: Request):
        return await upload(project_id, request, 'output')

    def download(s, p, file_id, show_staged=False, member=None, preview=False):
        f = s.get(ProjectFile, file_id)
        if not f or f.project_id != p.id or f.run_hash == 'chat-pending' or (f.kind == 'output' and not f.published and not show_staged):
            raise Problem('NOT_FOUND', '找不到文件', 404)
        path = files_dir / f.id
        if not path.is_file():
            raise Problem('FILE_MISSING', '文件暂不可用，请联系管理员', 404)
        if member is not None or preview:
            try:
                if member is not None:
                    if f.kind != 'output' or not project_files.BUNDLE.fullmatch(f.name):
                        raise ValueError('Not a delivery bundle')
                    data = project_files.member_bytes(path, member)
                    name = member.rsplit('/', 1)[-1]
                else:
                    if f.size > FILE_LIMIT:
                        raise ValueError('File too large')
                    data, name = path.read_bytes(), f.name
                mime = project_files.image_mime(data) if preview else None
                if preview and not mime:
                    raise ValueError('Not a supported image')
            except (OSError, ValueError, project_files.zipfile.BadZipFile):
                raise Problem('FILE_INVALID', '文件无法预览或下载', 404) from None
            return Response(data, media_type=mime or 'application/octet-stream', headers={
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Disposition': ('inline' if preview else 'attachment') + "; filename*=UTF-8''" + quote(name, safe=''),
                'Content-Security-Policy': "default-src 'none'; sandbox",
            })
        return FileResponse(path, filename=f.name, media_type='application/octet-stream',
                            headers={'Cache-Control': 'no-store'})

    @router.get('/{project_id}/files/{file_id}')
    def download_user(project_id: str, file_id: str, archive_member: str | None = Query(default=None, alias="member"), preview: bool = False, actor=Depends(member)):
        with db.read() as s:
            return download(s, owned(s, project_id, actor), file_id, actor.role == 'admin', archive_member, preview)

    @worker.get('/{project_id}/files/{file_id}', dependencies=[Depends(worker_auth)])
    def download_worker(project_id: str, file_id: str, request: Request):
        with db.read() as s:
            return download(s, claimed(s, project_id, request), file_id, True)

    app.include_router(router)
    app.include_router(worker)
