import json
import time

import pytest

from cluster_acceptance import sample, validate, wait_for_capacity, run


def test_loopback_guard(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        run("https://example.invalid", "", tmp_path, ["short"], 1, lambda: None)
    with pytest.raises(ValueError):
        run("http://127.0.0.1:27750", "", tmp_path, ["short"], 1, None)
    metric = tmp_path / "headroom"
    monkeypatch.setattr(time, "sleep", lambda _: None)
    for age, wait, peak, total in [(9, 0, 0, 0), (0, 1, 1, 1), (0, 0, 10, 10), (0, 0, 8, 56)]:
        metric.write_text(json.dumps([time.time() - age, wait, peak, total]))
        with pytest.raises(TimeoutError):
            wait_for_capacity(metric)
    metric.write_text(json.dumps([time.time(), 0, 9, 55]))
    wait_for_capacity(metric)


def test_content_contract():
    block = dict(text="Example", page_number=1, type="title")
    body = dict(task_id="abc", state="SUCCESS", result=dict(result=[block], txt="Example"))
    assert validate(body, "abc") == [block]
    with pytest.raises(ValueError):
        validate(body, "def")
    for invalid in (None, False, 0, -1):
        block["page_number"] = invalid
        with pytest.raises(ValueError):
            validate(body, "abc")


@pytest.mark.parametrize("case,pages", [("short", 1), ("article", 3), ("columns", 2), ("long", 1)])
def test_repeatable_input(case, pages):
    import pypdfium2

    raw, n = sample(case)
    assert sample(case)[0] == raw and n == pages
    with pypdfium2.PdfDocument(raw) as doc:
        assert len(doc) == pages
