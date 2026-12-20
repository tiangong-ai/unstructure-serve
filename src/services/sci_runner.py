"""Dedicated SDK for normal SCI PDF jobs. Never load the two SDKs together."""

from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys

PROFILE = "mineru-4.4.6/sci-v2"
VERSIONS = {"mineru": "4.4.6", "docvortex": "0.8.13", "mineru-vl-utils": "2.0.9"}


def selected(record):
    """The gateway forwards the multipart basename unchanged and fingerprints it."""
    opts = record["options"]
    return (
        record["mode"] == "parse"
        and opts.get("priority", "normal") == "normal"
        and opts.get("backend") == "advanced"
        and opts.get("chunk_type") is True
        and opts.get("return_txt") is True
        and bool(record.get("source_sha256"))
        and record.get("source") == f"input/sci-v2-{record['source_sha256']}.pdf"
    )


def parse_isolated(source, output, *, backend):
    # This runs inside the existing supervised parse process group.
    if backend != "advanced":
        raise ValueError("Invalid SCI tier")
    project = Path(__file__).resolve().parents[2]
    python = project / ".venv-sci446/bin/python"
    output = Path(output).resolve()
    env = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(name, None)
    env.update(MINERU_LONG_PAGE_PAGINATION="off", PYTHONNOUSERSITE="1")
    subprocess.run(
        [
            str(python),
            "-B",
            "-m",
            "src.services.sci_runner",
            str(Path(source).resolve()),
            str(output),
        ],
        cwd=project,
        env=env,
        check=True,
    )
    result = json.loads((output / "sci446.json").read_bytes())
    if result["versions"] != VERSIONS:
        raise RuntimeError("Invalid SCI SDK")
    folder = (output / result["directory"]).resolve()
    if not folder.is_relative_to(output) or not (folder / "middle_json.json").is_file():
        raise RuntimeError("Invalid SCI artifacts")
    return result["content"], str(folder), None


def main(source, output):
    actual = {name: version(name) for name in VERSIONS}
    if actual != VERSIONS or os.environ.get("MINERU_LONG_PAGE_PAGINATION") != "off":
        raise RuntimeError("SCI SDK or physical page profile mismatch")
    from src.services.mineru_service_full import parse_doc

    content, folder, _ = parse_doc([source], output / "artifacts", tier="advanced")
    if not content:
        raise ValueError("No structured evidence")
    result = dict(versions=actual, directory=str(Path(folder).relative_to(output)), content=content)
    (output / "sci446.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
