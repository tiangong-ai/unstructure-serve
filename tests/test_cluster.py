"""Only run with a disposable loopback PostgreSQL database and dedicated S3 test bucket."""

import json
import os
from pathlib import Path
from uuid import UUID, uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.skipif(
    not os.getenv("PARSE_CLUSTER_TEST_CONFIG"), reason="requires isolated cluster fixtures"
)


@pytest.fixture
def lab(monkeypatch):
    from src.cluster.api import create_app
    from src.cluster.worker import Worker
    from src.cluster.ledger import Ledger
    from src.cluster.storage import Objects
    from src.services import durable_pipeline as dp
    from cluster_fixture import describe, document, extract
    from psycopg.conninfo import conninfo_to_dict
    from urllib.parse import urlparse

    cfg = json.loads(Path(os.environ["PARSE_CLUSTER_TEST_CONFIG"]).read_text())
    assert conninfo_to_dict(cfg["queue"]["dsn"])["host"] == "127.0.0.1"
    assert urlparse(cfg["storage"]["endpoint"]).hostname == "127.0.0.1"
    assert cfg["storage"]["bucket"].startswith("parse-lab-")
    db = Ledger(**cfg["queue"])
    db.init()
    # Unique profile separates competing test cases. No table truncation.
    db.profile = uuid4().hex
    db.wave = 1
    obj = Objects(db.db, **cfg["storage"])
    for policy in cfg["clients"].values():
        policy["name"] += db.profile
    tokens = list(cfg["clients"])

    def client(i):
        return TestClient(
            create_app(db, obj, cfg["clients"]), headers={"Authorization": "Bearer " + tokens[i]}
        )

    monkeypatch.setattr(dp, "_parse_input", extract)
    monkeypatch.setattr(dp, "vision_completion", describe)
    a, b = db.profile + "-a", db.profile + "-b"
    for host in (a, b):
        db.configure(host, 1, 1, 1, False)
    parser = Worker(db, obj, a, ["parse"])
    rest = Worker(db, obj, b, ["vision", "merge", "parse"])
    raw = document()

    def post(c, key="k", endpoint="two_stage", data=None, pages=2):
        return c.post(
            "/" + endpoint + "/task?chunk_type=true&return_txt=true",
            headers={"Idempotency-Key": key},
            files={
                "file": ("synthetic.pdf", raw if pages == 2 else document(pages), "application/pdf")
            },
            data=data
            or {
                "priority": "urgent",
                "tier": "advanced",
                "return_txt": "true",
                "chunk_type": "true",
            },
        )

    yield db, obj, client(0), client(0), client(1), post, parser, rest
    with db.db() as c:
        c.execute(
            "DELETE FROM work WHERE job IN (SELECT id FROM jobs WHERE profile=%s)", (db.profile,)
        )


@pytest.mark.parametrize("endpoint", ["two_stage", "mineru_with_images", "mineru"])
def test_split_hosts(lab, endpoint):
    db, obj, a, b, sci, post, parser, rest = lab
    data = {
        "priority": "normal" if endpoint == "mineru" else "urgent",
        "tier": "advanced",
        "return_txt": "true",
        "chunk_type": "true",
    }
    first = post(a if endpoint != "mineru" else sci, endpoint=endpoint, data=data)
    assert first.status_code in (200, 202)
    jid = first.json()["task_id"]
    other = sci if endpoint == "mineru" else b
    path = "/tasks/" + jid
    assert other.get(path + "/result").status_code == 409
    assert parser.run_once()
    assert other.get(path + "/status").json()["state"] == "STARTED"
    for _ in range(3):
        if not rest.run_once():
            break
    status = other.get(path + "/status").json()
    assert status["state"] == "SUCCESS", status
    raw = other.get(path + "/result").json()
    assert "Controlled example" in raw["txt"]
    assert ("Verified test figure" in raw["txt"]) == (endpoint != "mineru")
    old = other.get(f"/{endpoint}/task/{jid}").json()
    assert old["task_id"] == jid and old["result"]["txt"] == raw["txt"]
    assert any(chunk.get("type") == "title" for chunk in old["result"]["result"])
    assert any(chunk.get("type") is None for chunk in raw["result"])
    assert other.post(path + "/resume").status_code == 409
    assert not rest.run_once()


def test_admission_and_fencing(lab):
    from src.cluster.ledger import LostLease

    db, obj, a, b, sci, post, parser, rest = lab
    with ThreadPoolExecutor(2) as pool:
        x, y = pool.map(post, [a, b])
    assert x.json()["task_id"] == y.json()["task_id"]
    jid = x.json()["task_id"]
    assert sci.get(f"/tasks/{jid}/status").status_code == 404
    assert post(sci, endpoint="mineru").status_code == 403
    assert post(b, data={"priority": "normal"}).status_code == 409
    assert b.get("/receipts/two-stage", headers={"Idempotency-Key": "k"}).json()["task_id"] == jid
    item, j = db.claim(parser.session)
    with db.db() as c:
        c.execute("UPDATE work SET expires=now()-interval '1 second' WHERE id=%s", (item["id"],))
    assert not db.renew(item)
    assert db.reap() >= 1
    with db.db() as c:
        c.execute("UPDATE work SET due=now() WHERE id=%s", (item["id"],))
    assert rest.run_once()
    with pytest.raises(LostLease):
        db.commit(item, {})
    with pytest.raises(LostLease):
        db.fail(item, "Stale")
    assert b.get(f"/tasks/{jid}/status").json()["stage"] == "vision"


def test_priority_and_drain(lab):
    db, obj, a, b, sci, post, parser, rest = lab
    normal = post(sci, endpoint="mineru", data={"tier": "advanced"}).json()["task_id"]
    urgent = post(a).json()["task_id"]
    assert db.claim(parser.session)[1]["id"] == UUID(urgent)
    db.configure(db.profile + "-b", 1, 1, 1, True)
    assert not rest.run_once()
    db.configure(db.profile + "-b", 1, 1, 1, False)
    assert db.claim(rest.session)[1]["id"] == UUID(normal)


def test_resume_missing_only(lab, monkeypatch):
    from src.services import durable_pipeline as dp
    from cluster_fixture import describe

    db, obj, a, b, sci, post, parser, rest = lab
    jid = post(a).json()["task_id"]
    path = f"/tasks/{jid}"
    assert parser.run_once() and rest.run_once()

    def fail(*args, **kw):
        raise ValueError("do not disclose")

    monkeypatch.setattr(dp, "vision_completion", fail)
    assert rest.run_once()
    assert b.get(path + "/status").json()["error"] == "ValueError"
    assert b.get("/two_stage/task/" + jid).json()["state"] == "FAILURE"
    for _ in range(2):
        reply = b.post(path + "/resume?generation=0", headers={"Idempotency-Key": "recover"})
        assert reply.json()["generation"] == 1
    monkeypatch.setattr(dp, "_parse_input", fail)
    monkeypatch.setattr(dp, "vision_completion", describe)
    assert parser.run_once() and rest.run_once() and rest.run_once()
    assert b.get(path + "/status").json()["state"] == "SUCCESS"
    with db.db() as c:
        c.execute("UPDATE jobs SET finished=now()-interval '2 hours' WHERE id=%s", (jid,))
    db.expire(3600)
    assert b.get(path + "/result").status_code == 410
    assert post(a).status_code == 410


def test_auth_and_degraded_workflows(lab):
    db, obj, a, b, sci, post, parser, rest = lab
    assert a.get("/ready", headers={"Authorization": "Bearer unknown"}).status_code == 401
    assert a.get("/ready").status_code == 200
    assert a.post("/two_stage/task", headers={"Content-Length": "999999999999"}).status_code == 413
    assert a.post("/two_stage/task", content=iter([b"stream"])).status_code == 411
    assert post(a, key="").status_code == 422
    jid = post(a).json()["task_id"]
    assert post(a, pages=1).status_code == 409
    assert sci.get("/tasks/" + jid + "/result").status_code == 404
    with db.db() as c:
        c.execute("UPDATE workers SET roles=ARRAY['merge'] WHERE session=%s", (rest.session,))
    assert a.get("/ready").status_code == 503
    assert sci.get("/ready").status_code == 200
    assert post(a).json()["task_id"] == jid
    assert post(b, key="new").status_code == 503
    assert post(sci, endpoint="mineru", data={"priority": "normal"}).status_code == 200
    summary = a.get("/two_stage/queue_status").json()
    assert summary["shared_parse"] == {"queue": "parse", "urgent": 1, "normal": 1, "leased": 0}


def test_uncertain_receipt(lab, monkeypatch):
    import psycopg

    db, obj, a, b, sci, post, parser, rest = lab
    original = db.submit

    def disconnect(*args):
        original(*args)
        raise psycopg.OperationalError("connection lost")

    monkeypatch.setattr(db, "submit", disconnect)
    response = post(a)
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "task_id" not in detail
    item = b.get(detail["receipt"], headers={"Idempotency-Key": "k"}).json()
    monkeypatch.setattr(db, "submit", original)
    assert post(b).json()["task_id"] == item["task_id"]
    with db.db() as c:
        assert (
            c.execute("SELECT count(*) AS n FROM work WHERE job=%s", (item["task_id"],)).fetchone()[
                "n"
            ]
            == 1
        )


def test_no_typed_blocks_in_plain_body(lab, monkeypatch):
    from src.services import durable_pipeline as dp
    from cluster_fixture import extract

    db, obj, a, b, sci, post, parser, rest = lab

    def body_only(*args, **kwargs):
        items, root, meta = extract(*args, **kwargs)
        return [x for x in items if x.get("type") == "text" and "text_level" not in x], root, meta

    monkeypatch.setattr(dp, "_parse_input", body_only)
    jid = post(sci, endpoint="mineru", data={"priority": "normal"}).json()["task_id"]
    assert parser.run_once() and rest.run_once()
    blocks = sci.get("/mineru/task/" + jid).json()["result"]["result"]
    assert blocks and all(not x.get("type") for x in blocks)


def test_checksum_and_reader_gc(lab, monkeypatch):
    db, obj, a, b, sci, post, parser, rest = lab
    jid = post(sci, endpoint="mineru", data={"priority": "normal"}).json()["task_id"]
    assert parser.run_once() and rest.run_once()
    with db.db() as c:
        ref = c.execute(
            "UPDATE jobs SET finished=now()-interval '2 hours' WHERE id=%s RETURNING result", (jid,)
        ).fetchone()["result"]
    path = "/tasks/" + jid + "/result"
    original = obj.fetch

    def during_read(*args):
        db.expire(3600)
        assert sci.get("/tasks/" + jid + "/status").json()["state"] == "SUCCESS"
        return original(*args)

    monkeypatch.setattr(obj, "fetch", during_read)
    assert sci.get(path).headers["cache-control"] == "private, no-store"
    monkeypatch.setattr(obj, "fetch", original)
    obj.client.put_object(Bucket=obj.bucket, Key=ref["path"], Body=b"corrupted")
    assert sci.get(path).status_code == 500
    db.expire(3600)
    assert sci.get(path).status_code == 410
    while obj.collect():
        pass
    with db.db() as c:
        assert not c.execute("SELECT 1 FROM objects WHERE job=%s", (jid,)).fetchone()


def test_resume_fenced_and_budgeted(lab):
    from src.cluster.ledger import Full, LostLease

    db, obj, a, b, sci, post, parser, rest = lab
    jid = post(a).json()["task_id"]
    obsolete, j = db.claim(parser.session)
    db.fail(obsolete, "Interrupted")
    assert post(b, key="other").status_code == 200
    with pytest.raises(Full):
        db.resume(j["caller"], j["id"], "retry", 0, 1)

    def repair(client):
        return client.post(
            "/tasks/" + jid + "/resume?generation=0", headers={"Idempotency-Key": uuid4().hex}
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(repair, [a, b])) == [200, 409]
    with pytest.raises(LostLease):
        db.commit(obsolete, {})
    assert a.get("/tasks/" + jid + "/status").json()["generation"] == 1


@pytest.mark.parametrize("images", [0, 1, 32, 33, 65])
def test_wave_boundaries(lab, images):
    from src.cluster.ledger import LostLease

    db, obj, a, b, sci, post, parser, rest = lab
    db.wave = 32
    jid = post(a).json()["task_id"]
    parse, j = db.claim(parser.session)
    # Exercise boundaries cheaply at the ledger level. Real image reads
    # and full manifests are covered separately in the end-to-end fixture.
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp:
        sample = Path(tmp) / "test"
        sample.write_bytes(b"fixture")
        db.commit(parse, {"file": obj.put(sample, "fixture")}, images)
        for index in range(images):
            item, _ = db.claim(rest.session)
            assert item["role"] == "vision" and item["seq"] == index + 1
            if index % 32 == 0:
                with db.db() as c:
                    assert c.execute("SELECT count(*) n FROM work WHERE job=%s", (jid,)).fetchone()[
                        "n"
                    ] == min(32, images - index)
            asset = obj.put(sample, "fixture")
            db.commit(item, asset)
            with pytest.raises(LostLease):
                db.commit(item, asset)
        merge, _ = db.claim(rest.session)
        assert merge["role"] == "merge" and db.claim(parser.session) is None
        db.commit(merge, obj.put(sample, "fixture"))
        with db.db() as c:
            assert (
                c.execute("SELECT owner FROM jobs WHERE id=%s", (jid,)).fetchone()["owner"] is None
            )
