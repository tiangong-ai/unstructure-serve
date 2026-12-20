"""Opt-in SCI sidecar for normalized MinerU content. Legacy API is unchanged."""

from src.services.content_projection import project_legacy_content


def project_structure(content: list[dict]) -> list[dict]:
    result = []
    for index, item in enumerate(content):
        kind = item["type"]
        if kind == "page_number":
            continue
        rows = project_legacy_content([item], chunk_type=True)
        if not rows and kind != "image":
            continue
        row = rows[0] if rows else {"text": "", "page_number": item["page_idx"] + 1}
        row.update(type=row.get("type", kind), source_index=index)
        if item.get("origin") == "pdf_image_text":
            row["origin"] = item["origin"]
        for name in ("bbox", "page_size", "bbox_normalized", "text_level"):
            if name in item:
                row[name] = item[name]
        if kind == "list":
            row["items"] = item.get("list_items") or []
            row["sub_type"] = item.get("sub_type")
        elif kind == "table":
            row["table"] = {
                k: item.get(k) for k in ("table_body", "table_caption", "table_footnote")
            }
        elif kind == "image":
            row["has_text"] = bool(row["text"].strip())
        result.append(row)
    return result
