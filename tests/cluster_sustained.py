"""Opt-in, bounded rolling load for pre-sanitized PDFs on an isolated loopback cluster."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from uuid import UUID, uuid4

import httpx
import pypdfium2 as pdfium
from cluster_acceptance import validate

ORDER = (11, 4, 9, 6, 3, 8)


def samples(directory):
    result = []
    for pages in ORDER:
        path = directory / f"paper{pages:02d}.pdf"
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 40_000_000:
            raise ValueError("Invalid fixture")
        blob = path.read_bytes()
        with pdfium.PdfDocument(blob) as pdf:
            if len(pdf) != pages or any(
                pdf.get_metadata_value(x) for x in ("Title", "Author", "Subject", "Keywords")
            ):
                raise ValueError("Check page count and sanitization")
        result.append((pages, blob, hashlib.sha256(blob).hexdigest()))
    return result


def gated(path):
    # The observer publishes the last field only after checking GPU, CPU,
    # urgent queue and the health of the production submit/finalize services.
    try:
        sample = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    if not isinstance(sample, list) or len(sample) != 14:
        return False
    if any(type(value) not in (int, float) or not 0 <= value < math.inf for value in sample):
        return False
    (
        stamp,
        wait,
        peak,
        total,
        _,
        cpu_a,
        cpu_b,
        urgent,
        normal,
        active,
        _,
        published,
        safe,
        allowed,
    ) = sample
    return (
        0 <= time.time() - stamp < 5
        and wait == urgent == 0
        and 0 <= peak <= 9
        and 0 <= total < 56
        and 0 <= cpu_a < 76
        and 0 <= cpu_b < 76
        and 0 <= normal < 4
        and active == 6
        and published >= 170
        and safe == allowed == 1
    )


def summarize(rows, seconds, elapsed):
    """Report fixed-window completions separately from the final queue drain."""
    if not rows or elapsed <= 0:
        raise RuntimeError("No completed documents")
    window = [r for r in rows if r["end"] <= seconds]
    latencies = sorted(r["end"] - r["begin"] for r in rows)
    pages = sum(r["pages"] for r in window)
    return dict(
        window_docs=len(window),
        window_pages=pages,
        docs_per_min=round(60 * len(window) / seconds, 2),
        pages_per_min=round(60 * pages / seconds, 2),
        drained_docs=len(rows),
        drained_pages=sum(r["pages"] for r in rows),
        drained_pages_per_min=round(60 * sum(r["pages"] for r in rows) / elapsed, 2),
        p95=round(latencies[math.ceil(len(rows) * 0.95) - 1], 2),
        p50=round(latencies[math.ceil(len(rows) * 0.50) - 1], 2),
        admission_wait=round(sum(r["wait"] for r in rows), 2),
    )


def exercise(base, group, parallel, seconds, once=False):
    if not 4 <= parallel <= 12 or not 60 <= seconds <= 1800:
        raise ValueError("Invalid lab limits")
    cfg = base / "two.json"
    data = json.loads(cfg.read_bytes())
    if cfg.stat().st_mode & 0o077 or not data["storage"]["bucket"].startswith("parse-lab-"):
        raise ValueError("Use a private disposable lab")
    key = next(k for k, v in data["clients"].items() if v["name"] == "sci" and not v["urgent"])
    inputs = samples(base / "papers")
    out = base / group
    if not group.isalnum() or out.parent != base:
        raise ValueError("Invalid group")
    out.mkdir(mode=0o700)
    lock = threading.Lock()
    stop = threading.Event()
    start = time.monotonic()
    clock = time.time()
    deadline = start + seconds
    counter = 0

    def record(**fields):
        with lock, (out / "results.jsonl").open("a") as f:
            print(json.dumps(fields), file=f)

    (out / "start").write_text(json.dumps([clock, parallel, seconds]))
    with httpx.Client(
        base_url="http://127.0.0.1:27750",
        trust_env=False,
        timeout=45,
        headers={"Authorization": "Bearer " + key},
    ) as client:

        def lane():
            nonlocal counter
            try:
                while time.monotonic() < deadline and not stop.is_set():
                    ready = time.monotonic()
                    while not gated(base / "obs") or (base / "pause").exists():
                        if stop.wait(0.5) or time.monotonic() >= deadline:
                            return
                        if time.monotonic() - ready > 200:
                            raise TimeoutError("admission")
                    with lock:
                        if (
                            stop.is_set()
                            or time.monotonic() >= deadline
                            or (once and counter >= len(inputs))
                        ):
                            return
                        i = counter
                        counter += 1
                    pages, raw, digest = inputs[i % len(inputs)]
                    ts = time.monotonic()
                    res = client.post(
                        "/mineru/task?chunk_type=true&return_txt=true",
                        files={"file": (f"sample{i}.pdf", raw, "application/pdf")},
                        data={"priority": "normal", "tier": "advanced"},
                        headers={"Idempotency-Key": uuid4().hex},
                    )
                    res.raise_for_status()
                    job = str(UUID(res.json()["task_id"]))
                    while True:
                        if time.monotonic() - ts > 1260:
                            raise TimeoutError("completion")
                        status = client.get("/tasks/" + job + "/status")
                        status.raise_for_status()
                        state = status.json()["state"]
                        if state == "SUCCESS":
                            break
                        if state not in ("PENDING", "STARTED"):
                            raise ValueError("Unexpected task state")
                        time.sleep(0.6)
                    res = client.get("/mineru/task/" + job)
                    res.raise_for_status()
                    body = res.json()
                    blocks = validate(body, job)
                    if not any(b.get("type") is not None for b in blocks) or any(
                        b["page_number"] > pages for b in blocks
                    ):
                        raise ValueError("Incompatible SCI output")
                    done = time.monotonic()
                    (out / f"{i:04}.json").write_bytes(res.content)
                    record(
                        i=i,
                        wait=round(ts - ready, 3),
                        begin=round(ts - start, 3),
                        end=round(done - start, 3),
                        pages=pages,
                        typed=sum(b.get("type") is not None for b in blocks),
                        blocks=len(blocks),
                        last=max(b["page_number"] for b in blocks),
                        source=digest,
                        payload=hashlib.sha256(
                            json.dumps(body["result"], sort_keys=True).encode()
                        ).hexdigest(),
                    )
            except Exception:
                stop.set()
                raise

        with ThreadPoolExecutor(parallel) as workers:
            futures = [workers.submit(lane) for _ in range(parallel)]
            for f in as_completed(futures):
                f.result()
    elapsed = time.monotonic() - start
    if counter == 0:
        raise RuntimeError("No documents admitted")
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    if len(rows) != counter or (once and counter != len(inputs)):
        raise RuntimeError("Incomplete sample set")
    (out / "summary.json").write_text(json.dumps(summarize(rows, seconds, elapsed)))
    (out / "end").write_text(json.dumps([time.time(), elapsed, counter]))
    print("completed", group, counter, round(elapsed, 2), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--group", required=True)
    p.add_argument("--parallel", type=int, required=True)
    p.add_argument("--seconds", type=int, default=900)
    p.add_argument("--once", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    exercise(args.lab, args.group, args.parallel, args.seconds, args.once)
