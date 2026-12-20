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
