"""Durable single-slot claim -> execute -> validate -> upload -> finish loop."""
import asyncio
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import stat
from urllib.parse import quote, urlparse
from uuid import uuid4
import zipfile

import httpx

from .executor import Cancelled, CodexExecutor
from .failures import describe_failure
from .isolation import ID, IsolationError, Workspace, atomic_json, open_directory, read_regular, safe_directory

FILE_LIMIT = 10 * 1024 * 1024
BASE = '/api/v1/project-worker'


class WorkerBusyError(BlockingIOError):
    """A held controller lock, distinct from inability to open its directory."""


class API:
    def __init__(self, site, token, *, transport=None):
        url = urlparse(site)
        if (url.scheme != 'https' and not (url.scheme == 'http' and url.hostname in {'127.0.0.1', 'localhost', 'testserver'})):
            raise ValueError('执行端仅连接 HTTPS 网站或本机测试服务')
        if url.username or url.password or url.query or url.fragment or url.path not in {'', '/'}:
            raise ValueError('网站地址必须是不含凭据的站点根地址')
        # First-time pairing has no bearer credential yet. An empty Bearer value
        # is rejected by the real HTTP transport before the request can be sent.
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        self.client = httpx.AsyncClient(base_url=site.rstrip('/'), headers=headers,
                                       follow_redirects=False, timeout=30, transport=transport, trust_env=False)
        self.claim_key = ''

    async def call(self, method, path, **kwargs):
        headers = {**kwargs.pop('headers', {}), 'X-Project-Claim': self.claim_key}
        response = await self.client.request(method, BASE + path, headers=headers, **kwargs)
        response.raise_for_status()
        return response

    async def close(self):
        await self.client.aclose()


@contextmanager
def worker_lock(root):
    root = safe_directory(root)
    with (root / 'controller.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0, 2)
            if not lock.tell():
                lock.write(b'0')
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                import errno
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise WorkerBusyError('已有接单或检查进程占用此电脑。') from None
                raise
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == 'nt':
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def archive_outputs(directory):
    """Walk by directory FDs; refuse traversal, links, sockets, device files, oversized trees."""
    archive = io.BytesIO()
    count = total = 0
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    root_fd = open_directory(directory)
    try:
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
            def walk(fd, prefix='', depth=0):
                nonlocal count, total
                if depth > 12:
                    raise IsolationError('交付目录层级过深')
                for name in sorted(os.listdir(fd)):
                    if name in {'.', '..'} or '\\' in name or any(ord(c) < 32 for c in name):
                        raise IsolationError('交付文件名无效')
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    arcname = prefix + name
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(name, flags, dir_fd=fd)
                        try:
                            walk(child, arcname + '/', depth + 1)
                        finally:
                            os.close(child)
                    elif stat.S_ISREG(info.st_mode):
                        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                        with os.fdopen(handle, 'rb') as f:
                            live = os.fstat(f.fileno())
                            if live.st_nlink != 1 or not stat.S_ISREG(live.st_mode) or live.st_size > FILE_LIMIT:
                                raise IsolationError('交付包含链接或超大文件')
                            content = f.read(FILE_LIMIT + 1)
                        count += 1
                        total += len(content)
                        if len(content) > FILE_LIMIT or total > 30 * 1024 * 1024 or count > 500:
                            raise IsolationError('交付文件容量超出限制')
                        z.writestr(arcname, content)
                    else:
                        raise IsolationError('交付不允许包含链接或特殊文件')
            walk(root_fd)
    finally:
        os.close(root_fd)
    payload = archive.getvalue()
    if not count or len(payload) > FILE_LIMIT:
        raise IsolationError('没有可交付文件，或压缩包超过 10 MB')
    return payload


class Worker:
    def __init__(self, root, api, executor, project_ids, *, workspace_factory=Workspace):
        self.root = safe_directory(root)
        self.api = api
        self.executor = executor
        self.workspace_factory = workspace_factory
        self.project_ids = project_ids
        identity = self.root / 'site.json'
        binding = {'site': str(api.client.base_url).rstrip('/')}
        if identity.exists():
            if json.loads(read_regular(identity, 4096)) != binding:
                raise IsolationError('此执行目录已属于另一网站，不能复用项目记忆')
        else:
            atomic_json(identity, binding)
        self.journal_path = self.root / 'current.json'
        self.journal = None

    def save(self, **changes):
        self.journal.update(changes)
        atomic_json(self.journal_path, self.journal)

    def clear(self, *, record=True):
        if record:
            history = safe_directory(self.root / 'receipts')
            atomic_json(history / (self.journal['run_id'] + '.json'),
                        {k: v for k, v in self.journal.items() if k not in {'claim_key', 'snapshot'}})
        self.journal_path.unlink()
        self.journal = None

    async def heartbeat(self):
        p = self.journal['snapshot']
        response = await self.api.call('POST', '/' + p['id'] + '/heartbeat')
        if response.json()['cancel_requested']:
            raise Cancelled('用户已请求停止')

    async def inputs(self, workspace, snapshot):
        manifest = []
        for item in snapshot['files']:
            if item['kind'] != 'input':
                continue
            if not ID.fullmatch(item['id']) or item['size'] > FILE_LIMIT:
                raise IsolationError('附件身份或大小无效')
            name = item['name']
            if not name or '/' in name or '\\' in name or any(ord(c) < 32 for c in name):
                raise IsolationError('附件文件名无效')
            response = await self.api.call('GET', f"/{snapshot['id']}/files/{item['id']}")
            data = response.content
            if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != item['sha256']:
                raise IsolationError('附件校验失败')
            # User names never select controller paths. Verify each parent after a prior project round.
            safe_directory(workspace.inputs)
            path = workspace.inputs / (item['id'] + '-' + name.encode()[:160].decode('utf-8', errors='ignore'))
            if workspace.native:
                from . import native_files
                native_files.check_name(path.name)
                if path.exists() or path.is_symlink():
                    if native_files.read(path, FILE_LIMIT) == data:
                        continue
                    path.unlink()
                native_files.write_new(path, data)
                manifest.append({'name': name, 'local': path.name})
                continue
            parent = open_directory(workspace.inputs)
            try:
                try:
                    existing = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                except FileNotFoundError:
                    existing = None
                if existing is not None:
                    with os.fdopen(existing, 'rb') as f:
                        info = os.fstat(f.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > FILE_LIMIT:
                            raise IsolationError('原附件路径异常')
                        same = f.read(FILE_LIMIT + 1) == data
                    if same:
                        continue
                    os.unlink(path.name, dir_fd=parent)
                fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
                with os.fdopen(fd, 'wb') as f:
                    f.write(data)
            finally:
                os.close(parent)
            manifest.append({'name': name, 'local': path.name})
        return manifest

    @staticmethod
    def write_artifact(path, payload):
        parent = open_directory(path.parent)
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(fd, 'wb') as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
        finally:
            os.close(parent)

    async def once(self):
        if self.journal_path.exists():
            self.journal = json.loads(read_regular(self.journal_path, 5 * 1024 * 1024))
            if self.journal.get('project_ids') != self.project_ids:
                raise IsolationError('存在未结束的领取记录，不能变更领取范围')
            if self.journal['phase'] == 'running':
                raise IsolationError('发现未确认结束的旧进程；先确认旧进程停止并恢复任务，禁止重复启动')
            if self.journal['phase'] == 'done':
                self.clear()
                return True
        else:
            self.journal = {'run_id': uuid4().hex, 'claim_key': secrets.token_hex(32),
                            'phase': 'claiming', 'project_ids': self.project_ids}
            atomic_json(self.journal_path, self.journal)
        self.api.claim_key = self.journal['claim_key']
        if self.journal['phase'] == 'finishing':
            state = (await self.api.call('POST', '/claim', json={
                'claim_key': self.api.claim_key, 'auth_mode': 'chatgpt',
                'project_ids': self.project_ids, 'features': ['model-selection', 'reasoning-effort']})).json()
            if state.get('already_finished'):
                self.save(phase='done', server_status='finish_confirmed')
                self.clear()
                return True
        if self.journal['phase'] == 'claiming':
            response = await self.api.call('POST', '/claim', json={
                'claim_key': self.api.claim_key, 'auth_mode': 'chatgpt', 'project_ids': self.project_ids,
                'features': ['model-selection', 'reasoning-effort']})
            snapshot = response.json()['project']
            if snapshot is None:
                # A confirmed empty queue has no task to retain. Do not create 17,280 idle receipts/day.
                self.clear(record=False)
                return False
            if not snapshot.get('owner_id') or not ID.fullmatch(snapshot['owner_id']):
                raise IsolationError('网站尚未提供隔离所需的用户身份；已保留领取记录，不启动模型')
            self.save(snapshot=snapshot, phase='claimed')
        snapshot = self.journal['snapshot']
        w = self.workspace_factory(self.root, snapshot['owner_id'], snapshot['id'], self.journal['run_id'])
        if self.journal['phase'] == 'claimed':
            actual_model = None
            requested_effort = None
            stage = 'input'
            # No model starts until all server inputs and local isolation checks have passed.
            try:
                await self.heartbeat()
                await self.inputs(w, snapshot)
                def started(pid):
                    self.save(phase='running', pid=pid)
                stage = 'execution'
                options = {}
                if isinstance(self.executor, CodexExecutor) and self.executor.gateway:
                    options['on_gateway_model'] = lambda model: self.save(confirmed_model=model)
                result = await self.executor.run(w, snapshot, self.heartbeat, started, **options)
                actual_model = result.get('model')
                requested_effort = result.get('reasoning_effort')
                body = result['summary']
                if result['checks']:
                    body += '\n\n本轮检查：\n' + '\n'.join('• ' + c for c in result['checks'])
                outcome = result['outcome']
                if outcome == 'review':
                    stage = 'delivery'
                    from . import native_files
                    payload = native_files.archive(w.output) if w.native else archive_outputs(w.output)
                    payload_path = w.control / 'delivery.zip'
                    try:
                        if w.native:
                            native_files.write_new(payload_path, payload)
                        else:
                            self.write_artifact(payload_path, payload)
                    except OSError:
                        raise IsolationError('交付暂存路径异常，禁止写入') from None
                    self.save(artifact=str(payload_path), artifact_sha256=hashlib.sha256(payload).hexdigest())
            except Cancelled:
                outcome, body = 'cancelled', '已停止本轮制作，保留当前项目文件。'
            except httpx.HTTPError:
                if self.journal['phase'] != 'running':
                    raise
                # Executor.run has already killed and reaped its process in finally.
                # Persist a finish-only recovery so reconnecting never starts a second model turn.
                outcome, body = 'failed', '制作端连接中断，本轮进程已停止。当前项目文件已保留，可检查后重试。'
            except (IsolationError, asyncio.TimeoutError) as exc:
                failure = describe_failure(exc, stage)
                atomic_json(w.control / 'failure.json', failure)
                self.save(failure=failure)
                outcome, body = 'failed', failure['message'] + '\n错误编号：' + failure['code']
            # Network or unexpected failures deliberately keep an unresolved journal; do not guess success.
            self.save(phase='finishing', result={'outcome': outcome, 'body': body[:8000],
                                               'version': snapshot['version'],
                                               'model': actual_model or self.journal.get('confirmed_model'),
                                               **({'reasoning_effort': requested_effort} if requested_effort else {})})
        result = self.journal['result']
        try:
            await self.heartbeat()
        except Cancelled:
            result = {**result, 'outcome': 'cancelled', 'body': '已停止本轮制作，保留当前项目文件。'}
            self.save(result=result)
        if result['outcome'] == 'review':
            payload = read_regular(Path(self.journal['artifact']), FILE_LIMIT)
            if hashlib.sha256(payload).hexdigest() != self.journal['artifact_sha256']:
                raise IsolationError('待回传成果已变化，禁止上传')
            r = await self.api.call('POST', f"/{snapshot['id']}/files", content=payload, headers={
                'Content-Type': 'application/octet-stream',
                'X-Filename': quote(f"项目成果-v{snapshot['version'] + 1}.zip"),
                'Idempotency-Key': self.journal['run_id'] + '-delivery',
            })
            if r.json()['sha256'] != self.journal['artifact_sha256']:
                raise IsolationError('网站回传文件校验失败')
        response = await self.api.call('POST', f"/{snapshot['id']}/finish", json=result)
        self.save(phase='done', server_status=response.json()['status'])
        self.clear()
        return True
