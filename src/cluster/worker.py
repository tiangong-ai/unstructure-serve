"""Use the existing durable execution code inside a private per-claim workspace."""

import logging
from pathlib import Path
import tempfile
import threading
import time

from botocore.exceptions import BotoCoreError, ClientError
import psycopg

from src.services import job_store as store
from src.services import durable_pipeline as pipeline
from .ledger import LostLease
from .storage import IntegrityError

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, q, objects, node, roles, *, abort=None):
        self.abort = abort
        self.q = q
        self.objects = objects
        self.session = q.register(node, roles)

    def _restore(self, j, relative):
        root = store.job_dir(str(j["id"]))
        dest = (root / relative).resolve()
        if not dest.is_relative_to(root.resolve()) or relative not in j["manifest"]:
            raise IntegrityError("Invalid checkpoint path")
        self.objects.fetch(j["manifest"][relative], dest)

    def execute(self, w, j):
        jid = str(j["id"])
        ref = {"job_id": jid, "generation": j["generation"]}
        prefix = f"{jid}/{w['generation']}/{w['id']}/{w['epoch']}"
        with tempfile.TemporaryDirectory() as temp, store.isolated_workspace(temp):
            root = store.job_dir(jid)
            name = j["source"]["filename"]
            if Path(name).name != name or name in {".", ".."}:
                raise IntegrityError("Invalid source")
            record = {
                **ref,
                "mode": j["mode"],
                "options": j["options"],
                "source": "input/" + name,
                "source_sha256": j["source"]["sha256"],
                "state": "STARTED",
                "stage": w["role"],
                "publication": "published",
            }
            store.atomic_json(root / "job.json", record)
            if w["role"] == "parse":
                self.objects.fetch(j["source"], store.source_path(jid))
                if j["manifest"]:
                    for path in j["manifest"]:
                        self._restore(j, path)
                    pipeline.validate_parse_checkpoint(record)
                    return None, j["images"]
                pipeline.ensure_parsed(ref)
                pipeline.validate_parse_checkpoint(record)
                m = store.read_json(root / "parse/manifest.json")
                count = len(m["images"])
                if set(m["images"]) != {str(i + 1) for i in range(count)}:
                    raise IntegrityError("Non-contiguous image sequence")
                files = {
                    "parse/manifest.json",
                    m["content"]["path"],
                    *m["assets"],
                    *(d["path"] for d in m["images"].values()),
                }
                return {
                    path: self.objects.put(root / path, prefix) for path in sorted(files)
                }, count

            self._restore(j, "parse/manifest.json")
            manifest = store.read_json(root / "parse/manifest.json")
            if manifest["source_sha256"] != record["source_sha256"]:
                raise IntegrityError("Mismatched source")
            pipeline._assert_profile(record, manifest)
            if w["role"] == "vision":
                seq = w["seq"]
                desc = manifest["images"][str(seq)]
                self._restore(j, desc["path"])
                image = pipeline._checked_json(jid, desc)
                self._restore(j, image["img_path"])
                pipeline.run_vision({**ref, "seq": seq})
                return self.objects.put(root / "vision" / f"{seq}.json", prefix), 0

            self._restore(j, manifest["content"]["path"])
            with self.q.db() as c:
                images = c.execute(
                    "SELECT seq,asset FROM pictures WHERE job=%s", (j["id"],)
                ).fetchall()
            for image in images:
                self.objects.fetch(image["asset"], root / "vision" / f"{image['seq']}.json")
            pipeline.assemble(ref)
            return self.objects.put(store.verified_result_path(jid), prefix), 0

    def run_once(self):
        started = time.monotonic()
        claimed = self.q.claim(self.session)
        if claimed is None:
            return False
        item, j = claimed
        stop = threading.Event()
        # Use a conservative monotonic bound measured from *before* each
        # renewal. A hung database connection cannot keep an execution alive.
        deadline = [started + self.q.lease * 0.9]
        hard = started + self.q.stage_timeout
        lost = threading.Event()

        def watchdog():
            while not stop.is_set():
                remaining = min(deadline[0], hard) - time.monotonic()
                if remaining <= 0 or lost.is_set():
                    lost.set()
                    if self.abort:
                        self.abort()
                    return
                stop.wait(min(remaining, 0.25))

        def heartbeat():
            while not stop.wait(min(10, self.q.lease / 3)):
                before = time.monotonic()
                try:
                    if not self.q.renew(item):
                        lost.set()
                        break
                except psycopg.Error:
                    lost.set()
                    break
                deadline[0] = before + self.q.lease * 0.9

        timer = threading.Thread(target=watchdog, daemon=True)
        guard = threading.Thread(target=heartbeat, daemon=True)
        timer.start()
        guard.start()
        try:
            try:
                if lost.is_set():
                    raise LostLease
                asset, count = self.execute(item, j)
            except Exception as exc:
                stop.set()
                if lost.is_set():
                    raise LostLease from None
                # Only type names can leave the replica. A failed DB commit
                # is deliberately not translated into a second stage failure.
                retry = isinstance(
                    exc,
                    (OSError, TimeoutError, BotoCoreError, ClientError, psycopg.OperationalError),
                )
                self.q.fail(item, type(exc).__name__, retry=retry)
            else:
                stop.set()
                if lost.is_set() or time.monotonic() >= min(deadline[0], hard):
                    raise LostLease
                self.q.commit(item, asset, count)
        except LostLease:
            log.warning("Discarded stale execution")
        finally:
            stop.set()
            timer.join()
            guard.join(timeout=1)
        return True

    def run(self, stop):
        while not stop.is_set():
            try:
                if not self.run_once():
                    stop.wait(0.5)
            except psycopg.OperationalError:
                log.warning("Database unavailable")
                stop.wait(2)
        with self.q.db() as c:
            c.execute(
                "DELETE FROM workers WHERE session=%s AND NOT EXISTS (SELECT 1 FROM work WHERE session=%s)",
                (self.session, self.session),
            )
