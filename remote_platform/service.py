import hashlib
import json
import re
import secrets
from uuid import UUID

from sqlalchemy import case, func, or_, select

from .models import Actor, Artifact, Attempt, Job, JobEvent, Setting, Transfer, Worker, Workflow, now, uid
from .workflows import IMAGE_UPSCALE_MAX_LONG_EDGE, MAX_REFERENCE_IMAGES, MULTIREF_CAPABILITY, PARAMETERS_CAPABILITY, UPSCALE_CAPABILITY


TERMINAL = {"ready", "failed", "cancelled"}
ACTIVE_TRANSFER = {"connecting", "transferring"}
ROLE_ORDER = case((Actor.role == "admin", 2), (Actor.role == "member", 1), else_=0)


class Problem(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status


def validate_image_upscale(width, height, factor):
    limit = IMAGE_UPSCALE_MAX_LONG_EDGE
    if not width or not height or max(width, height) * factor > limit:
        maximum = limit // factor
        raise Problem("INPUT_TOO_LARGE", f"图像放大结果长边最多 {limit} 像素。"
                      f"选择 {factor} 倍时，原图长边最多 {maximum} 像素；"
                      f"当前原图 {width}×{height}，预计结果 {width * factor}×{height * factor}。"
                      "请缩小原图或选择较低倍数。")


def digest(value: str):
    return hashlib.sha256(value.encode()).hexdigest()


def artifact_json(a):
    return {key: getattr(a, key) for key in (
        "id", "name", "mime", "size", "sha256", "expires_at", "availability", "media_info", "kind"
    )}


class Service:
    def __init__(self, db, settings, registry):
        self.db, self.settings, self.registry = db, settings, registry
        with db.write() as s:
            for entry in registry.public():
                row = s.get(Workflow, entry["id"])
                if row and row.template_hash != entry["template_hash"]:
                    raise RuntimeError("Published workflow changed. Publish a new workflow ID/version.")
                if not row:
                    s.add(Workflow(id=entry["id"], version=1, template_hash=entry["template_hash"], spec=entry))
                else:
                    row.spec = entry
            if not s.get(Setting, "paused"):
                s.add(Setting(key="paused", value="false"))
            if not s.get(Setting, "dispatch_closed"):
                s.add(Setting(key="dispatch_closed", value="false"))

    def event(self, s, job, kind, payload=None, event_id=None):
        job.revision += 1
        s.add(JobEvent(job_id=job.id, type=kind, payload=payload or {}, event_id=event_id or uid()))

    def owned_job(self, s, job_id, actor, admin=False):
        job = s.scalar(select(Job).where(Job.id == job_id))
        if not job or (job.user_id != actor.id and not (admin and actor.role == "admin")):
            raise Problem("NOT_FOUND", "找不到这项任务", 404)
        return job

    def queue_positions(self, s):
        return {job_id: index + 1 for index, job_id in enumerate(s.scalars(
            select(Job.id).join(Actor, Actor.id == Job.user_id).where(Job.status == "queued")
            .order_by(ROLE_ORDER.desc(), Job.priority.desc(), Job.seq)
        ))}

    def job_json(self, s, job, actor, positions=None):
        positions = positions if positions is not None else self.queue_positions(s)
        artifacts = list(s.scalars(select(Artifact).where(
            Artifact.job_id == job.id, Artifact.kind == "output"
        ))) if job.user_id == actor.id else []
        return {
            **{k: getattr(job, k) for k in ("id", "workflow_id", "status", "phase", "progress",
                "priority", "revision", "created_at", "started_at", "finished_at", "error",
                "cancel_requested")},
            "prompt": job.prompt if job.user_id == actor.id else "其他访客的任务",
            "seed": job.seed if job.user_id == actor.id else None,
            "reference_count": len(job.input_ids),
            **self.registry.parameters(job.workflow_id, **job.generation_parameters),
            "mine": job.user_id == actor.id,
            "queue_tier": s.get(Actor, job.user_id).role,
            "queue_position": positions.get(job.id),
            "artifacts": [artifact_json(a) for a in artifacts],
        }

    def create_job(self, actor, data, idem):
        if not idem or len(idem) > 128:
            raise Problem("IDEMPOTENCY_REQUIRED", "请使用有效的提交标识")
        # Preserve pre-upgrade idempotency keys when the new options are omitted.
        request_data = {k: v for k, v in data.items()
                        if k not in {"aspect_ratio", "megapixels", "duration", "upscale", "input_ids"} or v is not None}
        request_hash = digest(json.dumps(request_data, sort_keys=True, ensure_ascii=False))
        with self.db.write() as s:
            previous = s.scalar(select(Job).where(Job.user_id == actor.id, Job.idem_key == idem))
            if previous:
                if previous.request_hash != request_hash:
                    raise Problem("IDEMPOTENCY_CONFLICT", "同一提交标识的内容发生了变化", 409)
                return self.job_json(s, previous, actor)
            spec = self.registry.entries.get(data["workflow_id"])
            if not spec:
                raise Problem("WORKFLOW_INVALID", "不支持此工作流")
            try:
                parameters = self.registry.parameters(spec["id"], **{
                    k: data.get(k) for k in ("aspect_ratio", "megapixels", "duration", "upscale")})
            except ValueError as exc:
                raise Problem("PARAMETERS_INVALID", "请选择支持的比例、画面规格和时长") from exc
            image, references = None, []
            if spec["mode"] == "r2v":
                ids = data.get("input_ids") or []
                if data.get("input_id") or not 2 <= len(ids) <= MAX_REFERENCE_IMAGES or len(set(ids)) != len(ids):
                    raise Problem("INPUT_INVALID", "请上传 2～9 张不同的参考图片")
                for artifact_id in ids:
                    reference = s.get(Artifact, artifact_id)
                    if (not reference or reference.owner_id != actor.id or reference.kind != "input"
                            or reference.availability != "available" or reference.expires_at < now() or reference.job_id):
                        raise Problem("INPUT_INVALID", "请重新上传属于本次任务的参考图片")
                    references.append(reference)
            elif data.get("input_ids"):
                raise Problem("INPUT_INVALID", "只有多图参考工作流接受参考图片列表")
            if spec["mode"] in {"i2v", "image_upscale", "video_upscale"}:
                image = s.get(Artifact, data.get("input_id")) if data.get("input_id") else None
                expected_kind = "video_input" if spec["mode"] == "video_upscale" else "input"
                if (not image or image.owner_id != actor.id or image.kind != expected_kind
                        or image.availability != "available" or image.expires_at < now() or image.job_id):
                    raise Problem("INPUT_INVALID", "请重新上传属于本次任务的素材")
                if spec["mode"] == "image_upscale":
                    width, height = image.media_info.get("width", 0), image.media_info.get("height", 0)
                    factor = parameters["upscale"]
                    validate_image_upscale(width, height, factor)
            elif data.get("input_id"):
                raise Problem("INPUT_INVALID", "文生视频无需首图")
            seed = data.get("seed") or ("42" if "upscale" in spec else str(secrets.randbelow(2**63)))
            job = Job(id=uid(), user_id=actor.id, workflow_id=spec["id"], template_hash=spec["template_hash"],
                      prompt=data["prompt"].strip(), seed=seed, input_id=image.id if image else None,
                      input_ids=[a.id for a in references],
                      generation_parameters=parameters,
                      priority={"admin": 100, "member": 50}.get(actor.role, 0),
                      idem_key=idem, request_hash=request_hash,
                      revision=1, status="queued", phase="queued", progress={})
            s.add(job)
            s.flush()
            if image:
                image.job_id = job.id
            for reference in references:
                reference.job_id = job.id
            self.event(s, job, "job.queued")
            return self.job_json(s, job, actor)

    def jobs(self, actor, all_jobs=False, before=None):
        with self.db.read() as s:
            query = select(Job)
            queue_view = all_jobs and actor.role == "admin"
            if queue_view:
                # Show the actual queue head, including when more than 50 jobs are waiting.
                query = query.join(Actor, Actor.id == Job.user_id).order_by(
                                       case((Job.status.not_in(TERMINAL | {"queued"}), 0),
                                           (Job.status == "queued", 1), else_=2),
                                       ROLE_ORDER.desc(),
                                       Job.priority.desc(),
                                       case((Job.status == "queued", Job.seq), else_=-Job.seq))
                query = query.offset(before or 0)
            else:
                query = query.where(Job.user_id == actor.id)
                if before:
                    query = query.where(Job.seq < before)
                query = query.order_by(Job.seq.desc())
            rows = list(s.scalars(query.limit(50)))
            cursor = (before or 0) + 50 if queue_view else (rows[-1].seq if rows else None)
            positions = self.queue_positions(s)
            return {"items": [self.job_json(s, j, actor, positions) for j in rows],
                    "next_cursor": cursor if len(rows) == 50 else None}

    def get_job(self, actor, job_id):
        with self.db.read() as s:
            return self.job_json(s, self.owned_job(s, job_id, actor, admin=True), actor)

    def cancel(self, actor, job_id):
        with self.db.write() as s:
            j = self.owned_job(s, job_id, actor, admin=True)
            if j.status not in TERMINAL:
                j.cancel_requested = True
                if j.status == "queued":
                    j.status, j.finished_at = "cancelled", now()
                self.event(s, j, "job.cancel_requested")
            return self.job_json(s, j, actor)

    def promote(self, actor, job_id):
        if actor.role != "admin":
            raise Problem("FORBIDDEN", "仅管理员可以调整顺序", 403)
        with self.db.write() as s:
            j = self.owned_job(s, job_id, actor, admin=True)
            if j.status != "queued":
                raise Problem("NOT_QUEUED", "只能调整尚未开始的任务", 409)
            j.priority = max(100, s.scalar(select(func.max(Job.priority)).where(Job.status == "queued")) or 0) + 1
            self.event(s, j, "job.promoted")
            return self.job_json(s, j, actor)

    def status(self):
        with self.db.read() as s:
            w = s.get(Worker, self.settings.worker_id)
            online = bool(w and w.last_seen >= now() - 45)
            counts = dict(s.execute(select(Job.status, func.count()).group_by(Job.status)).all())
            return {"worker_online": online, "worker_state": w.availability if online else "offline",
                    "queued": counts.get("queued", 0),
                    "running": sum(counts.get(x, 0) for x in ("assigned", "generating", "finalizing")),
                    "recovering": counts.get("recovery_required", 0),
                    "paused": s.get(Setting, "paused").value == "true",
                    "dispatch_closed": s.get(Setting, "dispatch_closed").value == "true",
                    "retention_days": 15,
                    "admin_configured": bool(self.settings.admin_password_hash)}

    def hello(self, worker_id, capabilities):
        if worker_id != self.settings.worker_id:
            raise Problem("WORKER_INVALID", "Worker identity mismatch", 403)
        with self.db.write() as s:
            w = s.get(Worker, worker_id)
            if not w:
                w = Worker(id=worker_id, epoch=0)
                s.add(w)
            w.epoch += 1
            w.last_seen, w.capabilities, w.availability = now(), capabilities, "recovering"
            a = s.scalar(select(Attempt).where(Attempt.worker_id == worker_id, Attempt.released_at.is_(None)))
            if a:
                a.epoch, a.lease_until = w.epoch, now() + 120
            return {"epoch": w.epoch, "active": self.assignment(s, a) if a else None,
                    "retention_days": 15}

    def worker(self, s, worker_id, epoch):
        w = s.get(Worker, worker_id)
        if not w or w.epoch != epoch:
            raise Problem("STALE_WORKER", "Stale worker connection", 409)
        return w

    def assignment(self, s, a):
        j = s.scalar(select(Job).where(Job.id == a.job_id))
        image = s.get(Artifact, j.input_id) if j.input_id else None
        return {"attempt_id": a.id, "job_id": j.id, "fence": a.fence, "prompt_id": a.prompt_id,
                "workflow_id": j.workflow_id, "template_hash": j.template_hash,
                "prompt": j.prompt, "seed": j.seed, "input": artifact_json(image) if image else None,
                "inputs": [artifact_json(s.get(Artifact, ident)) for ident in j.input_ids],
                "parameters": self.registry.parameters(j.workflow_id, **j.generation_parameters),
                "cancel_requested": j.cancel_requested, "retention_days": 15}

    def heartbeat(self, worker_id, epoch, state, telemetry):
        if state not in {"idle", "busy", "external_busy", "recovering", "draining"}:
            raise Problem("STATE_INVALID", "Invalid worker state")
        with self.db.write() as s:
            w = self.worker(s, worker_id, epoch)
            w.last_seen, w.availability, w.telemetry = now(), state, telemetry
            a = s.scalar(select(Attempt).where(Attempt.worker_id == worker_id, Attempt.released_at.is_(None)))
            protected = list(s.scalars(select(Artifact.id).join(Job, Job.id == Artifact.job_id).where(
                Artifact.kind == "video_input", Job.status.not_in(TERMINAL))))
            if a:
                a.lease_until = now() + 120
                j = s.scalar(select(Job).where(Job.id == a.job_id))
                return {"cancel_attempt": a.id if j.cancel_requested else None, "protected_video_inputs": protected}
            return {"cancel_attempt": None, "protected_video_inputs": protected}

    def claim(self, worker_id, epoch):
        with self.db.write() as s:
            w = self.worker(s, worker_id, epoch)
            current = s.scalar(select(Attempt).where(Attempt.worker_id == worker_id, Attempt.released_at.is_(None)))
            if current:
                return self.assignment(s, current)
            if s.get(Setting, "dispatch_closed").value == "true":
                return None
            if w.availability != "idle" or w.last_seen < now() - 45:
                return None
            query = select(Job).join(Actor, Actor.id == Job.user_id).where(Job.status == "queued")
            if s.get(Setting, "paused").value == "true":
                query = query.where(Actor.role.in_(("admin", "member")))
            for j in s.scalars(query.order_by(ROLE_ORDER.desc(), Job.priority.desc(), Job.seq)):
                if (w.capabilities.get(j.workflow_id) == j.template_hash
                        and w.capabilities.get(PARAMETERS_CAPABILITY) == "1"
                        and (j.workflow_id != "h3-r2v" or w.capabilities.get(MULTIREF_CAPABILITY) == "1")
                        and (not j.workflow_id.startswith("vosr2-") or w.capabilities.get(UPSCALE_CAPABILITY) == "1")):
                    a = Attempt(id=uid(), job_id=j.id, worker_id=worker_id, epoch=epoch, lease_until=now() + 120)
                    s.add(a)
                    s.flush()
                    j.status, j.phase, j.attempt_id = "assigned", "preparing", a.id
                    w.availability = "busy"
                    self.event(s, j, "job.assigned")
                    return self.assignment(s, a)
            return None

    def submit_permission(self, worker_id, epoch, data):
        with self.db.read() as s:
            self.worker(s, worker_id, epoch)
            a = s.get(Attempt, data["attempt_id"])
            if (not a or a.worker_id != worker_id or a.epoch != epoch
                    or a.fence != data["fence"] or a.released_at or a.lease_until < now()):
                raise Problem("ATTEMPT_INVALID", "Attempt is no longer authorized", 409)
            j = s.scalar(select(Job).where(Job.id == a.job_id))
            return {"allowed": not j.cancel_requested, "cancel_requested": j.cancel_requested}

    def worker_event(self, worker_id, epoch, data):
        with self.db.write() as s:
            self.worker(s, worker_id, epoch)
            a = s.get(Attempt, data["attempt_id"])
            if not a or a.worker_id != worker_id or a.fence != data["fence"]:
                raise Problem("ATTEMPT_INVALID", "Invalid attempt", 409)
            previous = s.scalar(select(JobEvent).where(JobEvent.event_id == data["event_id"]))
            if previous:
                if previous.job_id != a.job_id:
                    raise Problem("EVENT_INVALID", "Event id conflict", 409)
                return {"acked": data["event_id"]}
            if a.released_at and data["status"] in {"assigned", "generating", "finalizing", "recovery_required"}:
                self.event(s, s.scalar(select(Job).where(Job.id == a.job_id)),
                           "job.late_progress_ignored", event_id=data["event_id"])
                return {"acked": data["event_id"]}
            if a.released_at or data["seq"] <= a.last_seq:
                raise Problem("STALE_EVENT", "Stale task event", 409)
            j = s.scalar(select(Job).where(Job.id == a.job_id))
            state = data["status"]
            if state not in {"assigned", "generating", "finalizing", "ready", "failed", "cancelled", "recovery_required"}:
                raise Problem("STATE_INVALID", "Invalid job state")
            order = {"assigned": 0, "generating": 1, "finalizing": 2}
            if state in order and j.status in order and order[state] < order[j.status]:
                # A buffered WS progress event may arrive after history started finalization.
                a.last_seq = data["seq"]
                self.event(s, j, "job.stale_progress_ignored", event_id=data["event_id"])
                return {"acked": data["event_id"]}
            if state == "ready":
                outputs = data.get("artifacts", [])
                if not outputs or len(outputs) > 8:
                    raise Problem("OUTPUT_INVALID", "Expected verified outputs")
                for item in outputs:
                    allowed = {"id", "name", "mime", "size", "sha256"}
                    if not allowed <= set(item) or set(item) - (allowed | {"media_info"}) or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]):
                        raise Problem("OUTPUT_INVALID", "Invalid artifact metadata")
                    UUID(item["id"])
                    if (not isinstance(item["size"], int) or item["size"] <= 0
                            or item["mime"] not in {"video/mp4", "video/webm", "image/png", "image/jpeg"}
                            or len(item["name"]) > 180 or "/" in item["name"] or "\\" in item["name"]):
                        raise Problem("OUTPUT_INVALID", "Invalid artifact metadata")
                    s.add(Artifact(**item, owner_id=j.user_id, job_id=j.id, attempt_id=a.id,
                                   worker_id=worker_id, kind="output", availability="available",
                                   expires_at=now() + 15 * 86400))
            if state == "generating" and not j.started_at:
                j.started_at = now()
            if state in TERMINAL:
                j.finished_at = now()
                a.released_at = now()
                for ident in j.input_ids or ([j.input_id] if j.input_id else []):
                    image = s.get(Artifact, ident)
                    if image:
                        image.expires_at = now() + 86400
            j.status, j.phase = state, str(data.get("phase", state))[:80]
            j.progress = {k: v for k, v in data.get("progress", {}).items() if k in {"value", "max", "node"}}
            j.error = str(data.get("error", ""))[:300] or None
            a.last_seq = data["seq"]
            self.event(s, j, "job." + state, event_id=data["event_id"])
            return {"acked": data["event_id"]}

    def reserve_upload(self, actor):
        reserve = 2 * self.settings.upload_limit
        with self.db.write() as s:
            own = list(s.scalars(select(Artifact).where(
                Artifact.owner_id == actor.id, Artifact.kind == "input", Artifact.availability.in_(["pending", "available"])
            )))
            total = s.scalar(select(func.sum(Artifact.reserved + Artifact.size)).where(Artifact.kind == "input")) or 0
            if (sum(a.job_id is None for a in own) >= 10
                    or sum(a.reserved + a.size for a in own) + reserve > self.settings.upload_user_budget
                    or total + reserve > self.settings.upload_global_budget
                    or any(a.availability == "pending" for a in own)):
                raise Problem("UPLOAD_CAPACITY", "图片暂存空间或上传数量已达上限，请稍后重试", 429)
            a = Artifact(id=uid(), owner_id=actor.id, kind="input", reserved=reserve,
                         availability="pending", expires_at=now() + 86400)
            s.add(a)
            s.flush()
            return a.id

    def create_transfer(self, actor, artifact_id, reconnect=None):
        ticket = secrets.token_urlsafe(32)
        with self.db.write() as s:
            a = s.get(Artifact, artifact_id)
            if not a or a.owner_id != actor.id or a.kind not in {"output", "video_input"}:
                raise Problem("NOT_FOUND", "找不到此结果", 404)
            uploading = a.kind == "video_input"
            if (a.availability != ("pending" if uploading else "available") or a.expires_at <= now()
                    or (uploading and a.job_id)):
                raise Problem("ARTIFACT_EXPIRED", "文件已过期或不可用", 410)
            w = s.get(Worker, a.worker_id)
            if not w or w.last_seen < now() - 45:
                raise Problem("WORKER_OFFLINE", "生成电脑离线，请稍后获取", 409)
            if uploading and w.capabilities.get(UPSCALE_CAPABILITY) != "1":
                raise Problem("WORKER_UPGRADE", "生成电脑正在更新，请稍后上传", 409)
            t = s.get(Transfer, reconnect) if reconnect else None
            if reconnect and (not t or t.user_id != actor.id or t.artifact_id != artifact_id):
                raise Problem("NOT_FOUND", "找不到此传输", 404)
            active = list(s.scalars(select(Transfer).where(
                Transfer.state.in_(ACTIVE_TRANSFER), Transfer.expires_at > now(),
                Transfer.last_activity > now() - 90
            )))
            others = [x for x in active if not t or x.id != t.id]
            if any(x.user_id == actor.id for x in others) or len(others) >= 2:
                raise Problem("TRANSFER_BUSY", "已有文件正在传输，请先完成或取消", 409)
            if t:
                t.generation += 1
            else:
                t = Transfer(id=uid(), user_id=actor.id, artifact_id=a.id, worker_id=a.worker_id, generation=1,
                             direction="upload" if uploading else "download")
                s.add(t)
            t.state, t.ticket_hash, t.ticket_until = "connecting", digest(ticket), now() + 120
            t.expires_at, t.last_activity = now() + 7200, now()
            t.fingerprint, t.redemption_id, t.browser_id = None, None, None
            return {"id": t.id, "generation": t.generation, "ticket": ticket,
                    "artifact": artifact_json(a), "ice_servers": [{"urls": self.settings.stun_url}]
                    if self.settings.stun_url else []}

    def transfer_authorize(self, worker_id, data):
        with self.db.write() as s:
            t = s.get(Transfer, data["transfer_id"])
            if (not t or t.worker_id != worker_id or t.generation != data["generation"]
                    or t.state not in ACTIVE_TRANSFER or t.expires_at < now()):
                raise Problem("TRANSFER_INVALID", "Transfer authorization expired", 403)
            if data.get("type") == "transfer.redeem":
                if not secrets.compare_digest(t.ticket_hash, digest(data.get("ticket", ""))):
                    raise Problem("TICKET_INVALID", "Invalid ticket", 403)
                if t.redemption_id:
                    if t.redemption_id != data["redemption_id"]:
                        raise Problem("TICKET_REPLAY", "Ticket already redeemed", 403)
                elif t.ticket_until < now():
                    raise Problem("TICKET_EXPIRED", "Ticket expired", 403)
                if t.fingerprint != data["fingerprint"]:
                    raise Problem("PEER_INVALID", "Peer identity mismatch", 403)
                t.redemption_id = data["redemption_id"]
                t.state = "transferring"
            elif not t.redemption_id:
                raise Problem("TICKET_REQUIRED", "Authenticate first", 403)
            t.last_activity = now()
            a = s.get(Artifact, t.artifact_id)
            if a.availability != ("pending" if t.direction == "upload" else "available") or a.expires_at + 7200 < now():
                raise Problem("ARTIFACT_EXPIRED", "Artifact expired", 410)
            return {"artifact": artifact_json(a), "lease_seconds": 90, "direction": t.direction}

    def reserve_video(self, actor, data):
        with self.db.write() as s:
            w = s.get(Worker, self.settings.worker_id)
            if not w or w.last_seen < now() - 45 or w.capabilities.get(UPSCALE_CAPABILITY) != "1":
                raise Problem("WORKER_OFFLINE", "生成电脑离线或正在更新，请稍后上传", 409)
            own = list(s.scalars(select(Artifact).where(Artifact.owner_id == actor.id,
                Artifact.kind == "video_input", Artifact.availability.in_(("pending", "available")),
                Artifact.job_id.is_(None))))
            if len(own) >= 2 or any(a.availability == "pending" for a in own):
                raise Problem("UPLOAD_CAPACITY", "请先提交或移除已有视频素材", 429)
            a = Artifact(id=uid(), owner_id=actor.id, worker_id=w.id, kind="video_input",
                         name="source.mp4", mime="video/mp4", size=data["size"], sha256=data["sha256"],
                         availability="pending", expires_at=now() + 86400)
            s.add(a)
            s.flush()
            return artifact_json(a)

    def complete_video_upload(self, worker_id, data):
        with self.db.write() as s:
            t = s.get(Transfer, data["transfer_id"])
            if (not t or t.direction != "upload" or t.worker_id != worker_id
                    or t.generation != data["generation"] or not t.redemption_id
                    or t.state not in ACTIVE_TRANSFER or t.expires_at <= now()):
                raise Problem("TRANSFER_INVALID", "Upload authorization expired", 403)
            a = s.get(Artifact, t.artifact_id)
            if a.availability != "pending" or a.expires_at <= now() or a.job_id:
                raise Problem("UPLOAD_INVALID", "Upload no longer available", 409)
            info = data["media_info"]
            if (not info.get("has_audio") or not 0 < info.get("duration", 0) <= 30
                    or not 0 < info.get("width", 0) <= 1920 or not 0 < info.get("height", 0) <= 1920
                    or info["width"] * info["height"] > 1920 * 1080):
                raise Problem("INPUT_INVALID", "仅支持带音频、30 秒以内、1080p 以内的视频")
            a.media_info, a.availability, a.localized = info, "available", True
            t.state = "completed"
            return artifact_json(a)

    def maintenance(self):
        delete_inputs = []
        with self.db.write() as s:
            for a in s.scalars(select(Attempt).where(Attempt.released_at.is_(None), Attempt.lease_until < now())):
                j = s.scalar(select(Job).where(Job.id == a.job_id))
                if j.status != "recovery_required":
                    j.status, j.phase = "recovery_required", "recovering"
                    self.event(s, j, "job.recovery_required")
            for t in s.scalars(select(Transfer).where(Transfer.state.in_(ACTIVE_TRANSFER), or_(
                Transfer.expires_at < now(), Transfer.last_activity < now() - 90
            ))):
                t.state = "expired"
            for a in s.scalars(select(Artifact).where(Artifact.expires_at < now(), Artifact.availability.in_(["pending", "available"]))):
                if a.kind in {"input", "video_input"}:
                    j = s.scalar(select(Job).where(Job.id == a.job_id)) if a.job_id else None
                    if j and j.status not in TERMINAL:
                        continue
                    a.availability, a.reserved, a.size = "expired", 0, 0
                    delete_inputs.append(a.id)
                else:
                    # Existing transfers receive at most a two-hour grace; no new tickets.
                    live = s.scalar(select(Transfer.id).where(Transfer.artifact_id == a.id,
                        Transfer.state.in_(ACTIVE_TRANSFER), Transfer.last_activity > now() - 90))
                    if not live or a.expires_at + 7200 < now():
                        a.availability = "expired"
        return delete_inputs
