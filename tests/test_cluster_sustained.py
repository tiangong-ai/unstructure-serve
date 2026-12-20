import json
import time
import pytest
import cluster_sustained as load


def test_admission_requires_recent_observation(tmp_path):
    path = tmp_path / "state"
    assert not load.gated(path)
    path.write_text("[")
    assert not load.gated(path)
    now = time.time()
    good = [now, 0, 9, 55, 12, 75, 75, 0, 3, 6, 68, 170, 1, 1]
    path.write_text(json.dumps(good))
    assert load.gated(path)
    for ix, value in [
        (0, now - 6),
        (0, now + 5),
        (1, 1),
        (1, None),
        (1, False),
        (2, 10),
        (3, 56),
        (5, 76),
        (5, -1),
        (6, 76),
        (7, 1),
        (8, 4),
        (9, 5),
        (11, 169),
        (11, float("inf")),
        (12, 0),
        (13, 0),
    ]:
        changed = good.copy()
        changed[ix] = value
        path.write_text(json.dumps(changed))
        assert not load.gated(path)
    path.write_text("[]")
    assert not load.gated(path)


def test_window_never_credits_late_results():
    rows = [
        dict(end=32, begin=3, wait=3, pages=4),
        dict(end=60, begin=15, wait=2, pages=3),
        dict(end=65, begin=20, wait=2, pages=11),
    ]
    s = load.summarize(rows, 60, 72)
    assert s["window_docs"] == 2 and s["docs_per_min"] == 2 and s["pages_per_min"] == 7
    assert s["drained_pages"] == 18 and s["drained_pages_per_min"] == 15
    assert s["p95"] == 45 and s["admission_wait"] == 7
    with pytest.raises(RuntimeError):
        load.summarize([], 60, 90)


def test_input_refuses_symlink_and_unreviewed_metadata(tmp_path, monkeypatch):
    from reportlab.pdfgen.canvas import Canvas

    monkeypatch.setattr(load, "ORDER", (1,))
    pdf = tmp_path / "input.pdf"
    doc = Canvas(str(pdf))
    doc.setAuthor("Test Author")
    doc.showPage()
    doc.save()
    path = tmp_path / "paper01.pdf"
    path.symlink_to(pdf)
    with pytest.raises(ValueError, match="Invalid fixture"):
        load.samples(tmp_path)
    path.unlink()
    pdf.rename(path)
    with pytest.raises(ValueError, match="sanitization"):
        load.samples(tmp_path)


def test_limits_before_reading_config(tmp_path):
    for parallel, seconds in [(3, 900), (13, 900), (6, 0), (4, 3600)]:
        with pytest.raises(ValueError, match="limits"):
            load.exercise(tmp_path, "trial", parallel, seconds)
