"""Redis holds scheduling metadata only. A single gateway owns the private input spool."""

import hashlib
import json
import os
from collections import Counter
from pathlib import Path
import re
import shutil
import time
from uuid import UUID, uuid4

from redis import Redis, RedisError

from src.utils.upload_io import persist_upload


class Conflict(Exception):
    pass


class Full(Exception):
    pass


class Unavailable(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Queue:
    def __init__(self, config):
        namespace = config["namespace"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", namespace):
            raise ValueError("Invalid namespace")
        self.prefix = "parse:" + namespace + ":"
        self.db = Redis.from_url(
            config["redis_url"], decode_responses=True, socket_timeout=3, socket_connect_timeout=2
        )
        self.root = Path(config["spool"]).resolve() / namespace
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise ValueError("Private spool required")
        self.retention = int(config.get("retention", 86400))
        if self.retention < 1:
            raise ValueError("Invalid retention")

    def key(self, jid):
        return self.prefix + "job:" + str(UUID(str(jid)))

    def receipt(self, caller, mode, key):
        return self.prefix + "receipt:" + digest([caller, mode, key])

    def get(self, jid, caller=None):
        raw = self.db.get(self.key(jid))
        if raw:
            job = json.loads(raw)
            if caller is None or caller == job["caller"]:
                return job
        return None

    def submit(self, caller, mode, key, upload, name, options, window):
        jid = str(uuid4())
        folder = self.root / jid
        folder.mkdir(mode=0o700)
        try:
            path = folder / "source"
            persist_upload(upload, path)
            with path.open("rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
                os.fsync(f.fileno())
            meta = dict(name=name, options=options, sha=sha)
            with (folder / "meta").open("w") as f:
                json.dump(meta, f)
                f.flush()
                os.fsync(f.fileno())
            sync_dir(folder)
            sync_dir(self.root)
            job = dict(
                id=jid,
                caller=caller,
                mode=mode,
                priority=options["priority"],
                fingerprint=digest(meta),
                generation=0,
                state="PENDING",
                stage="queued",
            )
            receipt = self.receipt(caller, mode, key) if key else None
            if receipt:
                job["receipt"] = receipt
            row = self._enqueue(job, window)
        except RedisError:
            # A lost EXEC reply may follow a durable commit. Only acknowledge
            # this exact submission. Keep the input on an ambiguous outcome.
            if not receipt or self.db.get(receipt) != jid:
                raise
            row = self.get(jid, caller)
            if not row or row["fingerprint"] != job["fingerprint"]:
                raise
        except BaseException:
            shutil.rmtree(folder)
            raise
        if row["id"] != jid:
            shutil.rmtree(folder)
        return row

    def _enqueue(self, job, window, previous=None):
        jid = job["id"]
        ref = self.key(jid)
        caller = self.prefix + "window:" + job["caller"]
        receipt = job.get("receipt")
        waiting = self.prefix + job["priority"]
        seq = self.db.incr(self.prefix + "sequence")

        def add(p):
            if previous:
                current = json.loads(p.get(ref) or "null")
                if current != previous:
                    raise Conflict
            elif receipt and (old := p.get(receipt)):
                row = self.get(old)
                if not row:
                    raise Unavailable
                if row["fingerprint"] != job["fingerprint"]:
                    raise Conflict
                p.multi()
                return row
            if not p.sismember(caller, jid) and p.scard(caller) >= window:
                raise Full
            p.multi()
            if previous:
                p.hdel(self.prefix + "active", jid)
            p.set(ref, json.dumps(job))
            if receipt:
                p.set(receipt, jid)
            p.sadd(caller, jid)
            p.zrem(self.prefix + "terminal", jid)
            p.zadd(waiting, {jid: seq})
            return job

        keys = [ref, caller] + ([receipt] if receipt else [])
        return self.db.transaction(add, *keys, value_from_callable=True)

    def retry(self, job, window, **extra):
        new = {
            k: job[k]
            for k in ("id", "caller", "mode", "priority", "fingerprint", "receipt")
            if k in job
        }
        new.update(generation=job["generation"] + 1, state="PENDING", stage="queued", **extra)
        return self._enqueue(new, window, previous=job)

    def resume(self, job, generation, key, window):
        if not key or generation is None:
            raise Conflict
        ticket = digest([generation, key])
        if job.get("resume") == ticket:
            return job
        if job["state"] != "FAILURE" or job["generation"] != generation:
            raise Conflict
        return self.retry(job, window, resume=ticket)

    def dispatch_work(self):
        # Only a hint for this tick. claim() still arbitrates priority and capacity.
        with self.db.pipeline(transaction=False) as p:
            p.hkeys(self.prefix + "active")
            p.exists(self.prefix + "urgent", self.prefix + "normal")
            active, waiting = p.execute()
        return active, bool(waiting)

    def claim(self, nodes):
        # Watch the queues and reservations together. No HTTP while holding a transaction.
        queues = [self.prefix + p for p in ("urgent", "normal")]
        active = self.prefix + "active"

        def reserve(p):
            owners = p.hgetall(active)
            totals = Counter(owners.values())
            # Read priorities from the original jobs so live reservations survive
            # upgrades, without a second set of counters to migrate or reconcile.
            counts = Counter()
            if owners and any("urgent" in cfg for cfg in nodes.values()):
                jobs = p.mget([self.key(jid) for jid in owners])
                for name, raw in zip(owners.values(), jobs):
                    if raw is None:
                        raise Conflict
                    counts[name, json.loads(raw)["priority"]] += 1
            for priority, waiting in zip(("urgent", "normal"), queues):
                head = p.zrange(waiting, 0, 0)
                if not head:
                    continue
                jid = head[0]
                row = self.get(jid)
                choices = []
                for name, node in nodes.items():
                    if "urgent" in node:
                        used, limit = counts[name, priority], node[priority]
                        weight = limit
                    else:
                        used = totals[name]
                        limit = node["slots"] if priority == "urgent" else node["normal"]
                        weight = node["slots"]
                    if used < limit:
                        choices.append((name == row.get("avoid"), used / weight, -weight, name))
                if not choices:
                    continue
                name = min(choices)[-1]
                row.update(
                    node=name,
                    endpoint=digest(nodes[name]["url"]),
                    stage="sending",
                    assigned=time.time(),
                )
                p.multi()
                p.zrem(waiting, jid)
                p.hset(active, jid, name)
                p.set(self.key(jid), json.dumps(row))
                return row
            p.multi()
            return None

        return self.db.transaction(reserve, active, *queues, value_from_callable=True)

    def update(self, job, **changes):
        row = dict(job, **changes)
        jid = row["id"]
        key = self.key(jid)

        def save(p):
            if json.loads(p.get(key) or "null") != job:
                raise Conflict
            p.multi()
            p.set(key, json.dumps(row))
            if row["state"] in ("SUCCESS", "FAILURE", "EXPIRED"):
                p.hdel(self.prefix + "active", jid)
                p.srem(self.prefix + "window:" + row["caller"], jid)
                p.zadd(self.prefix + "terminal", {jid: time.time()})

        self.db.transaction(save, key)
        return row

    def collect(self):
        # Retain small tombstones so an expired idempotency key never repeats work.
        done = self.prefix + "terminal"
        for jid in self.db.zrangebyscore(done, 0, time.time() - self.retention, start=0, num=100):
            key = self.key(jid)

            def expire(p):
                row = json.loads(p.get(key))
                stamp = p.zscore(done, jid)
                p.multi()
                if stamp is None or stamp > time.time() - self.retention:
                    return False
                p.set(key, json.dumps(dict(row, state="EXPIRED", stage="expired")))
                return True

            if self.db.transaction(expire, key, done, value_from_callable=True):
                folder = self.root / jid
                if folder.exists():
                    shutil.rmtree(folder)
                self.db.zrem(done, jid)
