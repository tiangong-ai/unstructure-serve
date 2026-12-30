from copy import deepcopy

from src.services.content_projection import project_legacy_content
from src.services.sci_structure import project_structure
from src.services.sci_runner import preserve_image_rows, selected


def test_numeric_rows_inside_image_are_preserved_without_guessing_headers(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    source = tmp_path / "example.pdf"
    page = Canvas(str(source), pagesize=(400, 400))
    lines = [f"Series {n} {n + 100}" for n in range(10, 15)]
    for i, line in enumerate(lines):
        page.drawString(20, 350 - i * 20, line)
    page.drawString(20, 40, "outside")
    page.save()
    item = dict(type="image", bbox=[10, 20, 240, 150], page_idx=0, img_caption=["Plot"])
    content = preserve_image_rows(source, [item])
    assert content[0] == item
    row = project_structure(content)[1]
    assert row["type"] == "text" and row["origin"] == "pdf_image_text"
    assert row["text"].splitlines() == lines
    assert row["page_number"] == 1
    covered = dict(item, img_caption=lines)
    assert preserve_image_rows(source, [covered]) == [covered]
    normalized = dict(item, bbox_normalized=True)
    assert preserve_image_rows(source, [normalized]) == [normalized]


def test_only_versioned_normal_pdf_with_correct_digest():
    opts = dict(backend="advanced", priority="normal", chunk_type=True, return_txt=True)
    sha = "0" * 64
    record = dict(mode="parse", source_sha256=sha, source=f"input/sci-v2-{sha}.pdf", options=opts)
    assert selected(record)
    assert not selected(dict(record, source_sha256="1" * 64))
    assert not selected(dict(record, source="input/original.pdf"))
    assert not selected(dict(record, mode="images"))
    assert not selected(dict(record, options=dict(opts, priority="urgent")))


def test_projection_preserves_legacy_evidence_and_omits_paths():
    content = [
        dict(type="text", text_level=1, text="Section", page_idx=0),
        dict(type="page_number", text="i", page_idx=0),
        dict(type="list", list_items=["a", "b"], page_idx=0, bbox=[1, 2, 3, 4]),
        dict(type="image", img_path="private", page_idx=1),
        dict(type="table", table_body="<table></table>", page_idx=1),
        dict(type="equation", text="x+y", page_idx=1),
        dict(type="image", img_caption=["caption"], page_idx=1),
    ]
    original = deepcopy(content)
    before = project_legacy_content(content, chunk_type=True)
    result = project_structure(content)
    assert [r["text"] for r in result if r["text"]] == [r["text"] for r in before]
    assert content == original
    assert [r["type"] for r in result] == ["title", "list", "image", "table", "equation", "image"]
    assert [r["source_index"] for r in result] == [0, 2, 3, 4, 5, 6]
    assert result[1]["items"] == ["a", "b"]
    assert result[1]["bbox"] == [1, 2, 3, 4]
    assert result[2]["page_number"] == 2 and not result[2]["has_text"]
    assert result[-1]["has_text"]
    assert all("img_path" not in b for b in result)


def test_unified_sci_parse_enforces_physical_pagination_and_wire_contract(monkeypatch, tmp_path):
    from reportlab.pdfgen.canvas import Canvas
    from src.services import mineru_service_full, sci_runner

    source = tmp_path / "sci.pdf"
    page = Canvas(str(source), pagesize=(400, 400))
    page.drawString(20, 350, "SCI body line")
    page.save()

    out_dir = tmp_path / "out"
    artifacts_dir = out_dir / "artifacts" / "advanced"

    def fake_parse_doc(paths, target_dir, *, tier):
        assert paths == [source.resolve()]
        assert tier == "advanced"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        (artifacts_dir / "middle_json.json").write_text("{}", encoding="utf-8")
        return (
            [
                {"type": "text", "text_level": 1, "text": "Intro", "page_idx": 0},
                {"type": "text", "text": "Body", "page_idx": 0},
            ],
            str(artifacts_dir),
            None,
        )

    monkeypatch.setattr(mineru_service_full, "parse_doc", fake_parse_doc)
    monkeypatch.setenv("MINERU_LONG_PAGE_PAGINATION", "auto")
    try:
        sci_runner.parse_isolated(source, out_dir, backend="advanced")
        raise AssertionError("Expected RuntimeError when pagination is not off")
    except RuntimeError as exc:
        assert "MINERU_LONG_PAGE_PAGINATION=off" in str(exc)

    monkeypatch.setenv("MINERU_LONG_PAGE_PAGINATION", "off")
    content, folder, txt = sci_runner.parse_isolated(source, out_dir, backend="advanced")
    assert txt is None
    assert folder == str(artifacts_dir.resolve())
    rows = [b for b in project_structure(content) if b["text"].strip()]
    assert sci_runner.PROFILE == "mineru-4.4.6/sci-v2"
    assert [r["page_number"] for r in rows] == [1, 1]
    assert all(r["type"] for r in rows)
