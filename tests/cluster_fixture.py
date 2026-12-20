"""Synthetic PDF fixture. Replaces only SDK extraction and model calls in lab processes."""

from io import BytesIO
from pathlib import Path


def document(pages=2):
    from reportlab.pdfgen import canvas

    stream = BytesIO()
    pdf = canvas.Canvas(stream, invariant=1)
    for i in range(pages):
        pdf.drawString(60, 750, f"Controlled example page {i+1}")
        for row in range(60):
            pdf.drawString(65, 710 - 10 * row, f"Table {row} - sample {row*37+i}")
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


def extract(source, output, *, backend):
    import pypdfium2 as pdfium
    from src.services.parse_capacity import parse_slot

    root = Path(output) / "artifacts"
    root.mkdir(parents=True)
    (root / "middle_json.json").write_text("{}")
    items = []
    with parse_slot(), pdfium.PdfDocument(str(source)) as doc:
        for i, page in enumerate(doc):
            text = page.get_textpage().get_text_bounded()
            page.render().to_pil().save(root / f"{i}.png")
            heading, _, body = text.partition("\n")
            items.extend(
                [
                    dict(type="text", text=heading.strip(), text_level=1, page_idx=i),
                    dict(type="text", text=body, page_idx=i),
                    dict(type="image", img_path=f"{i}.png", img_caption=[f"Chart {i}"], page_idx=i),
                ]
            )
    return items, str(root), None


def describe(path, *args, **kwargs):
    from PIL import Image

    with Image.open(path) as image:
        image.verify()
    return "Verified test figure " + Path(path).stem


def main():
    import os
    import sys

    if os.environ.get("CLUSTER_TEST_CHILD") != "1":
        raise RuntimeError("Only run from the isolated cluster lab")
    if sys.argv[1] == "api":
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse
        import uvicorn
        from src.routers import (
            mineru_task_router,
            mineru_with_images_task_router,
            two_stage_router,
            job_router,
        )

        app = FastAPI()

        @app.middleware("http")
        async def auth(request: Request, call_next):
            if request.headers.get("authorization") != "Bearer " + os.environ["LAB_KEY"]:
                return JSONResponse({}, 401)
            return await call_next(request)

        @app.get("/ready")
        def ready():
            return {"status": "ready"}

        for module in (
            mineru_task_router,
            mineru_with_images_task_router,
            two_stage_router,
            job_router,
        ):
            app.include_router(module.router)
        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), access_log=False)
        return

    from src.services import durable_pipeline as dp, shared_parse
    from src.services.shared_parse_app import celery_app

    dp._parse_input = extract
    dp.vision_completion = describe

    @celery_app.task(name="lab.finish", ignore_result=True, shared=False)
    def finish(ref):
        if dp.store.read_job(ref["job_id"])["mode"] != "two-stage":
            return dp.finish_durable_job(ref)
        for seq in dp.pending_vision(ref, limit=500):
            dp.run_vision({**ref, "seq": seq})
        return dp.assemble(ref)

    def follow(record):
        return finish.delay({"job_id": record["job_id"], "generation": record["generation"]})

    shared_parse._publish_followup = follow
    celery_app.worker_main(
        [
            "worker",
            "--pool=solo",
            "--concurrency=1",
            "--prefetch-multiplier=1",
            "--hostname=" + sys.argv[2] + "@%h",
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
        ]
    )


if __name__ == "__main__":
    main()
