"""One database transaction per transition. No inference or publication under a row lock."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .storage import Objects


class Conflict(Exception):
    pass


class LostLease(Exception):
    pass


class Full(Exception):
    pass


class Unavailable(Exception):
    pass


def lock_caller(c, caller):
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("parse:" + caller,))


def check_window(c, caller, window):
    if (
        c.execute(
            """SELECT count(*) AS n FROM jobs WHERE caller=%s
        AND state IN ('PENDING','STARTED')""",
            (caller,),
        ).fetchone()["n"]
        >= window
    ):
        raise Full


def hashed(value):
    return hashlib.sha256(value.encode()).hexdigest()


def event(c, j, action, item=None):
    w = item or {}
    c.execute(
        """INSERT INTO events(job,generation,action,item,epoch,node)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (j["id"], j["generation"], action, w.get("id"), w.get("epoch"), w.get("node")),
    )


def enqueue(c, j, role, seq=0):
    c.execute(
        """INSERT INTO work(job,generation,priority,role,seq)
          VALUES (%s,%s,%s,%s,%s)""",
        (j["id"], j["generation"], j["priority"], role, seq),
    )


def lock_job(c, job, caller):
    return c.execute(
        "SELECT * FROM jobs WHERE id=%s AND caller=%s FOR UPDATE", (job, caller)
    ).fetchone()


class Ledger:
    def __init__(
        self,
        dsn,
        profile,
        lease=60,
        vision_limit=4,
        wave=32,
        ordinary=3,
        merge_limit=4,
        stage_timeout=3600,
    ):
        if (
            not dsn
            or not profile
            or min(lease, vision_limit, wave, ordinary, merge_limit, stage_timeout) < 1
        ):
            raise ValueError("Invalid cluster settings")
        self.merge_limit, self.stage_timeout = merge_limit, stage_timeout
        self.dsn, self.profile, self.lease = dsn, profile, lease
        self.vision_limit, self.wave, self.ordinary = vision_limit, wave, ordinary

    @contextmanager
    def db(self):
        with psycopg.connect(
            self.dsn,
            row_factory=dict_row,
            connect_timeout=5,
            options="-c search_path=parse_cluster,pg_catalog -c lock_timeout=3000 -c statement_timeout=15000",
        ) as c:
            yield c

    def init(self):
        with self.db() as c:
            c.execute(Path(__file__).with_name("schema.sql").read_text())

    def configure(self, name, slots, normal, urgent, drain):
        with self.db() as c:
            c.execute(
                """INSERT INTO nodes VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT(name) DO UPDATE SET slots=excluded.slots,
                normal_limit=excluded.normal_limit,urgent_limit=excluded.urgent_limit,
                draining=excluded.draining""",
                (name, slots, normal, urgent, drain),
            )

    def register(self, node, roles):
        session = uuid4()
        with self.db() as c:
            c.execute(
                "INSERT INTO workers(session,node,roles,profile) VALUES (%s,%s,%s,%s)",
                (session, node, list(roles), self.profile),
            )
        return session

    def capabilities(self, c, priority=None):
        roles = {
            r["role"]
            for r in c.execute(
                """SELECT DISTINCT role
            FROM workers w JOIN nodes n ON w.node=n.name CROSS JOIN LATERAL unnest(roles) AS role
            WHERE NOT n.draining AND profile=%s AND seen>clock_timestamp()-interval '30 seconds'
            AND (role!='parse' OR (n.slots>0 AND CASE %s::int WHEN 0 THEN n.urgent_limit
                  WHEN 9 THEN n.normal_limit ELSE greatest(n.normal_limit,n.urgent_limit) END>0))""",
                (self.profile, priority),
            )
        }
        ordinary = {"parse", "merge"} <= roles
        return {"parse": ordinary, "images": ordinary and "vision" in roles}

    def admit(self, c, caller, window, mode, priority):
        check_window(c, caller, window)
        if not self.capabilities(c, priority)["parse" if mode == "parse" else "images"]:
            raise Unavailable

    def submit(self, caller, mode, key, options, source, window, job):
        identity = dict(
            mode=mode, filename=source["filename"], sha256=source["sha256"], options=options
        )
        fingerprint = hashed(json.dumps(identity, sort_keys=True, ensure_ascii=False))
        with self.db() as c:
            # Serialize only this caller's admission decision, including duplicate keys.
            lock_caller(c, caller)
            if key:
                old = c.execute(
                    """SELECT id,state,fingerprint FROM jobs
                    WHERE caller=%s AND mode=%s AND key_hash=%s""",
                    (caller, mode, hashed(key)),
                ).fetchone()
                if old:
                    if old["fingerprint"] != fingerprint:
                        raise Conflict
                    return old
            self.admit(c, caller, window, mode, 0 if options["priority"] == "urgent" else 9)
            j = c.execute(
                """INSERT INTO jobs(id,caller,mode,key_hash,fingerprint,options,
                priority,source,profile) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    job,
                    caller,
                    mode,
                    hashed(key) if key else None,
                    fingerprint,
                    Jsonb(options),
                    0 if options["priority"] == "urgent" else 9,
                    Jsonb(source),
                    self.profile,
                ),
            ).fetchone()
            Objects.attach(c, j["id"], [source])
            enqueue(c, j, "parse")
            event(c, j, "submitted")
            return j

    def status(self, caller, job):
        with self.db() as c:
            return c.execute(
                """SELECT id,generation,state,stage,error,images,manifest IS NOT NULL AS parsed,
                (SELECT count(*) FROM pictures WHERE job=j.id) AS completed
                FROM jobs j WHERE id=%s AND caller=%s""",
                (job, caller),
            ).fetchone()

    def resume(self, caller, job, key, expected, window):
        with self.db() as c:
            lock_caller(c, caller)
            j = lock_job(c, job, caller)
            if not j:
                return None
            if key:
                old = c.execute(
                    "SELECT generation FROM resumes WHERE job=%s AND request_hash=%s",
                    (job, hashed(key)),
                ).fetchone()
                if old:
                    if expected is not None and expected + 1 != old["generation"]:
                        raise Conflict
                    return old
            if (
                j["profile"] != self.profile
                or j["state"] != "FAILURE"
                or (expected is not None and expected != j["generation"])
            ):
                raise Conflict
            self.admit(c, caller, window, j["mode"], j["priority"])
            j = c.execute(
                """UPDATE jobs SET generation=generation+1,state='PENDING',
                    stage='queued',error=NULL,finished=NULL WHERE id=%s RETURNING *""",
                (job,),
            ).fetchone()
            if key:
                c.execute(
                    "INSERT INTO resumes VALUES(%s,%s,%s)", (job, hashed(key), j["generation"])
                )
            enqueue(c, j, "parse")
            event(c, j, "resume")
            return j

    def claim(self, session):
        with self.db() as c:
            worker = c.execute(
                """UPDATE workers SET seen=clock_timestamp()
                WHERE session=%s AND profile=%s RETURNING *""",
                (session, self.profile),
            ).fetchone()
            if not worker:
                raise LostLease
            node = worker["node"]
            # Short, serialized capacity decisions; slow work happens after commit.
            c.execute("SELECT pg_advisory_xact_lock(713529,1)")
            host = c.execute("SELECT * FROM nodes WHERE name=%s FOR SHARE", (node,)).fetchone()
            if host["draining"]:
                return None
            active = c.execute(
                """SELECT count(*) FILTER(WHERE role='parse' AND node=%s) AS parses,
                count(*) FILTER(WHERE role='vision') AS visions,
                count(*) FILTER(WHERE role='merge') AS merges,
                bool_or(w.session=%s) AS busy FROM work w JOIN workers USING(session)""",
                (node, session),
            ).fetchone()
            if active["busy"]:
                return None
            roles = set(worker["roles"])
            if active["parses"] >= host["slots"]:
                roles.discard("parse")
            if active["visions"] >= self.vision_limit:
                roles.discard("vision")
            if active["merges"] >= self.merge_limit:
                roles.discard("merge")
            if not roles:
                return None
            quota = c.execute(
                """SELECT count(*) FILTER(WHERE priority=0) AS urgent,
                count(*) FILTER(WHERE priority=9) AS normal FROM jobs WHERE owner=%s""",
                (node,),
            ).fetchone()
            eligible = [
                priority
                for priority, name in [(0, "urgent"), (9, "normal")]
                if quota[name] < host[name + "_limit"]
            ]
            w = c.execute(
                """SELECT w.* FROM work w JOIN jobs j ON j.id=w.job
                WHERE w.session IS NULL AND w.due<=clock_timestamp() AND w.role=ANY(%s)
                AND j.profile=%s AND j.generation=w.generation
                AND j.state IN ('PENDING','STARTED')
                AND (w.role!='parse' OR j.owner=%s OR w.priority=ANY(%s::int[]))
                ORDER BY w.priority,w.due,w.id LIMIT 1 FOR UPDATE OF j,w SKIP LOCKED""",
                (list(roles), self.profile, node, eligible),
            ).fetchone()
            if not w:
                return None
            j = c.execute(
                """UPDATE jobs SET state='STARTED',stage=%s,
                owner=CASE WHEN %s='parse' THEN %s ELSE owner END
                WHERE id=%s RETURNING *""",
                (w["role"], w["role"], node, w["job"]),
            ).fetchone()
            item = c.execute(
                """UPDATE work SET session=%s,expires=clock_timestamp()+make_interval(secs=>%s),
                epoch=epoch+1,attempts=attempts+1 WHERE id=%s RETURNING *""",
                (session, self.lease, w["id"]),
            ).fetchone()
            item["node"] = node
            event(c, j, "claimed", item)
            return item, j

    def renew(self, w):
        with self.db() as c:
            ok = c.execute(
                """UPDATE work SET expires=clock_timestamp()+make_interval(secs=>%s)
                WHERE id=%s AND session=%s AND epoch=%s AND expires>clock_timestamp()""",
                (self.lease, w["id"], w["session"], w["epoch"]),
            ).rowcount
            if ok:
                c.execute(
                    "UPDATE workers SET seen=clock_timestamp() WHERE session=%s", (w["session"],)
                )
            return bool(ok)

    def _next(self, c, j):
        # The job row serializes wave completion. Only the final accepted member can advance.
        if c.execute("SELECT 1 FROM work WHERE job=%s LIMIT 1", (j["id"],)).fetchone():
            return
        pending = c.execute(
            """SELECT seq FROM generate_series(1,%s) seq WHERE NOT EXISTS
            (SELECT 1 FROM pictures p WHERE p.job=%s AND p.seq=seq.seq)
            ORDER BY seq LIMIT %s""",
            (j["images"], j["id"], self.wave if j["mode"] == "two-stage" else self.ordinary),
        ).fetchall()
        for p in pending:
            enqueue(c, j, "vision", p["seq"])
        if not pending:
            enqueue(c, j, "merge")
        c.execute(
            "UPDATE jobs SET stage=%s WHERE id=%s", ("vision" if pending else "merge", j["id"])
        )

    def commit(self, w, asset, images=0):
        with self.db() as c:
            j = self._locked(c, w)
            c.execute("DELETE FROM work WHERE id=%s", (w["id"],))
            if w["role"] == "parse":
                if not j["manifest"]:
                    Objects.attach(c, j["id"], list(asset.values()))
                    j["images"] = images
                    c.execute(
                        "UPDATE jobs SET manifest=%s,images=%s WHERE id=%s",
                        (Jsonb(asset), images, j["id"]),
                    )
            elif w["role"] == "vision":
                Objects.attach(c, j["id"], [asset])
                c.execute(
                    "INSERT INTO pictures VALUES (%s,%s,%s)", (j["id"], w["seq"], Jsonb(asset))
                )
            else:
                Objects.attach(c, j["id"], [asset])
                c.execute(
                    """UPDATE jobs SET state='SUCCESS',stage='complete',result=%s,
                    owner=NULL,finished=clock_timestamp() WHERE id=%s""",
                    (Jsonb(asset), j["id"]),
                )
            if w["role"] != "merge":
                self._next(c, j)
            event(c, j, "committed", w)

    @staticmethod
    def _locked(c, w):
        j = c.execute("SELECT * FROM jobs WHERE id=%s FOR UPDATE", (w["job"],)).fetchone()
        if not j or w["generation"] != j["generation"]:
            raise LostLease
        ok = c.execute(
            """SELECT 1 FROM work WHERE id=%s AND job=%s AND session=%s AND epoch=%s
                AND role=%s AND seq=%s AND generation=%s AND expires>clock_timestamp() FOR UPDATE""",
            (w["id"], w["job"], w["session"], w["epoch"], w["role"], w["seq"], j["generation"]),
        ).fetchone()
        if not ok or j["state"] != "STARTED":
            raise LostLease
        return j

    def fail(self, w, reason, retry=False):
        with self.db() as c:
            self._reject(c, self._locked(c, w), w, reason, retry)

    @staticmethod
    def _reject(c, j, w, reason, retry):
        if retry and w["attempts"] < 3:
            c.execute(
                """UPDATE work SET session=NULL,expires=NULL,
                due=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s""",
                (2 ** w["attempts"], w["id"]),
            )
            if w["role"] == "parse":
                c.execute("UPDATE jobs SET owner=NULL WHERE id=%s", (j["id"],))
            event(c, j, "retry", w)
        else:
            c.execute("DELETE FROM work WHERE job=%s", (j["id"],))
            c.execute(
                """UPDATE jobs SET state='FAILURE',error=%s,owner=NULL,
                finished=clock_timestamp() WHERE id=%s""",
                (reason, j["id"]),
            )
            event(c, j, "failed", w)

    def reap(self):
        with self.db() as c:
            rows = c.execute("""SELECT w.*,s.node FROM jobs j JOIN work w ON j.id=w.job
                JOIN workers s ON s.session=w.session
                WHERE w.expires<=clock_timestamp() ORDER BY w.expires LIMIT 25
                FOR UPDATE OF j,w SKIP LOCKED""").fetchall()
            for w in rows:
                if not c.execute("SELECT 1 FROM work WHERE id=%s", (w["id"],)).fetchone():
                    continue
                self._reject(
                    c, {"id": w["job"], "generation": w["generation"]}, w, "LeaseExpired", True
                )
            return len(rows)

    def expire(self, retention):
        if retention < 1:
            raise ValueError("Positive retention required")
        with self.db() as c:
            c.execute("DELETE FROM readers WHERE expires<=clock_timestamp()")
            rows = c.execute(
                """SELECT id FROM jobs WHERE state IN ('SUCCESS','FAILURE')
                 AND NOT EXISTS (SELECT 1 FROM readers WHERE job=jobs.id)
                 AND finished<now()-make_interval(secs=>%s) LIMIT 50 FOR UPDATE SKIP LOCKED""",
                (retention,),
            ).fetchall()
            for row in rows:
                if c.execute("SELECT 1 FROM readers WHERE job=%s", (row["id"],)).fetchone():
                    continue
                c.execute("DELETE FROM pictures WHERE job=%s", (row["id"],))
                c.execute(
                    """UPDATE jobs SET state='EXPIRED',stage='expired',source=NULL,
                     manifest=NULL,result=NULL,options='{}',error=NULL WHERE id=%s""",
                    (row["id"],),
                )
            return len(rows)
