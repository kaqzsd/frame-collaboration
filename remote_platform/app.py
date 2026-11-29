import asyncio
import contextlib
import hashlib
import json
import logging
import re
import secrets
import shutil
import time
import warnings
from typing import Literal
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select, update

from .config import ROOT, Settings
from .database import Database
from .models import Account, Actor, Artifact, Attempt, Invitation, Job, LoginSession, Setting, Transfer, now, uid
from .service import ACTIVE_TRANSFER, Problem, Service, artifact_json, digest, validate_image_upscale
from .workflows import WorkflowRegistry
from .shopping import install_shopping
from .projects import install_projects
from .project_files import cleanup_deleted
from .accounts import install_accounts, login_identity

log = logging.getLogger(__name__)
COOKIE = "rp_session"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JobInput(StrictModel):
    workflow_id: str
    prompt: str = Field(default="素材放大", min_length=1, max_length=6000)
    seed: str | None = None
    input_id: str | None = None
    input_ids: list[str] | None = Field(default=None, max_length=9)
    aspect_ratio: Literal["16:9", "9:16"] | None = None
    megapixels: Literal[0.4, 0.5, 0.6, 0.7, 0.8] | None = None
    duration: Literal[5, 8, 10] | None = None
    upscale: Literal[2, 4, 6, 8] | None = None

    @field_validator("prompt")
    @classmethod
    def prompt_valid(cls, value):
        if not value.strip() or len(value.encode()) > 24576:
            raise ValueError("提示词为空或过长")
        return value

    @field_validator("seed")
    @classmethod
    def seed_valid(cls, value):
        if value is not None and (not re.fullmatch(r"\d{1,19}", value) or int(value) >= 2**63):
            raise ValueError("种子必须为 0 到 9223372036854775807 的整数")
        return str(int(value)) if value is not None else None


class Credentials(StrictModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=512)


class Registration(StrictModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_]{3,32}$")
    password: str = Field(min_length=8, max_length=128)
    invitation_code: str = Field(min_length=16, max_length=128)


class TransferInput(StrictModel):
    artifact_id: str


class VideoUploadInput(StrictModel):
    size: int = Field(gt=0, le=128 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class PauseInput(StrictModel):
    paused: bool


class DispatchInput(StrictModel):
    closed: bool


def fingerprint(sdp):
    values = set(re.findall(r"^a=fingerprint:sha-256 ([A-Fa-f0-9:]+)\r?$", sdp, re.MULTILINE))
    if len(values) != 1 or not re.fullmatch(r"(?:[A-Fa-f0-9]{2}:){31}[A-Fa-f0-9]{2}", next(iter(values), "")):
        raise Problem("SDP_INVALID", "无法验证连接身份")
    if " typ relay" in sdp or "m=audio" in sdp or "m=video" in sdp:
        raise Problem("SDP_INVALID", "此服务仅允许直接文件连接")
    return values.pop().upper()


class Hub:
    def __init__(self):
        self.browsers = {}
        self.workers = {}

    async def refresh(self):
        for connection_id, (_, ws) in list(self.browsers.items()):
            try:
                await asyncio.wait_for(ws.send_json({"type": "refresh"}), 2)
            except Exception:
                self.browsers.pop(connection_id, None)

    async def to_worker(self, worker_id, message):
        target = self.workers.get(worker_id)
        if not target:
            raise Problem("WORKER_OFFLINE", "生成电脑尚未连接", 409)
        await asyncio.wait_for(target[1].send_json(message), 5)


def normalize_image(source, target, limit, upscale=None):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(source) as original:
            if original.format not in {"JPEG", "PNG", "WEBP"} or getattr(original, "n_frames", 1) != 1:
                raise Problem("INPUT_INVALID", "请上传静态 JPG、PNG 或 WebP 图片")
            if original.width * original.height > 20_000_000 or max(original.size) > 8192:
                raise Problem("INPUT_INVALID", "图片尺寸过大，请缩小后重试")
            if upscale is not None:
                validate_image_upscale(original.width, original.height, upscale)
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.save(target, format="JPEG", quality=95)
    if target.stat().st_size > limit:
        raise Problem("INPUT_TOO_LARGE", "规范化后的图片超过 10 MiB")
    hasher = hashlib.sha256()
    with target.open("rb") as handle:
        while chunk := handle.read(65536):
            hasher.update(chunk)
    return target.stat().st_size, hasher.hexdigest()


def create_app(settings=None):
    settings = settings or Settings()
    if settings.origin.startswith("https:") and not settings.secure_cookies:
        raise RuntimeError("HTTPS production requires PLATFORM_SECURE_COOKIES=true")
    if settings.cookie_domain and (not settings.secure_cookies or settings.cookie_domain != '.zuichenji.cn'):
        raise RuntimeError('Shared login requires HTTPS and the explicitly owned site domain')
    cookie_name = 'rp_shared_session' if settings.cookie_domain else COOKIE
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    uploads = settings.data_dir / "uploads"
    uploads.mkdir(exist_ok=True)
    db = Database(settings.data_dir / "platform.db")
    service = Service(db, settings, WorkflowRegistry())
    hub = Hub()
    limits = defaultdict(deque)
    upload_slots = asyncio.Semaphore(2)

    async def maintenance():
        while True:
            await asyncio.sleep(30)
            try:
                await asyncio.to_thread(cleanup_deleted, db, settings.data_dir / 'project-files')
                for artifact_id in service.maintenance():
                    (uploads / f"{artifact_id}.jpg").unlink(missing_ok=True)
                    (uploads / f"{artifact_id}.part").unlink(missing_ok=True)
                await hub.refresh()
            except Exception:
                log.exception("Maintenance failed")

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(maintenance())
        recovery = asyncio.create_task(app.state.direct_replies.maintain())
        try:
            yield
        finally:
            for job in (task, recovery):
                job.cancel()
            await asyncio.gather(task, recovery, return_exceptions=True)
            db.engine.dispose()

    app = FastAPI(title="Remote Comfy Platform", version="0.1.0", lifespan=lifespan)
    app.state.db, app.state.service, app.state.hub = db, service, hub

    def throttle(key, count, window):
        queue = limits[key]
        while queue and queue[0] < time.monotonic() - window:
            queue.popleft()
        if len(queue) >= count:
            raise Problem("TOO_MANY_REQUESTS", "请求过于频繁，请稍后重试", 429)
        queue.append(time.monotonic())

    def current(token):
        if not token:
            raise Problem("LOGIN_REQUIRED", "请先以游客身份进入", 401)
        with db.read() as s:
            login = s.get(LoginSession, digest(token))
            if not login or login.expires_at < now():
                raise Problem("LOGIN_REQUIRED", "会话已过期，请重新进入", 401)
            actor = s.get(Actor, login.user_id)
            return actor, login

    def auth(request: Request):
        actor, login = current(request.cookies.get(cookie_name))
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), login.csrf):
                raise Problem("CSRF_INVALID", "页面会话已变化，请刷新后重试", 403)
        return actor

    def admin(actor=Depends(auth)):
        if actor.role != "admin":
            raise Problem("FORBIDDEN", "需要管理员权限", 403)
        return actor

    def worker_auth(request: Request):
        expected = settings.worker_token
        if not expected or not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {expected}"):
            raise Problem("WORKER_AUTH", "Worker authentication failed", 401)

    @app.exception_handler(Problem)
    async def problem_handler(_, exc):
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)

    @app.middleware("http")
    async def boundaries(request, call_next):
        origin = request.headers.get("origin")
        if origin and origin not in settings.origins:
            return JSONResponse({"code": "ORIGIN_INVALID", "message": "不允许此来源"}, status_code=403)
        project_upload = request.method == 'POST' and bool(re.fullmatch(
            r'/api/v1/(projects|project-worker)/[^/]+/files', request.url.path))
        raw_upload = request.url.path == '/api/v1/uploads' or project_upload
        max_bytes = (10 * 1024 * 1024 if project_upload else settings.upload_limit) if raw_upload else 65536
        try:
            if int(request.headers.get("content-length", "0")) > max_bytes:
                return JSONResponse({"code": "REQUEST_TOO_LARGE", "message": "内容超过大小限制"}, status_code=413)
        except ValueError:
            return JSONResponse({"code": "BAD_REQUEST", "message": "无效请求"}, status_code=400)
        # JSON bodies require bounded HTTP framing; uploads enforce limits while streaming.
        if request.method in {"POST", "PATCH", "PUT"} and not raw_upload:
            if request.headers.get("transfer-encoding"):
                return JSONResponse({"code": "LENGTH_REQUIRED", "message": "此接口需要内容长度"}, status_code=411)
            body = await request.body()
            if len(body) > 65536:
                return JSONResponse({"code": "REQUEST_TOO_LARGE", "message": "内容超过大小限制"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; "
            "worker-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def session_response(actor):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with db.write() as s:
            s.add(LoginSession(token_hash=digest(token), user_id=actor.id, csrf=csrf,
                               expires_at=now() + settings.session_days * 86400))
        response = JSONResponse({"id": actor.id, "name": actor.name, "role": actor.role, "csrf": csrf})
        response.set_cookie(cookie_name, token, httponly=True, secure=settings.secure_cookies,
                            samesite="strict", domain=settings.cookie_domain, max_age=settings.session_days * 86400)
        return response

    @app.post("/api/v1/auth/guest")
    async def guest(request: Request):
        with contextlib.suppress(Problem):
            actor, login = current(request.cookies.get(cookie_name))
            return {"id": actor.id, "name": actor.name, "role": actor.role, "csrf": login.csrf}
        throttle(("guest", request.client.host), 40, 60)
        with db.write() as s:
            actor = Actor(id=uid(), role="guest", name="游客")
            s.add(actor)
        return session_response(actor)

    @app.post("/api/v1/auth/login")
    async def login(data: Credentials, request: Request):
        throttle(("login", request.client.host), 10, 900)
        username = data.username.strip().lower()
        with db.read() as s:
            actor, password_hash = login_identity(s, username, settings)
        valid = False
        if password_hash:
            try:
                valid = await asyncio.to_thread(PasswordHasher().verify, password_hash, data.password)
            except (VerificationError, ValueError):
                pass
        if not valid:
            raise Problem("LOGIN_FAILED", "用户名或密码不正确", 401)
        with db.write() as s:
            actor, current_hash = login_identity(s, username, settings)
            if current_hash != password_hash:
                raise Problem('LOGIN_FAILED', '账户已变化，请重试', 401)
            if not actor:
                actor = Actor(id=uid(), role="admin", name=settings.admin_username)
                s.add(actor)
        return session_response(actor)

    @app.post("/api/v1/auth/register", status_code=201)
    async def register(data: Registration, request: Request, actor=Depends(auth)):
        throttle(("register", request.client.host), 10, 900)
        if actor.role != "guest":
            raise Problem("ALREADY_REGISTERED", "当前已登录账户，请先退出", 409)
        username = data.username.lower()
        if username == settings.admin_username.lower():
            raise Problem("USERNAME_UNAVAILABLE", "此用户名不可用", 409)
        hashed = await asyncio.to_thread(PasswordHasher().hash, data.password)
        with db.write() as s:
            # Recheck identity and consume the invitation in the same write transaction.
            member = s.get(Actor, actor.id)
            if member.role != "guest":
                raise Problem("ALREADY_REGISTERED", "当前账户已完成注册，请重新登录", 409)
            invite = s.scalar(select(Invitation).where(Invitation.code_hash == digest(data.invitation_code.strip())))
            if not invite or invite.revoked or invite.used_by or invite.expires_at <= now():
                raise Problem("INVITATION_INVALID", "邀请码无效、已使用或已过期", 400)
            if s.scalar(select(Account).where(Account.username == username)):
                raise Problem("USERNAME_UNAVAILABLE", "此用户名不可用", 409)
            s.add(Account(user_id=member.id, username=username, password_hash=hashed))
            member.role, member.name = "member", username
            invite.used_by, invite.used_at = member.id, now()
            s.execute(update(Job).where(Job.user_id == member.id, Job.status == "queued", Job.priority < 50)
                      .values(priority=50))
            s.execute(delete(LoginSession).where(LoginSession.user_id == member.id))
        response = session_response(member)
        response.status_code = 201
        await hub.refresh()
        return response

    def invitation_json(invite):
        return {"id": invite.id, "created_at": invite.created_at, "expires_at": invite.expires_at,
                "state": "used" if invite.used_by else "revoked" if invite.revoked else
                "expired" if invite.expires_at <= now() else "available"}

    @app.get("/api/v1/admin/invitations")
    async def invitations(actor=Depends(admin)):
        with db.read() as s:
            return [invitation_json(i) for i in s.scalars(
                select(Invitation).order_by(Invitation.created_at.desc(), Invitation.id).limit(100))]

    @app.post("/api/v1/admin/invitations", status_code=201)
    async def create_invitation(request: Request, actor=Depends(admin)):
        throttle(("invite", actor.id), 30, 60)
        code = secrets.token_urlsafe(24)
        with db.write() as s:
            invite = Invitation(id=uid(), code_hash=digest(code), created_by=actor.id,
                                created_at=now(), expires_at=now() + 7 * 86400, revoked=False)
            s.add(invite)
        return {**invitation_json(invite), "code": code}

    @app.post("/api/v1/admin/invitations/{invitation_id}/revoke")
    async def revoke_invitation(invitation_id: str, actor=Depends(admin)):
        with db.write() as s:
            invite = s.get(Invitation, invitation_id)
            if not invite:
                raise Problem("NOT_FOUND", "找不到此邀请码", 404)
            if invite.used_by:
                raise Problem("INVITATION_USED", "此邀请码已使用", 409)
            invite.revoked = True
            return invitation_json(invite)

    @app.get("/api/v1/me")
    async def me(request: Request):
        actor, login = current(request.cookies.get(cookie_name))
        return {"id": actor.id, "name": actor.name, "role": actor.role, "csrf": login.csrf}

    @app.post("/api/v1/auth/logout")
    async def logout(request: Request, actor=Depends(auth)):
        with db.write() as s:
            s.delete(s.get(LoginSession, digest(request.cookies[cookie_name])))
            for transfer in s.scalars(select(Transfer).where(Transfer.user_id == actor.id,
                                                            Transfer.state.in_(ACTIVE_TRANSFER))):
                transfer.state = "cancelled"
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie_name, domain=settings.cookie_domain)
        return response

    @app.get("/api/v1/workflows")
    async def workflows():
        return service.registry.public()

    @app.get("/api/v1/prompt-template")
    async def prompt_template():
        return FileResponse(ROOT / "resources/MiniMax-H3-Prompt-Guide.zip",
                            filename="MiniMax-H3-Prompt-Guide.zip", media_type="application/zip")

    @app.get("/api/v1/platform-status")
    async def platform_status():
        return service.status()

    @app.get("/healthz")
    async def health():
        return {"ok": True}

    @app.post("/api/v1/jobs", status_code=201)
    async def submit(data: JobInput, request: Request, actor=Depends(auth)):
        result = service.create_job(actor, data.model_dump(), request.headers.get("idempotency-key"))
        await hub.refresh()
        return result

    @app.get("/api/v1/jobs")
    async def jobs(all: bool = False, before: int | None = None, actor=Depends(auth)):
        return service.jobs(actor, all, before)

    @app.get("/api/v1/jobs/{job_id}")
    async def get_job(job_id: str, actor=Depends(auth)):
        return service.get_job(actor, job_id)

    @app.post("/api/v1/jobs/{job_id}/cancel", status_code=202)
    async def cancel(job_id: str, actor=Depends(auth)):
        result = service.cancel(actor, job_id)
        await hub.refresh()
        return result

    @app.post("/api/v1/jobs/{job_id}/promote")
    async def promote(job_id: str, actor=Depends(admin)):
        result = service.promote(actor, job_id)
        await hub.refresh()
        return result

    @app.post("/api/v1/admin/scheduler/pause")
    async def pause(data: PauseInput, actor=Depends(admin)):
        with db.write() as s:
            s.get(Setting, "paused").value = "true" if data.paused else "false"
        await hub.refresh()
        return {"paused": data.paused}

    @app.post("/api/v1/admin/scheduler/close-all")
    async def close_all(data: DispatchInput, actor=Depends(admin)):
        with db.write() as s:
            s.get(Setting, "dispatch_closed").value = "true" if data.closed else "false"
        await hub.refresh()
        return {"dispatch_closed": data.closed}

    @app.post("/api/v1/uploads", status_code=201)
    async def upload(request: Request, upscale: int | None = None, actor=Depends(auth)):
        if upscale is not None and upscale not in {4, 6, 8}:
            raise Problem("PARAMETERS_INVALID", "图像放大倍数仅支持 4、6、8", 422)
        if shutil.disk_usage(uploads).free < settings.upload_min_free:
            raise Problem("DISK_FULL", "暂存空间不足，请稍后重试", 507)
        if upload_slots.locked():
            raise Problem("UPLOAD_BUSY", "正在处理其他首图，请稍后重试", 429)
        async with upload_slots:
            artifact_id = service.reserve_upload(actor)
            source, target = uploads / f"{artifact_id}.part", uploads / f"{artifact_id}.jpg"
            try:
                size = 0
                with source.open("xb") as handle:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > settings.upload_limit:
                            raise Problem("INPUT_TOO_LARGE", "首图最大为 10 MiB", 413)
                        handle.write(chunk)
                size, sha = await asyncio.to_thread(normalize_image, source, target, settings.upload_limit, upscale)
                with db.write() as s:
                    a = s.get(Artifact, artifact_id)
                    a.size, a.sha256, a.reserved, a.availability = size, sha, 0, "available"
                    with Image.open(target) as decoded:
                        a.media_info = {"width": decoded.width, "height": decoded.height}
                    result = artifact_json(a)
                return result
            except BaseException as exc:
                target.unlink(missing_ok=True)
                with db.write() as s:
                    a = s.get(Artifact, artifact_id)
                    a.availability, a.reserved = "deleted", 0
                if isinstance(exc, (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning)):
                    raise Problem("INPUT_INVALID", "图片无法安全读取，请换一张图片") from exc
                raise
            finally:
                source.unlink(missing_ok=True)

    @app.delete("/api/v1/uploads/{artifact_id}")
    async def delete_upload(artifact_id: str, actor=Depends(auth)):
        with db.write() as s:
            a = s.get(Artifact, artifact_id)
            if not a or a.owner_id != actor.id or a.kind not in {"input", "video_input"}:
                raise Problem("NOT_FOUND", "找不到此首图", 404)
            if a.job_id or (a.availability == "pending" and a.kind != "video_input"):
                raise Problem("INPUT_BUSY", "首图已绑定任务或仍在上传", 409)
            a.availability, a.size, a.reserved = "deleted", 0, 0
        (uploads / f"{artifact_id}.jpg").unlink(missing_ok=True)
        return {"ok": True}

    @app.get("/api/v1/worker/inputs/{artifact_id}", dependencies=[Depends(worker_auth)])
    async def worker_input(artifact_id: str):
        with db.read() as s:
            a = s.get(Artifact, artifact_id)
            attempt = s.scalar(select(Attempt).where(Attempt.job_id == a.job_id,
                Attempt.worker_id == settings.worker_id, Attempt.released_at.is_(None))) if a and a.job_id else None
            if not a or a.kind != "input" or not attempt or a.availability != "available":
                raise Problem("NOT_FOUND", "Input unavailable", 404)
        return FileResponse(uploads / f"{artifact_id}.jpg", media_type="image/jpeg")

    @app.post("/api/v1/transfers", status_code=201)
    async def create_transfer(data: TransferInput, actor=Depends(auth)):
        return service.create_transfer(actor, data.artifact_id)

    @app.post("/api/v1/video-uploads", status_code=201)
    async def video_upload(data: VideoUploadInput, actor=Depends(auth)):
        return service.reserve_video(actor, data.model_dump())

    @app.post("/api/v1/transfers/{transfer_id}/reconnect")
    async def reconnect(transfer_id: str, data: TransferInput, actor=Depends(auth)):
        result = service.create_transfer(actor, data.artifact_id, transfer_id)
        with contextlib.suppress(Problem):
            await hub.to_worker(settings.worker_id, {"type": "transfer.close", "transfer_id": transfer_id})
        return result

    @app.post("/api/v1/transfers/{transfer_id}/cancel")
    async def cancel_transfer(transfer_id: str, actor=Depends(auth)):
        with db.write() as s:
            t = s.get(Transfer, transfer_id)
            if not t or t.user_id != actor.id:
                raise Problem("NOT_FOUND", "找不到此传输", 404)
            t.state = "cancelled"
            worker_id = t.worker_id
        with contextlib.suppress(Problem):
            await hub.to_worker(worker_id, {"type": "transfer.close", "transfer_id": transfer_id})
        return {"ok": True}

    @app.websocket("/api/v1/browser/ws")
    async def browser_ws(ws: WebSocket):
        if ws.headers.get("origin") not in settings.origins:
            await ws.close(code=4403)
            return
        try:
            actor, _ = current(ws.cookies.get(cookie_name))
        except Problem:
            await ws.close(code=4401)
            return
        await ws.accept()
        connection_id = uid()
        hub.browsers[connection_id] = (actor.id, ws)
        await ws.send_json({"type": "connected"})
        try:
            while True:
                raw = await ws.receive_text()
                if len(raw.encode()) > 65536:
                    await ws.close(code=1009)
                    break
                current(ws.cookies.get(cookie_name))
                throttle(("ws", actor.id), 180, 60)
                data = json.loads(raw)
                if not isinstance(data, dict):
                    await ws.close(code=4400)
                    break
                try:
                    if data.get("type") == "ping":
                        await ws.send_json({"type": "pong"})
                        continue
                    if data.get("type") not in {"signal.offer", "transfer.completed"}:
                        raise Problem("MESSAGE_INVALID", "不支持的消息")
                    with db.write() as s:
                        t = s.get(Transfer, data.get("transfer_id"))
                        if (not t or t.user_id != actor.id or t.generation != data.get("generation")
                                or t.state not in ACTIVE_TRANSFER or t.expires_at < now()):
                            raise Problem("TRANSFER_INVALID", "连接已失效，请重新获取", 403)
                        if data["type"] == "signal.offer":
                            if t.fingerprint or t.redemption_id or t.ticket_until < now():
                                raise Problem("TRANSFER_INVALID", "请重新申请连接", 409)
                            sdp = data.get("sdp", "")
                            t.fingerprint = fingerprint(sdp)
                            t.browser_id = connection_id
                            forward = {"type": "signal.offer", "transfer_id": t.id,
                                       "generation": t.generation, "artifact_id": t.artifact_id,
                                       "sdp": sdp, "fingerprint": t.fingerprint, "direction": t.direction}
                        else:
                            if t.direction != "download" or t.browser_id != connection_id or not t.redemption_id:
                                raise Problem("TRANSFER_INVALID", "传输尚未授权", 409)
                            t.state = "completed"
                            forward = {"type": "transfer.close", "transfer_id": t.id}
                        worker_id = t.worker_id
                    await hub.to_worker(worker_id, forward)
                except Problem as exc:
                    await ws.send_json({"type": "error", "transfer_id": data.get("transfer_id"),
                                        "generation": data.get("generation"),
                                        "code": exc.code, "message": exc.message})
        except (WebSocketDisconnect, RuntimeError, json.JSONDecodeError, Problem):
            pass
        finally:
            hub.browsers.pop(connection_id, None)

    @app.websocket("/api/v1/worker/ws")
    async def worker_ws(ws: WebSocket):
        if not settings.worker_token or not secrets.compare_digest(
            ws.headers.get("authorization", ""), f"Bearer {settings.worker_token}"
        ):
            await ws.close(code=4401)
            return
        await ws.accept()
        worker_id, epoch = None, None
        try:
            hello = await asyncio.wait_for(ws.receive_json(), 10)
            if not isinstance(hello, dict) or hello.get("type") != "worker.hello" or len(json.dumps(hello)) > 8192:
                await ws.close(code=4400)
                return
            worker_id = hello.get("worker_id")
            welcome = service.hello(worker_id, hello.get("capabilities", {}))
            epoch = welcome["epoch"]
            previous = hub.workers.get(worker_id)
            if previous:
                with contextlib.suppress(Exception):
                    await previous[1].close(code=4001)
            hub.workers[worker_id] = (epoch, ws)
            await ws.send_json({"type": "worker.welcome", **welcome})
            await hub.refresh()
            while True:
                raw = await ws.receive_text()
                if len(raw.encode()) > 65536:
                    await ws.close(code=1009)
                    break
                data = json.loads(raw)
                if not isinstance(data, dict):
                    await ws.close(code=4400)
                    break
                request_id = data.get("request_id")
                try:
                    with db.read() as s:
                        service.worker(s, worker_id, epoch)
                    kind = data.get("type")
                    if kind == "worker.heartbeat":
                        result = service.heartbeat(worker_id, epoch, data["state"], data.get("telemetry", {}))
                    elif kind == "job.request":
                        result = service.claim(worker_id, epoch)
                    elif kind == "job.permission":
                        result = service.submit_permission(worker_id, epoch, data)
                    elif kind == "job.event":
                        result = service.worker_event(worker_id, epoch, data)
                        await hub.refresh()
                    elif kind in {"transfer.redeem", "transfer.renew"}:
                        result = service.transfer_authorize(worker_id, data)
                    elif kind == "upload.completed":
                        result = service.complete_video_upload(worker_id, data)
                    elif kind in {"signal.answer", "signal.error"}:
                        with db.read() as s:
                            t = s.get(Transfer, data["transfer_id"])
                            if not t or t.worker_id != worker_id or t.generation != data.get("generation"):
                                raise Problem("TRANSFER_INVALID", "Unknown transfer", 403)
                            if kind == "signal.answer":
                                fingerprint(data.get("sdp", ""))
                            target = hub.browsers.get(t.browser_id)
                        if target:
                            await target[1].send_json({k: v for k, v in data.items() if k in {
                                "type", "transfer_id", "generation", "sdp", "message"
                            }})
                        result = {"ok": True}
                    else:
                        raise Problem("MESSAGE_INVALID", "Unknown worker message")
                    if request_id:
                        await ws.send_json({"type": "rpc.result", "request_id": request_id, "result": result})
                except (Problem, KeyError, ValueError, TypeError) as exc:
                    await ws.send_json({"type": "rpc.error", "request_id": request_id,
                                        "code": getattr(exc, "code", "MESSAGE_INVALID"),
                                        "message": getattr(exc, "message", "Invalid message")})
        except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError, json.JSONDecodeError, Problem):
            pass
        finally:
            if worker_id and hub.workers.get(worker_id, (None,))[0] == epoch:
                hub.workers.pop(worker_id, None)
                await hub.refresh()

    install_shopping(app, db, auth)
    install_projects(app, db, settings, auth, admin, session_response, throttle)
    install_accounts(app, db, settings, auth, session_response, throttle)

    if settings.web_dist.is_dir():
        app.mount("/assets", StaticFiles(directory=settings.web_dist / "assets"), name="assets")

        @app.get("/pangdonglai")
        async def shopping_page(request: Request):
            try:
                actor, _ = current(request.cookies.get(cookie_name))
            except Problem:
                actor = None
            if not actor or actor.role not in {"member", "admin"}:
                return RedirectResponse("/?returnTo=pangdonglai", status_code=303,
                                        headers={"Cache-Control": "no-store"})
            return FileResponse(settings.web_dist / "index.html", headers={"Cache-Control": "no-store"})

        @app.get("/")
        async def index():
            return FileResponse(settings.web_dist / "index.html")

        @app.get('/projects')
        @app.get('/account')
        async def projects_page():
            return FileResponse(settings.web_dist / 'index.html', headers={'Cache-Control': 'no-store'})

    return app
