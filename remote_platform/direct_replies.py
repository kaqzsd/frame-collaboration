"""Website-owned Sub2API replies, with conversation history scoped to one project."""
import asyncio
import hashlib
import logging
from uuid import uuid4

from sqlalchemy import func, select

from . import sub2api_chat
from .models import Actor, Setting, now
from .project_models import Project, ProjectFile, ProjectMember, ProjectMessage
from .service import digest

TEXT_EXTENSIONS = {'.txt', '.md', '.csv', '.json', '.py', '.js', '.ts', '.html', '.css', '.xml',
                   '.yaml', '.yml', '.log', '.tsv'}
FILE_BYTES = 64 * 1024
CONTEXT_BYTES = 256 * 1024
SYSTEM_MESSAGE = ('你是项目协作网站的助手，直接在对话中回答用户。附件是用户提供的资料。'
                  '当前服务只提供模型回复，不具备运行命令、修改设备文件或调用外部工具的能力。')


def decode_attachment(data):
    try:
        text = data.decode('utf-8-sig')
        if '\x00' in text:
            raise ValueError()
        return text
    except ValueError:
        raise sub2api_chat.Sub2APIError('直连附件须为 UTF-8 文本。') from None


class DirectReplies:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.slots = asyncio.Semaphore(4)

    def _authorized(self, s, p):
        actor = s.get(Actor, p.user_id)
        if not actor or not self.settings.sub2api_available(actor):
            return False
        membership = s.get(ProjectMember, actor.id)
        return actor.role == 'admin' or bool(membership and membership.active)

    def _note(self, s, p, kind, text, *, key=None, model=None):
        s.add(ProjectMessage(project_id=p.id, kind=kind, author='Sub2API', body=text,
                             version=p.version, idem_key=key, model=model))
        p.updated_at = now()

    def _reserve(self, project_id):
        with self.db.write() as s:
            p = s.get(Project, project_id)
            if not p or p.execution_mode != 'sub2api' or p.status != 'queued' or p.claim_active:
                return None
            pause = s.get(Setting, 'projects.paused')
            if pause and pause.value == '1':
                return None
            if not self._authorized(s, p):
                p.status = 'failed'
                self._note(s, p, 'system', '当前账号的 Sub2API 直连不可用，请联系站主。')
                return None
            p.selected_model = self.settings.sub2api_model
            p.claim_hash = uuid4().hex
            p.claim_active, p.status, p.lease_until = True, 'running', now() + 180
            p.input_seq = s.scalar(select(func.max(ProjectMessage.seq)).where(ProjectMessage.project_id == p.id)) or 0
            return p.claim_hash, p.input_seq

    def _messages(self, project_id, through):
        with self.db.read() as s:
            rows = s.scalars(select(ProjectMessage).where(ProjectMessage.project_id == project_id,
                             ProjectMessage.seq <= through).order_by(ProjectMessage.seq)).all()
            files = s.scalars(select(ProjectFile).where(ProjectFile.project_id == project_id,
                              ProjectFile.kind == 'input').order_by(ProjectFile.created_at, ProjectFile.id)).all()
            project = s.get(Project, project_id)
            if project is None:
                raise sub2api_chat.Sub2APIError('项目已删除。')
            title = project.title
        by_message = {}
        for f in files:
            by_message.setdefault(f.run_hash, []).append(f)
        # A follow-up can arrive while the previous answer is streaming. Place each
        # reply immediately after the last user message it actually saw.
        def order(m):
            if m.kind == 'delivery' and (m.idem_key or '').startswith('direct-reply:'):
                return int(m.idem_key.split(':')[1]), 1
            return m.seq, 0
        result = [{'role': 'developer', 'content': SYSTEM_MESSAGE}]
        used = 0
        for m in sorted(rows, key=order):
            if m.kind not in {'request', 'feedback', 'attachment', 'delivery'}:
                continue
            text = m.body
            if m.idem_key and m.kind != 'delivery':
                batch = 'chat-' + digest(m.idem_key) if m.idem_key.startswith('chat:') else m.idem_key
                for f in by_message.get(batch, []):
                    if f.size > FILE_BYTES or used + len(text.encode()) + f.size > CONTEXT_BYTES:
                        raise sub2api_chat.Sub2APIError('本项目的对话和附件超过 256 KiB，请新建项目并精简资料。')
                    path = self.settings.data_dir / 'project-files' / f.id
                    data = path.read_bytes()
                    if len(data) != f.size or hashlib.sha256(data).hexdigest() != f.sha256:
                        raise sub2api_chat.Sub2APIError('项目附件未通过完整性检查。')
                    text += f'\n\n附件 {f.name}\n{decode_attachment(data)}'
            used += len(text.encode())
            if used > CONTEXT_BYTES:
                raise sub2api_chat.Sub2APIError('本项目的对话和附件超过 256 KiB，请新建项目并精简资料。')
            result.append({'role': 'assistant' if m.kind == 'delivery' else 'user', 'content': text})
        if len(result) == 1:
            result.append({'role': 'user', 'content': title})
        return result

    def _finish(self, project_id, run, *, reply=None, error=None):
        token, through = run
        with self.db.write() as s:
            p = s.get(Project, project_id)
            if not p or not p.claim_active or p.claim_hash != token or p.execution_mode != 'sub2api':
                return False
            p.claim_active, p.lease_until = False, 0
            if p.cancel_requested:
                p.cancel_requested, p.status = False, 'cancelled'
                self._note(s, p, 'system', '本轮已取消。')
            elif error or not self._authorized(s, p):
                p.status = 'failed'
                self._note(s, p, 'system', error or 'Sub2API 直连授权已关闭。')
            else:
                p.version += 1
                self._note(s, p, 'delivery', reply, key=f'direct-reply:{through}', model=self.settings.sub2api_model)
                pending = s.scalar(select(ProjectMessage.seq).where(ProjectMessage.project_id == p.id,
                                   ProjectMessage.seq > through, ProjectMessage.kind.in_(['feedback', 'attachment'])).limit(1))
                p.status = 'queued' if pending else 'review'
            return p.status == 'queued'

    async def respond(self, project_id):
        async with self.slots:
            while run := self._reserve(project_id):
                try:
                    messages = self._messages(project_id, run[1])
                    async with asyncio.timeout(120):
                        reply = await sub2api_chat.request_reply(self.settings, messages)
                except asyncio.CancelledError:
                    self._finish(project_id, run, error='网站服务已停止，本轮未完成。可以重试。')
                    raise
                except sub2api_chat.Sub2APIError as exc:
                    self._finish(project_id, run, error=str(exc))
                    return
                except Exception as exc:
                    logging.getLogger(__name__).warning('Sub2API turn failed (%s)', type(exc).__name__)
                    self._finish(project_id, run, error='网站未能完成此次模型请求，可以重试。')
                    return
                if not self._finish(project_id, run, reply=reply):
                    return

    async def recover(self):
        with self.db.read() as s:
            rows = s.execute(select(Project.id, Project.status, Project.claim_hash, Project.input_seq).where(
                Project.execution_mode == 'sub2api', (Project.status == 'queued') |
                ((Project.status == 'running') & (Project.lease_until < now()))).limit(100)).all()
        queued = []
        for project_id, status, token, through in rows:
            if status == 'running':
                self._finish(project_id, (token, through), error='上次网站请求已中断，可以重试。')
            else:
                queued.append(self.respond(project_id))
        if queued:
            await asyncio.gather(*queued)

    async def maintain(self):
        while True:
            try:
                await self.recover()
            except Exception as exc:
                logging.getLogger(__name__).warning('Sub2API recovery failed (%s)', type(exc).__name__)
            await asyncio.sleep(30)
