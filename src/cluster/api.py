"""Cluster-only ASGI factory. Never mounts the local scheduler, Celery fallback or sync routes."""

from contextlib import contextmanager
import hmac
import json
from pathlib import Path
import tempfile
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
import psycopg

from src.routers import mineru_task_router, mineru_with_images_task_router, two_stage_router
from src.services.job_submission import request_backend
from src.utils.upload_io import persist_upload
from .ledger import Conflict, Full, Unavailable, hashed
from .storage import IntegrityError


def validate_key(key):
    if key is not None and (not 1 <= len(key) <= 200 or any(not 33 <= ord(x) <= 126 for x in key)):
        raise HTTPException(422, "Invalid Idempotency-Key")
    return key


class Client:
    def __init__(self, queue, storage, policy):
        self.q, self.storage, self.policy = queue, storage, policy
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
        jid = uuid4()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / name
            persist_upload(upload, path)
            source = self.storage.put(path, "input")
        source["filename"] = name
        try:
            row = self.q.submit(self.name, mode, key, options, source, self.policy["window"], jid)
        except psycopg.Error:
            # Under concurrent keyed submission another API can win. Only that
            # receipt is authoritative. Never return a speculative UUID for it.
            detail = {"publication": "uncertain"}
            if key:
                detail["receipt"] = f"/receipts/{mode}"
            else:
                detail["task_id"] = str(jid)
            raise HTTPException(503, detail) from None
        if row["state"] == "EXPIRED":
            raise HTTPException(410, "Expired")
        return {"task_id": str(row["id"]), "state": "PENDING"}

    def status(self, task_id):
        try:
            uid = UUID(str(task_id))
        except ValueError:
            raise HTTPException(404, "Unknown task") from None
        row = self.q.status(self.name, uid)
        if not row:
            raise HTTPException(404, "Unknown task")
        result = dict(
            task_id=str(uid),
            state=row["state"],
            stage=row["stage"],
            generation=row["generation"],
            publication="published",
        )
        if row["parsed"] and row["state"] != "PENDING":
            result["handoff"] = "published"
            result["progress"] = dict(images_total=row["images"], images_completed=row["completed"])
        if row["error"]:
            result["error"] = row["error"]
        return result

    @contextmanager
    def snapshot(self, job):
        # Protect the S3 read against GC. Once verified, an open private fd
        # owns the bytes for the entire response, even if the client stalls.
        reader = uuid4()
        with self.q.db() as c:
            row = c.execute(
                "SELECT result,state FROM jobs WHERE id=%s AND caller=%s FOR SHARE",
                (job, self.name),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Unknown task")
            if row["state"] == "EXPIRED":
                raise HTTPException(410, "Expired")
            if row["state"] != "SUCCESS":
                raise HTTPException(409, "Not ready")
            c.execute("INSERT INTO readers VALUES(%s,%s,now()+interval '1 hour')", (reader, job))
        try:
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "result"
                self.storage.fetch(row["result"], path)
                yield path
        finally:
            with self.q.db() as c:
                c.execute("DELETE FROM readers WHERE id=%s", (reader,))

    def payload(self, task_id):
        result = self.status(task_id)
        if result["state"] == "EXPIRED":
            raise HTTPException(410, "Expired")
        if result["state"] == "SUCCESS":
            with self.snapshot(UUID(task_id)) as path:
                result["result"] = json.loads(path.read_bytes())
        return result


def create_app(queue, storage, clients):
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
                    ctx = request_backend.set(Client(queue, storage, policy))
                    try:
                        return await call_next(request)
                    finally:
                        request_backend.reset(ctx)
        return JSONResponse({"detail": "Invalid credentials"}, status_code=401)

    async def unavailable(request: Request, exc: Exception):
        return JSONResponse({"detail": type(exc).__name__}, status_code=503)

    for exc in (BotoCoreError, ClientError, psycopg.Error, Unavailable):
        app.add_exception_handler(exc, unavailable)

    @app.exception_handler(IntegrityError)
    async def damaged(request, exc):
        return JSONResponse({"detail": "Integrity verification failed"}, status_code=500)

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
        with request_backend.get().snapshot(task_id) as path:
            stream = path.open("rb")

        async def send():
            from starlette.concurrency import run_in_threadpool

            try:
                while data := await run_in_threadpool(stream.read, 1024 * 1024):
                    yield data
            finally:
                stream.close()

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
        with queue.db() as c:
            row = c.execute(
                "SELECT id FROM jobs WHERE caller=%s AND mode=%s AND key_hash=%s",
                (request_backend.get().name, mode, hashed(validate_key(idempotency_key))),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Unknown submission")
        return status(row["id"])

    @app.post("/tasks/{task_id}/resume")
    def resume(
        task_id: UUID, idempotency_key: str | None = Header(None), generation: int | None = None
    ):
        client = request_backend.get()
        if not client.policy.get("resume", False):
            raise HTTPException(403, "Resume not authorized")
        row = queue.resume(
            client.name, task_id, validate_key(idempotency_key), generation, client.policy["window"]
        )
        if not row:
            raise HTTPException(404, "Unknown task")
        return {"task_id": str(task_id), "generation": row["generation"], "state": "PENDING"}

    @app.get("/health")
    def health():
        return {"status": "healthy"}

    @app.get("/ready")
    def ready():
        storage.client.head_bucket(Bucket=storage.bucket)
        policy = request_backend.get().policy
        with queue.db() as c:
            capabilities = queue.capabilities(c, 0 if policy["urgent"] else 9)
        ok = capabilities["parse" if "parse" in policy["modes"] else "images"]
        return JSONResponse(
            {"status": "ready" if ok else "not_ready", **capabilities},
            status_code=200 if ok else 503,
        )

    @app.get("/two_stage/queue_status")
    def queues():
        if not request_backend.get().policy.get("monitor", False):
            raise HTTPException(403, "Monitor not authorized")
        with queue.db() as c:
            rows = c.execute(
                """SELECT role,count(*) FILTER (WHERE session IS NULL AND due<=now() AND priority=0) urgent,
                count(*) FILTER (WHERE session IS NULL AND due<=now() AND priority=9) normal,
                count(session) leased FROM work WHERE job IN (SELECT id FROM jobs WHERE profile=%s)
                GROUP BY role""",
                (queue.profile,),
            ).fetchall()
        stages = {r: dict(urgent=0, normal=0, leased=0) for r in ["parse", "vision", "merge"]}
        for row in rows:
            stages[row.pop("role")] = row
        return dict(
            broker="postgresql",
            shared_parse={"queue": "parse", **stages["parse"]},
            queues={k: v["urgent"] + v["normal"] for k, v in stages.items()},
            unacked={k: v["leased"] for k, v in stages.items()},
        )

    return app
