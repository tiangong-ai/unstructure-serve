"""Run with tests/cluster_lab.py, never with a supplied broker or node."""

from concurrent.futures import ThreadPoolExecutor
import os
import json
import secrets
import socket
import subprocess
import sys
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("CLUSTER_TEST_CHILD") != "1", reason="requires isolated lab"
)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    from test_shared_parse_redis import _isolated_redis, _stop, _wait_until
    from src.cluster.dispatch import Nodes, Dispatcher

    root = tmp_path_factory.mktemp("cluster")
    children = []
    with _isolated_redis(root) as (url, _), (root / "nodes.log").open("wb") as log:
        cfg = dict(redis_url=url, spool=str(root), nodes={})
        try:
            for name, slots in (("alpha", 2), ("beta", 1)):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                key = secrets.token_hex(24)
                cfg["nodes"][name] = dict(
                    url=f"http://127.0.0.1:{port}", token=key, slots=slots, normal=slots
                )
                env = dict(
                    os.environ,
                    CELERY_BROKER_URL=url,
                    CELERY_RESULT_BACKEND=url,
                    CELERY_SHARED_PARSE_QUEUE="parse-" + name,
                    LAB_KEY=key,
                    MINERU_JOB_STORE_DIR=str(root / name),
                    MINERU_PARSE_SLOT_DIR=str(root / (name + "-locks")),
                    VLLM_VISION_SLOT_DIR=str(root / (name + "-vision")),
                )
                for action, arg in (("worker", name), ("api", str(port))):
                    children.append(
                        subprocess.Popen(
                            [sys.executable, "tests/cluster_fixture.py", action, arg],
                            env=env,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                        )
                    )
            nodes = Nodes(cfg)

            def up():
                try:
                    return all(c.get("/ready").is_success for c in nodes.http.values())
                except httpx.HTTPError:
                    return False

            assert _wait_until(up, 35)
            yield cfg, nodes, Dispatcher
            nodes.close()
        finally:
            _stop(children)


@pytest.fixture
def gateway(lab):
    from src.cluster.api import create_app
    from src.cluster.queue import Queue

    cfg, nodes, dispatcher = lab
    q = Queue(dict(cfg, namespace="parse-lab-" + uuid4().hex))
    policy = dict(
        name="sci",
        modes=["parse", "images", "two-stage"],
        urgent=False,
        window=6,
        max_bytes=500000,
        resume=True,
        monitor=False,
    )
    a, b = secrets.token_hex(24), secrets.token_hex(24)
    app = create_app(
        q,
        nodes,
        {a: policy, b: dict(policy, name="jjj", urgent=True, require_urgent=True, monitor=True)},
    )
    with (
        TestClient(app, headers={"Authorization": "Bearer " + a}) as sci,
        TestClient(app, headers={"Authorization": "Bearer " + b}) as jjj,
    ):
        yield q, dispatcher(q, nodes), sci, jjj
    q.db.close()


def post(c, key, path="mineru", urgent=False, pages=2):
    from cluster_fixture import document

    return c.post(
        "/" + path + "/task?chunk_type=true&return_txt=true",
        files={"file": ("synthetic.pdf", document(pages), "application/pdf")},
        headers={"Idempotency-Key": key},
        data={
            "tier": "advanced",
            "priority": "urgent" if urgent else "normal",
            "return_txt": "true",
            "chunk_type": "true",
        },
    )


def test_node_roundtrip(gateway):
    from threading import Event, Thread
    from test_shared_parse_redis import _wait_until

    q, d, sci, jjj = gateway
    stop = Event()
    t = Thread(target=d.run, args=(stop,))
    assert sci.get("/ready").status_code == 503
    paths = ["mineru", "mineru_with_images", "two_stage"]
    jobs = [post(jjj, str(i), p, True).json()["task_id"] for i, p in enumerate(paths)]
    t.start()
    try:
        assert _wait_until(lambda: sci.get("/ready").is_success)
        assert _wait_until(
            lambda: all(q.get(i)["state"] in ("SUCCESS", "FAILURE") for i in jobs), 35
        )
        assert {q.get(i)["node"] for i in jobs} == {"alpha", "beta"}
        for path, i in zip(paths, jobs):
            row = q.get(i)
            assert row["state"] == "SUCCESS", row.get("error")
            status = jjj.get("/tasks/" + i + "/status").json()
            assert status["task_id"] == i and "remote" not in status
            result = jjj.get("/tasks/" + i + "/result")
            assert "Controlled example" in result.json()["txt"]
            assert ("Verified test figure" in result.text) == (path != "mineru")
            assert jjj.get("/" + path + "/task/" + i).json()["state"] == "SUCCESS"
            assert sci.get("/tasks/" + i + "/result").status_code == 404
            assert (q.root.parent / row["node"] / row["remote"] / "parse/manifest.json").exists()
            assert not (q.root / i / "result.json").exists()
        assert q.db.hlen(q.prefix + "active") == 0
    finally:
        stop.set()
        t.join(12)
        assert not t.is_alive()


def test_live_project_keys(gateway, tmp_path, capsys):
    from threading import Event, Thread
    from src.cluster.access import main
    from src.cluster.api import create_app
    from test_shared_parse_redis import _wait_until

    q, dispatcher, old, other = gateway
    path = tmp_path / "access.json"
    cfg = tmp_path / "gateway.json"
    old_token = old.headers["authorization"].split()[1]
    policy = dict(name="sci", modes=["parse"], urgent=False, window=1, max_bytes=500000)
    cfg.write_text(json.dumps({"clients": {old_token: policy}}))
    cfg.chmod(0o600)

    def admin(*args):
        main(["--store", str(path), *map(str, args)])
        return capsys.readouterr().out

    admin("init", "--from-config", cfg)
    old_id = next(iter(json.loads(admin("list"))["keys"]))
    keyfile = tmp_path / "new.token"
    first = create_app(q, dispatcher.nodes, str(path))
    second = create_app(q, dispatcher.nodes, str(path))
    with TestClient(first, headers=old.headers) as a, TestClient(second) as b:
        jid = post(a, "before").json()["task_id"]
        assert post(a, "different").status_code == 429
        receipt = {"Idempotency-Key": "before"}
        output = admin("issue", "sci", "--out", keyfile)
        new_token = keyfile.read_text().strip()
        b.headers["Authorization"] = "Bearer " + new_token
        assert keyfile.stat().st_mode & 0o777 == path.stat().st_mode & 0o777 == 0o600
        for raw in (new_token, old_token):
            assert raw not in output + admin("list") + path.read_text()
        assert "digest" not in admin("list")
        assert post(b, "before").json()["task_id"] == jid
        assert post(b, "shared").status_code == 429
        assert post(b, "urgent", urgent=True).status_code == 403
        assert other.get("/receipts/parse", headers=receipt).status_code == 404
        admin("revoke", old_id)
        assert a.get("/health").status_code == 401
        assert b.get("/receipts/parse", headers=receipt).json()["task_id"] == jid
        assert b.get("/tasks/" + jid + "/status").is_success
        stop = Event()
        thread = Thread(target=dispatcher.run, args=(stop,))
        thread.start()
        try:
            assert _wait_until(lambda: q.get(jid)["state"] == "SUCCESS", 35)
            assert "Controlled example" in b.get("/tasks/" + jid + "/result").text
            assert a.get("/tasks/" + jid + "/result").status_code == 401
            assert other.get("/tasks/" + jid + "/result").status_code == 404
        finally:
            stop.set()
            thread.join(12)
        admin("set", "sci", "--queue", "urgent")
        assert post(b, "normal").status_code == 403
        assert post(b, "urgent", urgent=True).is_success
        assert b.get("/two_stage/queue_status").status_code == 403
        path.chmod(0o644)
        assert b.get("/health").status_code == 503
        path.chmod(0o600)
        assert b.get("/health").is_success
        path.write_text("{")
        assert b.get("/health").status_code == 503
        path.unlink()
        assert b.get("/health").status_code == 503


def test_access_file_lifecycle(tmp_path, monkeypatch, capsys):
    from src.cluster import access

    path = tmp_path / "keys.json"
    output = tmp_path / "client.token"

    def admin(*args):
        access.main(["--store", str(path), *map(str, args)])

    admin("init")
    resolve = access.resolver(str(path))
    admin("create", "worker", "--out", output, "--days", "1")
    token = output.read_text().strip()
    assert resolve(token)["window"] == 1
    assert not resolve(token)["urgent"]
    assert resolve("wrong") is None
    snapshot = path.read_bytes()
    for cmd in [
        ("init",),
        ("create", "worker", "--out", tmp_path / "duplicate"),
        ("issue", "worker", "--out", output),
        ("issue", "missing", "--out", tmp_path / "unknown"),
        ("set", "worker", "--window", 0),
        ("set", "worker", "--max-mib", -1),
        ("create", "other", "--days", 0, "--out", tmp_path / "invalid"),
    ]:
        with pytest.raises(SystemExit):
            admin(*cmd)
        assert path.read_bytes() == snapshot
        assert output.read_text().strip() == token
    with ThreadPoolExecutor(4) as pool:
        files = [tmp_path / f"key-{n}" for n in range(6)]
        list(pool.map(lambda f: admin("issue", "worker", "--out", f), files))
    assert len(json.loads(path.read_bytes())["keys"]) == 7
    assert all(resolve(f.read_text().strip())["name"] == "worker" for f in files)
    admin("set", "worker", "--modes", "two-stage", "--window", 3, "--queue", "both", "--max-mib", 2)
    assert resolve(token)["modes"] == ["two-stage"]
    assert resolve(token)["max_bytes"] == 2 * 1024**2
    assert resolve(token)["window"] == 3
    assert resolve(token)["urgent"] and not resolve(token)["require_urgent"]
    expires = next(iter(json.loads(path.read_bytes())["keys"].values()))["expires"]
    with monkeypatch.context() as patch:
        patch.setattr(access.time, "time", lambda: expires)
        assert resolve(token) is None
        assert resolve(files[0].read_text().strip()) is not None
    assert token not in capsys.readouterr().out


def test_idempotency_and_access(gateway):
    q, d, sci, jjj = gateway
    assert sci.get("/health", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert post(sci, "k", urgent=True).status_code == 403
    assert post(jjj, "k").status_code == 403
    with ThreadPoolExecutor(5) as pool:
        ids = {r.json()["task_id"] for r in pool.map(lambda _: post(sci, "k"), range(8))}
    assert len(ids) == 1
    assert len(list(q.root.glob("*/source"))) == 1
    assert post(sci, "k", pages=3).status_code == 409
    assert sci.get("/receipts/parse", headers={"Idempotency-Key": "k"}).json()["task_id"] in ids
    assert jjj.get("/receipts/parse", headers={"Idempotency-Key": "k"}).status_code == 404
    assert sci.get("/two_stage/queue_status").status_code == 403
    assert jjj.get("/two_stage/queue_status").json()["shared_parse"]["normal"] == 1
    assert sci.get("/tasks/" + next(iter(ids)) + "/result").status_code == 409


def test_dispatch_work_tracks_both_queues_and_inflight_only(gateway):
    q, d, sci, jjj = gateway
    assert q.dispatch_work() == ([], False)
    for client, urgent in ((sci, False), (jjj, True)):
        jid = post(client, "one", urgent=urgent).json()["task_id"]
        assert q.dispatch_work() == ([], True)
        job = q.claim(d.nodes.nodes)
        assert q.dispatch_work() == ([jid], False)
        q.update(job, state="SUCCESS")
        assert q.dispatch_work() == ([], False)


def test_priority_capacity_and_drain(gateway):
    q, d, sci, jjj = gateway
    for i in range(6):
        assert post(sci, str(i)).is_success
    assert post(sci, "overflow").status_code == 429
    first = post(jjj, "u", urgent=True).json()["task_id"]
    for n in d.nodes.nodes:
        d.probe(n)
    nodes = d.healthy()
    assert q.claim(nodes)["id"] == first
    with ThreadPoolExecutor(6) as pool:
        claimed = [j for j in pool.map(lambda _: q.claim(nodes), range(6)) if j]
    assert len(claimed) == 2
    assert sorted(q.db.hvals(q.prefix + "active")) == ["alpha", "alpha", "beta"]
    assert q.claim(nodes) is None
    q.update(claimed[0], state="SUCCESS")
    assert q.claim({}) is None
    assert q.claim(nodes)["priority"] == "normal"


def test_lost_reply_and_restart(gateway, monkeypatch):
    from src.cluster.dispatch import Dispatcher

    q, d, sci, jjj = gateway
    jid = post(sci, "lost").json()["task_id"]
    row = q.claim(d.nodes.nodes)
    c = d.nodes.http[row["node"]]
    real = c.post
    seen = []

    def lost(*args, **kwargs):
        r = real(*args, **kwargs)
        seen.append(r.json()["task_id"])
        if len(seen) == 1:
            raise httpx.ReadTimeout("lost")
        return r

    monkeypatch.setattr(c, "post", lost)
    d.advance(row)
    after = Dispatcher(q, d.nodes).advance(q.get(jid))
    assert seen == [after["remote"]] * 2 and after["node"] == row["node"]


def test_stale_result_and_retention(gateway):
    from src.cluster.queue import Conflict

    q, d, sci, jjj = gateway
    jid = post(sci, "repair").json()["task_id"]
    old = q.claim(d.nodes.nodes)
    q.update(old, state="FAILURE", error="NodeUnavailable")
    endpoint = "/tasks/" + jid + "/resume?generation=0"
    headers = {"Idempotency-Key": "retry"}
    for _ in range(2):
        assert sci.post(endpoint, headers=headers).json()["generation"] == 1
    with pytest.raises(Conflict):
        q.update(old, state="SUCCESS")
    row = q.claim({"beta": d.nodes.nodes["beta"]})
    assert row["node"] == "beta" and row["generation"] == 1
    q.update(row, state="SUCCESS")
    q.db.zadd(q.prefix + "terminal", {jid: time.time() - q.retention - 1})
    q.collect()
    assert not (q.root / jid).exists()
    assert post(sci, "repair").status_code == 410


def test_outage_recovers_once_and_fences_old_node(gateway, monkeypatch):
    from src.cluster.queue import Conflict
    from test_shared_parse_redis import _wait_until

    q, d, sci, _ = gateway
    jid = post(sci, "offline").json()["task_id"]
    for n in d.nodes.nodes:
        d.probe(n)
    old = d.advance(q.claim(d.healthy()))

    def down(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(d.nodes.client(old), "get", down)
    lost = d.advance(old)
    assert old["node"] not in d.healthy()
    lost = q.update(lost, offline=time.time() - d.nodes.outage - 1)
    retry = d.advance(lost)
    assert retry["id"] == jid and retry["generation"] == 1
    with pytest.raises(Conflict):
        q.update(lost, state="SUCCESS")
    new = d.advance(q.claim(d.healthy()))
    assert new["node"] != old["node"] and new["remote"] != old["remote"]
    assert _wait_until(lambda: d.advance(q.get(jid))["state"] == "SUCCESS", 15)
    assert sci.get("/tasks/" + jid + "/result").is_success
    assert not q.db.hlen(q.prefix + "active")


def test_reserved_urgent_capacity_and_drain(gateway, monkeypatch):
    q, d, sci, jjj = gateway
    for n in d.nodes.nodes:
        d.probe(n)
    monkeypatch.setitem(d.nodes.nodes["alpha"], "normal", 1)
    monkeypatch.setitem(d.nodes.nodes["beta"], "drain", True)
    assert set(d.healthy()) == {"alpha"}
    for key in ("1", "2"):
        post(sci, key)
    assert q.claim(d.healthy())["node"] == "alpha"
    assert q.claim(d.healthy()) is None
    post(jjj, "3", urgent=True)
    assert q.claim(d.healthy())["priority"] == "urgent"
    assert q.claim(d.healthy()) is None


@pytest.mark.parametrize("first", ["normal", "urgent"])
def test_independent_windows_and_reservations(gateway, first):
    from collections import Counter
    from io import BytesIO
    from fastapi import UploadFile
    from src.cluster.queue import Full

    q, *_ = gateway
    limits = {"normal": [10, 8, 2], "urgent": [6, 5, 2]}
    names = ["140", "141", "148"]
    nodes = {
        name: dict(url=name, normal=n, urgent=u, slots=n + u)
        for name, n, u in zip(names, *limits.values())
    }
    legacy = {name: dict(url=name, normal=n, slots=n) for name, n in zip(names, limits["normal"])}

    def submit(priority, key):
        caller, mode = ("jjj", "two-stage") if priority == "urgent" else ("sci", "parse")
        upload = UploadFile(BytesIO(b"fixture"), filename="sample.pdf")
        return q.submit(
            caller,
            mode,
            key,
            upload,
            upload.filename,
            dict(priority=priority),
            sum(limits[priority]),
        )

    groups = {}
    for priority in (first, "normal" if first == "urgent" else "urgent"):
        size = sum(limits[priority])
        for i in range(size):
            submit(priority, str(i))
        with pytest.raises(Full):
            submit(priority, "extra")
        # Existing normal reservations were created before enabling separate quotas.
        cfg = legacy if first == priority == "normal" else nodes
        jobs = groups[priority] = [q.claim(cfg) for _ in range(size)]
        assert all(j["priority"] == priority for j in jobs)
        assert Counter(j["node"] for j in jobs) == dict(zip(names, limits[priority]))
    for priority, jobs in groups.items():
        q.retry(jobs[0], 0)
        assert q.claim(nodes)["id"] == jobs[0]["id"]
        q.update(jobs[1], state="SUCCESS")
        submit(priority, "extra")
        assert q.claim(nodes)["node"] == jobs[1]["node"]
    assert q.db.hlen(q.prefix + "active") == 33


def test_no_borrowing_or_head_of_line_blocking(gateway, monkeypatch):
    q, d, sci, jjj = gateway
    for name in d.nodes.nodes:
        d.probe(name)
    monkeypatch.setitem(d.nodes.nodes["beta"], "drain", True)
    monkeypatch.setitem(d.nodes.nodes["alpha"], "normal", 1)
    monkeypatch.setitem(d.nodes.nodes["alpha"], "urgent", 1)
    nodes = d.healthy()
    for key in ("1", "2"):
        post(jjj, key, "two_stage", urgent=True)
    urgent = q.claim(nodes)
    assert q.claim(nodes) is None
    for key in ("1", "2"):
        post(sci, key)
    assert q.claim(nodes)["priority"] == "normal"
    q.update(urgent, state="SUCCESS")
    assert q.claim(nodes)["priority"] == "urgent"
    assert q.claim(nodes) is None


@pytest.mark.parametrize("urgent", [True, -1, 1, 2.5])
def test_invalid_partition(lab, urgent):
    from src.cluster.dispatch import Nodes

    cfg, *_ = lab
    with pytest.raises(ValueError):
        Nodes(dict(cfg, nodes={"alpha": dict(cfg["nodes"]["alpha"], urgent=urgent)}))


def test_bound_input_and_destination(gateway, monkeypatch):
    from src.cluster.queue import Unavailable

    q, d, sci, _ = gateway
    jid = post(sci, "verify").json()["task_id"]
    row = q.claim(d.nodes.nodes)
    (q.root / jid / "source").write_bytes(b"broken")
    assert d.advance(row)["state"] == "FAILURE"
    monkeypatch.setitem(d.nodes.nodes[row["node"]], "url", "http://127.0.0.1:1")
    with pytest.raises(Unavailable):
        d.nodes.client(row)


def test_multiple_ingress_instances(gateway, lab):
    from src.cluster.api import create_app
    from src.cluster.queue import Queue

    q, d, sci, _ = gateway
    jid = post(sci, "multi").json()["task_id"]
    key = q.key(jid)
    payload = q.db.get(key)
    assert "synthetic.pdf" not in payload and "Controlled example" not in payload
    assert q.db.zscore(q.prefix + "normal", jid) is not None
    assert sci.get("/tasks/" + jid + "/status").json()["generation"] == 0
    cfg, nodes, _ = lab
    second = Queue(dict(cfg, namespace=q.root.name))
    token = secrets.token_hex(24)
    policy = dict(name="sci", modes=["parse"], urgent=False, max_bytes=500000, window=6)
    try:
        with TestClient(
            create_app(second, nodes, {token: policy}), headers={"Authorization": "Bearer " + token}
        ) as other:
            assert post(other, "multi").json()["task_id"] == jid
            assert other.get("/tasks/" + jid + "/status").is_success
            assert q.db.zcard(q.prefix + "normal") == 1
    finally:
        second.db.close()


def test_redis_outcome_unknown_preserves_committed_input(gateway, monkeypatch):
    from redis import ConnectionError

    q, d, sci, _ = gateway
    enqueue = q._enqueue

    def lost(*args):
        enqueue(*args)
        raise ConnectionError

    monkeypatch.setattr(q, "_enqueue", lost)
    reply = post(sci, "uncertain")
    jid = sci.get("/receipts/parse", headers={"Idempotency-Key": "uncertain"}).json()["task_id"]
    assert reply.json()["task_id"] == jid
    assert (q.root / jid / "source").exists()
    monkeypatch.setattr(q, "_enqueue", enqueue)
    assert post(sci, "uncertain").json()["task_id"] == jid
    assert q.db.zcard(q.prefix + "normal") == 1


def test_no_ack_without_receipt(gateway, monkeypatch):
    from redis import ConnectionError

    q, _, _, jjj = gateway

    def disconnected(*args):
        raise ConnectionError

    monkeypatch.setattr(q, "_enqueue", disconnected)
    assert post(jjj, "missing", "two_stage", urgent=True).status_code == 503
    assert q.db.zcard(q.prefix + "urgent") == 0


def test_outage_without_alternative_and_missing_result(gateway, monkeypatch):
    from src.cluster.queue import Unavailable

    q, d, sci, _ = gateway
    jid = post(sci, "timeout").json()["task_id"]
    job = q.claim(d.nodes.nodes)

    def offline(*args, **kwargs):
        raise Unavailable

    monkeypatch.setattr(d.nodes, "client", offline)
    job = q.update(job, offline=time.time() - d.nodes.outage - 1)
    assert d.advance(job)["state"] == "FAILURE"
    assert q.db.hlen(q.prefix + "active") == 0
    assert (
        sci.post(
            "/tasks/" + jid + "/resume?generation=9", headers={"Idempotency-Key": "bad"}
        ).status_code
        == 409
    )
    jid = post(sci, "unavailable").json()["task_id"]
    q.update(q.claim(d.nodes.nodes), state="SUCCESS", remote=str(uuid4()))
    assert sci.get("/tasks/" + jid + "/result").status_code == 503
    assert sci.get("/mineru/task/" + jid).status_code == 503


def test_cli_dispatcher_restart_with_accepted_work(lab, tmp_path):
    from test_shared_parse_redis import _stop, _wait_until
    from src.cluster.queue import Queue

    cfg, _, _ = lab
    token = secrets.token_hex(24)
    policy = dict(name="sci", modes=["parse"], urgent=False, window=12, max_bytes=500000)
    settings = dict(cfg, namespace="parse-lab-" + uuid4().hex, clients={token: policy})
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    q = Queue(settings)
    children = []
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with (
        (tmp_path / "cli.log").open("wb") as log,
        httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            timeout=10,
        ) as client,
    ):

        def start(*args):
            p = subprocess.Popen(
                [sys.executable, "-m", "src.cluster", "--config", str(path), *args],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            children.append(p)
            return p

        def up():
            try:
                return client.get("/health").is_success
            except httpx.HTTPError:
                return False

        try:
            start("api", "--port", str(port))
            assert _wait_until(up, 15)
            jobs = [post(client, str(i)).json()["task_id"] for i in range(12)]
            p = start("dispatch")
            assert _wait_until(lambda: any(q.get(j).get("remote") for j in jobs), 15)
            p.kill()
            p.wait(timeout=5)
            start("dispatch")
            assert _wait_until(lambda: all(q.get(j)["state"] == "SUCCESS" for j in jobs), 35)
            assert {q.get(j)["node"] for j in jobs} == {"alpha", "beta"}
            for j in jobs:
                assert "Controlled example" in client.get("/tasks/" + j + "/result").json()["txt"]
            assert not q.db.hlen(q.prefix + "active")
            assert not q.db.scard(q.prefix + "window:sci")
        finally:
            _stop(children)
            q.db.close()


@pytest.mark.parametrize("path", ["mineru", "mineru_with_images", "two_stage"])
def test_gateway_rejects_mismatched_html_pdf_without_spooling(gateway, path):
    q, _, _, jjj = gateway
    resp = jjj.post(
        f"/{path}/task",
        files={"file": ("fake.pdf", b"<!DOCTYPE html><html>error</html>", "application/pdf")},
        headers={"Idempotency-Key": f"bad-{path}"},
        data={"tier": "advanced", "priority": "urgent"},
    )
    assert resp.status_code == 400
    assert "HTML" in resp.json()["detail"]
    assert list(q.root.glob("*/source")) == []
    assert q.db.scard(q.prefix + "window:jjj") == 0


def test_invalid_input_failure_does_not_failover(gateway, monkeypatch):
    q, d, sci, _ = gateway
    for n in d.nodes.nodes:
        d.probe(n)
    jid = post(sci, "bad-input").json()["task_id"]
    job = d.advance(q.claim(d.healthy()))
    client = d.nodes.client(job)
    real_get = client.get

    def fake_status(url, **kwargs):
        if url.endswith("/status"):
            return httpx.Response(
                200,
                json={
                    "task_id": job["remote"],
                    "state": "FAILURE",
                    "stage": "parse",
                    "error": "InvalidInputError: file_corrupted",
                    "error_kind": "InvalidInput",
                },
                request=httpx.Request("GET", "http://node" + url),
            )
        return real_get(url, **kwargs)

    monkeypatch.setattr(client, "get", fake_status)
    done = d.advance(job)
    assert done["state"] == "FAILURE"
    assert done["error"] == "InvalidInput"
    assert done["generation"] == 0
    assert q.db.hlen(q.prefix + "active") == 0
    assert job["node"] in d.healthy()


def test_node_failure_reprobes_and_fails_over_once(gateway, monkeypatch):
    from test_shared_parse_redis import _wait_until

    q, d, sci, _ = gateway
    for n in d.nodes.nodes:
        d.probe(n)
    jid = post(sci, "node-onnx-missing").json()["task_id"]
    first = d.advance(q.claim(d.healthy()))
    bad_node = first["node"]
    bad_client = d.nodes.client(first)
    real_get = bad_client.get

    def broken_node_get(url, **kwargs):
        if url == "/ready":
            return httpx.Response(
                503,
                json={"status": "not_ready", "mineru_vlm": "healthy", "mineru_onnx": "missing"},
                request=httpx.Request("GET", "http://node/ready"),
            )
        if url.endswith("/status"):
            return httpx.Response(
                200,
                json={
                    "task_id": first["remote"],
                    "state": "FAILURE",
                    "stage": "parse",
                    "error": "FileNotFoundError: missing onnx",
                },
                request=httpx.Request("GET", "http://node" + url),
            )
        return real_get(url, **kwargs)

    monkeypatch.setattr(bad_client, "get", broken_node_get)
    retried = d.advance(first)
    assert bad_node not in d.healthy()
    assert retried["id"] == jid and retried["generation"] == 1 and retried["state"] == "PENDING"
    second = d.advance(q.claim(d.healthy()))
    assert second["node"] != bad_node
    assert _wait_until(lambda: d.advance(q.get(jid))["state"] == "SUCCESS", 15)
    assert sci.get("/tasks/" + jid + "/result").is_success

    # A second NodeFailure on generation 1 must terminate instead of retrying forever.
    jid2 = post(sci, "double-fail").json()["task_id"]
    g1 = q.update(q.claim(d.healthy()), generation=1, remote=str(uuid4()))
    c2 = d.nodes.client(g1)
    real_get2 = c2.get

    def always_fail(url, **kwargs):
        if url.endswith("/status"):
            return httpx.Response(
                200,
                json={
                    "task_id": g1["remote"],
                    "state": "FAILURE",
                    "stage": "parse",
                    "error": "RuntimeError: crashed",
                },
                request=httpx.Request("GET", "http://node" + url),
            )
        return real_get2(url, **kwargs)

    monkeypatch.setattr(c2, "get", always_fail)
    terminal = d.advance(g1)
    assert terminal["state"] == "FAILURE"
    assert terminal["error"] == "NodeFailure"
    assert terminal["generation"] == 1
