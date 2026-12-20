"""Run the cluster contracts in a disposable local lab. No production config is consumed."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


@contextmanager
def service(root, image, port, mount, variables, *args):
    settings = root / f"{port}.private"
    settings.write_text("".join(f"{k}={v}\n" for k, v in variables.items()))
    container = docker(
        "run",
        "--pull=never",
        "--rm",
        "-d",
        "--memory=1g",
        "--cpus=2",
        "--tmpfs",
        mount,
        "--env-file",
        str(settings),
        "-p",
        f"127.0.0.1::{port}",
        image,
        *args,
    )
    try:
        yield int(docker("port", container, f"{port}/tcp").rsplit(":", 1)[1])
    finally:
        docker("rm", "-f", container)


def provision(pg, db_password, store, access, password):
    from src.cluster.ledger import Ledger
    from src.cluster.storage import Objects
    import psycopg
    from botocore.exceptions import BotoCoreError, ClientError

    queue = dict(
        dsn=f"postgresql://postgres:{db_password}@127.0.0.1:{pg}/postgres",
        lease=12,
        profile="lab-" + secrets.token_hex(5),
    )
    storage = dict(
        endpoint=f"http://127.0.0.1:{store}",
        bucket="parse-lab-" + secrets.token_hex(8),
        access_key=access,
        secret_key=password,
    )
    ledger = Ledger(**queue)
    objects = Objects(ledger.db, **storage)
    deadline = time.monotonic() + 45
    while True:
        try:
            ledger.init()
            objects.client.create_bucket(Bucket=objects.bucket)
            break
        except (psycopg.OperationalError, BotoCoreError, ClientError):
            if time.monotonic() > deadline:
                raise RuntimeError("Disposable services unavailable") from None
            time.sleep(0.5)
    clients = {
        secrets.token_hex(24): dict(
            name=name,
            modes=modes,
            urgent=urgent,
            window=window,
            max_bytes=40_000_000,
            monitor=True,
            resume=True,
        )
        for name, modes, urgent, window in [
            ("jjj", ["two-stage", "images"], True, 13),
            ("sci", ["parse"], False, 20),
        ]
    }
    return dict(queue=queue, storage=storage, clients=clients)


def main():
    os.umask(0o077)
    db_password, access, password = (secrets.token_hex(16) for _ in range(3))
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        # Copy the code and template only. The original configuration loader
        # looks for .env and .secrets relative to source and working directory.
        shutil.copytree(
            ROOT / "src",
            root / "src",
            ignore=shutil.ignore_patterns("__pycache__", ".env", ".secrets"),
        )
        (root / "tests").mkdir()
        for name in ("test_cluster.py", "conftest.py", "cluster_fixture.py"):
            shutil.copyfile(ROOT / "tests" / name, root / "tests" / name)
        (root / ".secrets").mkdir()
        shutil.copyfile(ROOT / "deploy/secrets.example.toml", root / ".secrets/secrets.toml")
        with (
            service(
                root,
                "postgres:15-alpine",
                5432,
                "/var/lib/postgresql/data",
                {"POSTGRES_PASSWORD": db_password},
            ) as pg,
            service(
                root,
                "quay.io/minio/minio:latest",
                9000,
                "/data",
                {"MINIO_ROOT_USER": access, "MINIO_ROOT_PASSWORD": password},
                "server",
                "/data",
            ) as store,
        ):
            config = root / "lab.json"
            config.write_text(json.dumps(provision(pg, db_password, store, access, password)))
            env = dict(
                PATH=os.environ["PATH"],
                HOME=temp,
                PARSE_CLUSTER_TEST_CONFIG=str(config),
                MINERU_TELEMETRY_DISABLED="1",
                VISION_PROVIDER_CHOICES="vllm",
                VLLM_BASE_URL="http://127.0.0.1:1/v1",
                VLLM_API_KEY="offline",
                OPENAI_API_KEY="offline",
                GENIMI_API_KEY="offline",
            )
            return subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_cluster.py", "-q", "--tb=short"],
                cwd=root,
                env=env,
            ).returncode


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
