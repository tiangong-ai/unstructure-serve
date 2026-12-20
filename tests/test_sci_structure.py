from copy import deepcopy

from src.services.content_projection import project_legacy_content
from src.services.sci_structure import project_structure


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
