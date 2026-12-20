"""Opt-in loopback client for an isolated, real MinerU cluster. Never reads production files."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import statistics
import time
from uuid import uuid4

import httpx

CASES = ("article", "columns", "scan", "long")


def validate(body, job):
    if body.get("task_id") != job or body.get("state") != "SUCCESS":
        raise ValueError("Unexpected task identity or state")
    result = body["result"]
    blocks = result["result"]
    if not isinstance(result.get("txt"), str) or not isinstance(blocks, list) or not blocks:
        raise ValueError("Missing text or blocks")
    for b in blocks:
        if (
            not isinstance(b.get("text"), str)
            or type(b.get("page_number")) is not int
            or b["page_number"] < 1
        ):
            raise ValueError("Invalid text or source page")
    return blocks


def wait_for_capacity(path):
    # A separate read-only observer writes an atomic sample. Stale or missing
    # data must never be interpreted as permission to increase concurrency.
    for _ in range(45):
        stamp, waiting, peak, total = json.loads(path.read_bytes())
        if 0 <= time.time() - stamp < 6 and waiting == 0 and 0 <= peak <= 9 and 0 <= total < 56:
            return
        time.sleep(2)
    raise TimeoutError("Insufficient inference capacity")


def sample(case):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader
    from PIL import Image, ImageDraw, ImageFont

    stream = BytesIO()
    height = 2380 if case == "long" else 842
    pages = {"article": 3, "columns": 2, "scan": 1, "long": 1, "short": 1}[case]
    pdf = Canvas(stream, pagesize=(595, height), invariant=1)
    for page in range(1, pages + 1):
        pdf.setFont("Helvetica", 9)
        pdf.drawString(40, height - 23, "Journal of controlled measurements    |    Vol. 9    2026")
        pdf.drawRightString(550, 25, f"Page {page}")
        for section in range(3 if case == "long" else 1):
            top = height - 65 - section * 760
            pdf.setFont("Helvetica-Bold", 19)
            pdf.drawString(
                40,
                top,
                (
                    "Analysis of variation in sensor networks"
                    if page == 1 and section == 0
                    else "Results and discussion"
                ),
            )
            pdf.setFont("Helvetica-Bold", 13)
            pdf.drawString(40, top - 36, f"{page+section}. Experimental observations")
            if case == "scan":
                img = Image.new("RGB", (1300, 1540), "white")
                draw = ImageDraw.Draw(img)
                font = ImageFont.truetype("DejaVuSans.ttf", 27)
                for i in range(32):
                    draw.text(
                        (10, i * 46),
                        f"Station {i+1} reported a mean value of {12+i/3:.2f} under controlled sampling conditions.",
                        font=font,
                        fill="black",
                    )
                pdf.drawImage(ImageReader(img), 40, 65, width=512, height=608)
                continue
            pdf.setFont("Times-Roman", 11)
            if case == "short":
                for i in range(12):
                    pdf.drawString(
                        40,
                        top - 60 - 16 * i,
                        f"At station {i+1}, the average signal was {i/3:.2f} units. A repeated measurement confirmed the initial reading.",
                    )
                pdf.setFont("Helvetica-Bold", 13)
                pdf.drawString(40, top - 275, "2. Discussion and conclusions")
                pdf.setFont("Times-Roman", 11)
                for i in range(16):
                    pdf.drawString(
                        40,
                        top - 310 - 15 * i,
                        f"The observed value for period {i+1} followed the same trend across independent calibration experiments.",
                    )
            elif case == "columns":
                for column in range(2):
                    for i in range(38):
                        pdf.drawString(
                            40 + 260 * column,
                            top - 64 - i * 15,
                            f"Sample {i+39*column}: measured signal {i+page:.1f} at station {column+1}.",
                        )
            else:
                for i in range(14):
                    pdf.drawString(
                        40,
                        top - 62 - i * 15,
                        f"At station {i+1}, the average signal was {i+page+section/10:.2f} units. A second measurement confirmed this value.",
                    )
                pdf.setFont("Helvetica-Bold", 11)
                pdf.drawString(40, top - 292, "Table 1. Variation by sample and observation time")
                for row in range(10):
                    y = top - 320 - row * 22
                    pdf.line(40, y + 15, 538, y + 15)
                    pdf.setFont("Helvetica-Bold" if not row else "Helvetica", 10)
                    for col, value in enumerate(
                        ("Site", "Mean", "Hours", "Error")
                        if row == 0
                        else (row, row + page, row * 12, round(row * 0.01, 2))
                    ):
                        pdf.drawString(45 + 125 * col, y, str(value))
                pdf.line(40, y - 7, 538, y - 7)
                pdf.drawString(
                    40,
                    y - 38,
                    "The observed variation was consistent with the expected response of the instrument.",
                )
                pdf.drawString(40, y - 67, "The fitted regression equation is given below.")
                pdf.setFont("Times-Italic", 15)
                pdf.drawCentredString(290, y - 99, "y = 2.35 x + 1.26")
        pdf.showPage()
    pdf.save()
    return stream.getvalue(), pages


def run(base, token, out, cases, parallel, gate):
    if base != "http://127.0.0.1:27750" or not 1 <= parallel <= 4 or gate is None:
        raise ValueError("Use the guarded loopback lab")
    inputs = {case: sample(case) for case in set(cases)}
    with httpx.Client(
        base_url=base, headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=25
    ) as client:

        def one(pair):
            i, case = pair
            raw, pages = inputs[case]
            gate()
            tick = time.monotonic()
            response = client.post(
                "/mineru/task?chunk_type=true&return_txt=true",
                files={"file": (case + ".pdf", raw, "application/pdf")},
                data={"priority": "normal", "tier": "advanced"},
                headers={"Idempotency-Key": str(uuid4())},
            )
            response.raise_for_status()
            job = response.json()["task_id"]
            while True:
                res = client.get("/mineru/task/" + job)
                res.raise_for_status()
                body = res.json()
                if body.get("state") == "SUCCESS":
                    break
                if body.get("state") not in ("PENDING", "STARTED") or time.monotonic() - tick > 300:
                    raise RuntimeError(f"Unexpected result: {res.status_code}, {body.get('state')}")
                time.sleep(0.25)
            duration = time.monotonic() - tick
            blocks = validate(body, job)
            (out / f"{i:02d}-{case}.json").write_bytes(res.content)
            return dict(
                case=case,
                seconds=round(duration, 3),
                pages=pages,
                blocks=len(blocks),
                typed=sum(b.get("type") is not None for b in blocks),
                last=max(b["page_number"] for b in blocks),
                hash=hashlib.sha256(raw).hexdigest(),
            )

        start = time.monotonic()
        with ThreadPoolExecutor(parallel) as pool:
            rows = list(pool.map(one, enumerate(cases)))
        elapsed = time.monotonic() - start
        summary = dict(
            n=len(rows),
            concurrency=parallel,
            seconds=round(elapsed, 2),
            docs_per_min=round(60 * len(rows) / elapsed, 2),
            pages_per_min=round(60 * sum(r["pages"] for r in rows) / elapsed, 2),
            median=round(statistics.median(r["seconds"] for r in rows), 2),
            max=round(max(r["seconds"] for r in rows), 2),
            untyped=sum(not r["typed"] for r in rows),
        )
        (out / "summary.json").write_text(json.dumps(dict(summary=summary, rows=rows)))
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--parallel", type=int, choices=[1, 2, 3, 4], required=True)
    parser.add_argument("--batch", choices=["mixed", "short", "long"], default="mixed")
    parser.add_argument("--headroom", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    config = json.loads(args.config.read_text())
    if args.config.stat().st_mode & 0o077 or not config["storage"]["bucket"].startswith(
        "parse-lab-"
    ):
        parser.error("Use a disposable lab")
    key = next(k for k, v in config["clients"].items() if v["name"] == "sci" and not v["urgent"])
    args.out.mkdir(mode=0o700)
    cases = {"mixed": CASES, "short": ["short"] * 6, "long": ["long"]}[args.batch]
    print(
        run(
            "http://127.0.0.1:27750",
            key,
            args.out,
            cases,
            args.parallel,
            lambda: wait_for_capacity(args.headroom),
        )
    )
