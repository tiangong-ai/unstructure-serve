"""Cluster-only ASGI factory. Never mounts the local scheduler, Celery fallback or sync routes."""

import hmac
import json
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
from redis import RedisError

from src.routers import mineru_task_router, mineru_with_images_task_router, two_stage_router
from src.services.job_submission import request_backend
from .queue import Conflict, Full, Unavailable
from .dispatch import Expired, Dispatcher


def validate_key(key):
    if key is not None and (not 1 <= len(key) <= 200 or any(not 33 <= ord(x) <= 126 for x in key)):
        raise HTTPException(422, "Invalid Idempotency-Key")
    return key


class Client:
    def __init__(self, queue, nodes, policy):
        self.q, self.nodes, self.policy = queue, nodes, policy
        self.name = policy["name"]

    def submit(self, upload, mode, options, key):
        if mode not in self.policy["modes"] or (
            options["priority"] == "urgent" and not self.policy["urgent"]
        ):
            raise HTTPException(403, "Disallowed workflow or priority")
        if self.policy.get("require_urgent") and options["priority"] != "urgent":
            raise HTTPException(403, "Urgent priority required")
        validate_key(key)
        if self.policy.get("require_key", True) and not key:
            raise HTTPException(422, "Idempotency-Key required")
        if upload.size is None or upload.size > self.policy["max_bytes"]:
            raise HTTPException(413, "Upload exceeds configured limit")
        name = Path(upload.filename).name
        if not name or name in {".", ".."} or "\x00" in name or "\\" in name:
            raise HTTPException(422, "Invalid filename")
        try:
            row = self.q.submit(self.name, mode, key, upload, name, options, self.policy["window"])
        except RedisError:
            detail = {"publication": "uncertain"}
            if key:
                detail["receipt"] = f"/receipts/{mode}"
            raise HTTPException(503, detail) from None
        if row["state"] == "EXPIRED":
            raise HTTPException(410, "Expired")
        return {"task_id": str(row["id"]), "state": "PENDING"}

    def job(self, task_id):
        try:
            job = self.q.get(task_id, self.name)
        except ValueError:
            job = None
        if not job:
            raise HTTPException(404, "Unknown task")
        return job

    def status(self, task_id):
        job = self.job(task_id)
        return dict(
            task_id=job["id"],
            publication="published",
            **{
                k: job[k]
                for k in ("state", "generation", "stage", "handoff", "progress", "error")
                if k in job
            },
        )

    def payload(self, task_id):
        status = self.status(task_id)
        if status["state"] == "SUCCESS":
            reply = self.nodes.result(self.job(task_id))
            try:
                status["result"] = json.loads(reply.read())
            finally:
                reply.close()
        return status


def create_app(queue, nodes, clients):
    if not clients or any(
        len(token) < 24 or not token.isascii() or not token.isprintable() or " " in token
        for token in clients
    ):
        raise ValueError("Dedicated API credentials required")
    for policy in clients.values():
        if (
            not policy.get("name")
            or not policy.get("modes")
            or not set(policy["modes"]) <= {"parse", "images", "two-stage"}
            or min(policy["max_bytes"], policy["window"]) < 1
            or any(
                type(policy.get(flag, False)) is not bool
                for flag in ("urgent", "require_key", "require_urgent", "monitor", "resume")
            )
            or "urgent" not in policy
            or (policy.get("require_urgent") and not policy["urgent"])
        ):
            raise ValueError("Invalid API policy")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    bearer = HTTPBearer(auto_error=False)

    # Authenticate before FastAPI parses or spools multipart files.
    @app.middleware("http")
    async def bind(request, call_next):
        auth = await bearer(request)
        if auth and auth.credentials.isascii():
            for token, policy in clients.items():
                if hmac.compare_digest(auth.credentials, token):
                    if request.method == "POST" and request.url.path.endswith("/task"):
                        length = request.headers.get("content-length", "")
                        if not length.isascii() or not length.isdigit() or len(length) > 18:
                            return JSONResponse(
                                {"detail": "Content-Length required"}, status_code=411
                            )
                        if int(length) > policy["max_bytes"] + 1024 * 1024:
                            return JSONResponse({"detail": "Request too large"}, status_code=413)
                    ctx = request_backend.set(Client(queue, nodes, policy))
                    try:
                        return await call_next(request)
                    finally:
                        request_backend.reset(ctx)
        return JSONResponse({"detail": "Invalid credentials"}, status_code=401)

    async def unavailable(request: Request, exc: Exception):
        return JSONResponse({"detail": type(exc).__name__}, status_code=503)

    for exc in (RedisError, httpx.HTTPError, Unavailable, OSError):
        app.add_exception_handler(exc, unavailable)

    @app.exception_handler(Expired)
    async def expired(request, exc):
        return JSONResponse({"detail": "Expired"}, status_code=410)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": "Conflicting operation"}, status_code=409)

    @app.exception_handler(Full)
    async def full(request, exc):
        return JSONResponse(
            {"detail": "Window full"}, status_code=429, headers={"Retry-After": "2"}
        )

    # Use exactly the local multipart/query parsing and historical result serializers.
    for path, module, function in (
        ("mineru", mineru_task_router, "mineru_task"),
        ("mineru_with_images", mineru_with_images_task_router, "mineru_with_images_task"),
        ("two_stage", two_stage_router, "two_stage_task"),
    ):
        app.add_api_route(f"/{path}/task", getattr(module, function), methods=["POST"])
        app.add_api_route(
            f"/{path}/task/{{task_id}}", getattr(module, function + "_status"), methods=["GET"]
        )

    @app.get("/tasks/{task_id}/status")
    def status(task_id: UUID):
        return request_backend.get().status(task_id)

    @app.get("/tasks/{task_id}/result")
    def result(task_id: UUID):
        job = request_backend.get().job(task_id)
        if job["state"] == "EXPIRED":
            raise HTTPException(410, "Expired")
        if job["state"] != "SUCCESS":
            raise HTTPException(409, "Task is not complete")
        reply = nodes.result(job)

        async def send():
            from starlette.concurrency import iterate_in_threadpool
            from anyio import CancelScope, to_thread

            try:
                async for chunk in iterate_in_threadpool(reply.iter_bytes()):
                    yield chunk
            finally:
                with CancelScope(shield=True):
                    await to_thread.run_sync(reply.close)

        return StreamingResponse(
            send(),
            media_type="application/json",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="{task_id}.json"',
            },
        )

    @app.get("/receipts/{mode}")
    def receipt(mode: str, idempotency_key: str = Header()):
        caller = request_backend.get().name
        jid = queue.db.get(queue.receipt(caller, mode, validate_key(idempotency_key)))
        if not jid:
            raise HTTPException(404, "Unknown submission")
        return status(jid)

    @app.post("/tasks/{task_id}/resume")
    def resume(
        task_id: UUID, idempotency_key: str | None = Header(None), generation: int | None = None
    ):
        client = request_backend.get()
        if not client.policy.get("resume", False):
            raise HTTPException(403, "Resume not authorized")
        row = queue.resume(
            client.job(task_id), generation, validate_key(idempotency_key), client.policy["window"]
        )
        return {"task_id": str(task_id), "generation": row["generation"], "state": row["state"]}

    @app.get("/health")
    def health():
        return {"status": "healthy"}

    @app.get("/ready")
    def ready():
        available = Dispatcher(queue, nodes).healthy()
        policy = request_backend.get().policy
        ok = bool(
            queue.db.exists(queue.prefix + "dispatch")
            and any(
                (cfg["normal"] and not policy.get("require_urgent"))
                or (policy["urgent"] and cfg.get("urgent", cfg["slots"]))
                for cfg in available.values()
            )
        )
        return JSONResponse(
            {"status": "ready" if ok else "not_ready", "parse": ok, "images": ok},
            status_code=200 if ok else 503,
        )

    @app.get("/two_stage/queue_status")
    def queues():
        if not request_backend.get().policy.get("monitor", False):
            raise HTTPException(403, "Monitor not authorized")
        with queue.db.pipeline() as p:
            urgent, normal, owners = (
                p.zcard(queue.prefix + "urgent")
                .zcard(queue.prefix + "normal")
                .hvals(queue.prefix + "active")
                .execute()
            )
        return dict(
            broker="redis",
            shared_parse=dict(queue="parse", urgent=urgent, normal=normal, leased=len(owners)),
            queues={"parse": urgent + normal},
            unacked={"parse": len(owners)},
            nodes={name: owners.count(name) for name in nodes.nodes},
        )

    return app
