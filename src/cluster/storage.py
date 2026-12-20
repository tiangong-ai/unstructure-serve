"""Immutable private S3 objects. The ledger assigns ownership only at commit."""

import base64
import hashlib
from uuid import uuid4

import boto3
from botocore.config import Config


class IntegrityError(Exception):
    pass


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Objects:
    def __init__(self, db, *, endpoint, bucket, access_key, secret_key, region="us-east-1"):
        if not all((endpoint, bucket, access_key, secret_key)):
            raise ValueError("Dedicated cluster storage credentials required")
        self.db, self.bucket = db, bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=60,
                retries={"max_attempts": 2},
            ),
        )

    def put(self, path, prefix):
        key = f"cluster-v1/{prefix}/{uuid4().hex}"
        # Reserve first. Failed writes and rejected late workers leave collectable objects.
        with self.db() as c:
            c.execute("INSERT INTO objects(path) VALUES (%s)", (key,))
        sha = digest(path)
        with path.open("rb") as f:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=f,
                IfNoneMatch="*",
                ChecksumSHA256=base64.b64encode(bytes.fromhex(sha)).decode(),
                Metadata={"sha256": sha},
            )
        ref = {"path": key, "sha256": sha, "size": path.stat().st_size}
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        if head["ContentLength"] != ref["size"] or head["Metadata"].get("sha256") != sha:
            raise IntegrityError("Object verification failed")
        return ref

    def fetch(self, ref, target):
        if not ref["path"].startswith("cluster-v1/"):
            raise IntegrityError("Invalid object reference")
        target.parent.mkdir(parents=True, exist_ok=True)
        response = self.client.get_object(Bucket=self.bucket, Key=ref["path"])
        body = response["Body"]
        with body, target.open("xb") as dest:
            for chunk in body.iter_chunks(1024 * 1024):
                dest.write(chunk)
        if target.stat().st_size != ref["size"] or digest(target) != ref["sha256"]:
            raise IntegrityError("Object checksum mismatch")

    @staticmethod
    def attach(c, job, refs):
        paths = [r["path"] for r in refs]
        if paths and c.execute(
            "UPDATE objects SET job=%s WHERE job IS NULL AND path=ANY(%s)", (job, paths)
        ).rowcount != len(paths):
            raise IntegrityError("Object ownership conflict")

    def collect(self, *, grace_seconds=86400, batch=50):
        if grace_seconds < 3600:
            raise ValueError("Insufficient upload grace period")
        with self.db() as c:
            rows = c.execute(
                """SELECT o.path FROM objects o LEFT JOIN jobs j ON j.id=o.job
                WHERE (o.job IS NULL AND o.created<now()-make_interval(secs=>%s))
                OR j.state='EXPIRED' LIMIT %s FOR UPDATE OF o SKIP LOCKED""",
                (grace_seconds, batch),
            ).fetchall()
            for row in rows:
                self.client.delete_object(Bucket=self.bucket, Key=row["path"])
                c.execute("DELETE FROM objects WHERE path=%s", (row["path"],))
            return len(rows)
