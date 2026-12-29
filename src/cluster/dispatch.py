"""Forward an entire document to one existing HTTP/Celery node. Never move checkpoints."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import logging
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from redis import RedisError

from .queue import Conflict, Unavailable, digest

PATHS = {"parse": "mineru", "images": "mineru_with_images", "two-stage": "two_stage"}
log = logging.getLogger(__name__)


class Nodes:
    def __init__(self, config):
        self.nodes = config["nodes"]
        addresses = set()
        if not self.nodes:
            raise ValueError("No nodes")
        self.http = {}
        for name, node in self.nodes.items():
            url = urlsplit(node["url"])
            if (
                not name
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
                or url.scheme not in ("http", "https")
                or url.path not in ("", "/")
                or not node["token"]
                or type(node["slots"]) is not int
                or type(node["normal"]) is not int
                or node["slots"] < 1
                or not 0 <= node["normal"] <= node["slots"]
                or (
                    "urgent" in node
                    and (
                        type(node["urgent"]) is not int
                        or node["urgent"] < 0
                        or node["normal"] + node["urgent"] != node["slots"]
                    )
                )
                or url.netloc.lower() in addresses
            ):
                raise ValueError("Invalid node")
            addresses.add(url.netloc.lower())
            self.http[name] = httpx.Client(
                base_url=node["url"],
                trust_env=False,
                headers={"Authorization": "Bearer " + node["token"]},
                timeout=60,
            )
        self.outage = int(config.get("outage", 180))
        self.failover = config.get("failover", True)
        if type(self.failover) is not bool:
            raise ValueError("Invalid failover setting")
        self.deadline = int(config.get("deadline", 7200))
        if min(self.outage, self.deadline) < 1:
            raise ValueError("Invalid time limits")

    def close(self):
        for client in self.http.values():
            client.close()

    def client(self, job):
        name = job["node"]
        if name not in self.nodes or digest(self.nodes[name]["url"]) != job["endpoint"]:
            raise Unavailable
        return self.http[name]

    def result(self, job):
        c = self.client(job)
        r = c.send(c.build_request("GET", f"/tasks/{job['remote']}/result"), stream=True)
        if r.status_code != 200:
            r.close()
            if r.status_code == 410:
                raise Expired
            raise Unavailable
        return r


class Expired(Exception):
    pass


def upload(client, queue, job):
    folder = queue.root / job["id"]
    meta = json.loads((folder / "meta").read_bytes())
    if digest(meta) != job["fingerprint"]:
        raise ValueError("Metadata mismatch")
    opts = meta["options"]
    fields = {"tier": opts["backend"], "priority": job["priority"]}
    for k in ("vision_provider", "vision_model", "prompt"):
        if opts.get(k) is not None:
            fields[k.removeprefix("vision_")] = opts[k]
    query = {k: str(opts[k]).lower() for k in ("chunk_type", "return_txt")}
    if job["mode"] == "two-stage":
        fields.update(query)
        query = {}
    key = f"cluster-{job['id']}-{job['generation']}"
    with (folder / "source").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != meta["sha"]:
            raise ValueError("Input mismatch")
        f.seek(0)
        r = client.post(
            "/" + PATHS[job["mode"]] + "/task",
            params=query,
            files={"file": (meta["name"], f, "application/octet-stream")},
            data=fields,
            headers={"Idempotency-Key": key},
        )
    r.raise_for_status()
    return str(UUID(r.json()["task_id"]))


class Dispatcher:
    def __init__(self, queue, nodes):
        self.q = queue
        self.nodes = nodes

    def probe(self, name):
        key = self.q.prefix + "ready:" + name
        try:
            r = self.nodes.http[name].get("/ready", timeout=5)
            if r.status_code == 200 and r.json().get("status") == "ready":
                self.q.db.set(key, "1", ex=20)
                return
        except (httpx.HTTPError, ValueError):
            pass
        self.q.db.delete(key)

    def healthy(self):
        return {
            name: cfg
            for name, cfg in self.nodes.nodes.items()
            if not cfg.get("drain", False) and self.q.db.exists(self.q.prefix + "ready:" + name)
        }

    def advance(self, job):
        q = self.q
        node = job["node"]
        if time.time() - job["assigned"] > self.nodes.deadline:
            return q.update(job, state="FAILURE", stage="failed", error="Deadline")
        try:
            client = self.nodes.client(job)
            if not job.get("remote"):
                remote = upload(client, q, job)
                return q.update(job, remote=remote, state="PENDING", stage="queued", offline=None)
            r = client.get(f"/tasks/{job['remote']}/status", timeout=5)
            r.raise_for_status()
            body = r.json()
            if body["task_id"] != job["remote"] or body["state"] not in (
                "PENDING",
                "STARTED",
                "SUCCESS",
                "FAILURE",
                "EXPIRED",
            ):
                raise ValueError("Upstream status")
            fields = {k: body[k] for k in ("state", "stage", "progress", "handoff") if k in body}
            if body["state"] == "FAILURE":
                if body.get("error_kind") == "InvalidInput":
                    fields["error"] = "InvalidInput"
                else:
                    self.probe(node)
                    if (
                        self.nodes.failover
                        and job["generation"] == 0
                        and any(
                            name != node and cfg.get(job["priority"], cfg["slots"])
                            for name, cfg in self.healthy().items()
                        )
                    ):
                        return q.retry(job, window=0, avoid=node)
                    fields["error"] = "NodeFailure"
            if job.get("offline") or any(job.get(k) != v for k, v in fields.items()):
                return q.update(job, offline=None, **fields)
            return job
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 409, 413, 415, 422):
                return q.update(job, state="FAILURE", stage="failed", error="NodeRejected")
            if exc.response.status_code == 410:
                return q.update(job, state="EXPIRED", stage="expired")
        except (httpx.HTTPError, Unavailable):
            pass
        except (ValueError, KeyError, TypeError, OSError):
            return q.update(job, state="FAILURE", stage="failed", error="InvalidInputOrResponse")
        # A lost reply can mean the node accepted the task. Retry only the same
        # endpoint and key until the outage limit. A new generation fences late replies.
        q.db.delete(q.prefix + "ready:" + node)
        if job.get("offline") is None:
            return q.update(job, offline=time.time())
        if time.time() - job["offline"] >= self.nodes.outage:
            if (
                self.nodes.failover
                and job["generation"] == 0
                and any(
                    name != node and cfg.get(job["priority"], cfg["slots"])
                    for name, cfg in self.healthy().items()
                )
            ):
                return q.retry(job, window=0, avoid=node)
            return q.update(job, state="FAILURE", stage="failed", error="NodeUnavailable")
        return job

    def run(self, stop):
        with (self.q.root / ".dispatch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._serve(stop)

    def _serve(self, stop):
        q = self.q
        pending = {}
        next_poll = {}
        probe_at = gc_at = heartbeat_at = 0
        with ThreadPoolExecutor(
            max_workers=min(64, 4 + sum(n["slots"] for n in self.nodes.nodes.values()))
        ) as pool:
            while not stop.is_set():
                now = time.monotonic()
                tick = 0.15
                try:
                    for key, future in list(pending.items()):
                        if future.done():
                            del pending[key]
                            try:
                                result = future.result()
                            except Exception as exc:
                                log.warning(
                                    "Gateway operation interrupted (%s)", type(exc).__name__
                                )
                                result = None
                            # Faster completion detection only for acknowledged, online jobs.
                            online = result and result.get("remote") and not result.get("offline")
                            next_poll[key] = now + (0.2 if online else 0.5)
                    if now >= probe_at:
                        for name in self.nodes.nodes:
                            pending[("probe", name)] = pool.submit(self.probe, name)
                        probe_at = now + 8
                    if now >= gc_at:
                        if "gc" not in pending:
                            pending["gc"] = pool.submit(q.collect)
                        gc_at = now + 30
                    active, waiting = q.dispatch_work()
                    if active or waiting:
                        tick = 0.05
                    next_poll = {key: v for key, v in next_poll.items() if key in active}
                    for jid in active:
                        if jid not in pending and now >= next_poll.get(jid, 0):
                            pending[jid] = pool.submit(self.advance, q.get(jid))
                    nodes = self.healthy() if waiting else {}
                    while nodes and not stop.is_set() and (job := q.claim(nodes)):
                        pending[job["id"]] = pool.submit(self.advance, job)
                    if now >= heartbeat_at:
                        q.db.set(q.prefix + "dispatch", "1", ex=5)
                        heartbeat_at = now + 1
                except (RedisError, Conflict):
                    log.warning("Scheduler unavailable, retrying")
                    stop.wait(1)
                stop.wait(tick)
