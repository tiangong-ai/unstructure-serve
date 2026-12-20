"""Opt-in local lab. Use only a child Redis process and private test node directories."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile


def main():
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        project = Path(__file__).resolve().parents[1]
        shutil.copyfile(project / "pyproject.toml", root / "pyproject.toml")
        shutil.copytree(
            project / "src",
            root / "src",
            ignore=shutil.ignore_patterns("__pycache__", ".env", ".secrets"),
        )
        (root / "tests").mkdir()
        for name in (
            "conftest.py",
            "test_cluster.py",
            "cluster_fixture.py",
            "test_shared_parse_redis.py",
        ):
            shutil.copyfile(project / "tests" / name, root / "tests" / name)
        (root / ".secrets").mkdir()
        shutil.copyfile(project / "deploy/secrets.example.toml", root / ".secrets/secrets.toml")
        env = dict(
            PATH=os.environ["PATH"],
            HOME=temp,
            PYTHONPATH=temp,
            PYTHON_DOTENV_DISABLED="1",
            MINERU_TELEMETRY_DISABLED="1",
            CLUSTER_TEST_CHILD="1",
            VISION_PROVIDER_CHOICES="vllm",
            VLLM_BASE_URL="http://127.0.0.1:1/v1",
            VLLM_API_KEY="offline",
            OPENAI_API_KEY="offline",
            GENIMI_API_KEY="offline",
            CELERY_BROKER_URL="redis://127.0.0.1:1/0",
            CELERY_RESULT_BACKEND="redis://127.0.0.1:1/0",
        )
        return subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_cluster.py", "-q", "--tb=short"],
            cwd=root,
            env=env,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
