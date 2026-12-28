"""Object storage abstraction: local filesystem for development, S3-compatible (MinIO/AWS) for deployments."""

from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings

_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_\-.]{0,400}$")


def _check_key(key: str) -> str:
    if not _KEY_RE.match(key) or ".." in key:
        raise ValueError(f"invalid storage key: {key!r}")
    return key


class Storage(Protocol):
    def put(self, key: str, data: bytes) -> str: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def healthcheck(self) -> bool: ...


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / _check_key(key)).resolve()
        if self.root not in p.parents:
            raise ValueError("path escapes storage root")
        return p

    def put(self, key: str, data: bytes) -> str:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + f".tmp{os.getpid()}")
        tmp.write_bytes(data)
        os.replace(tmp, p)  # atomic on POSIX
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def healthcheck(self) -> bool:
        probe = self.root / ".healthcheck"
        probe.write_bytes(b"ok")
        return probe.read_bytes() == b"ok"


class S3Storage:
    def __init__(self) -> None:
        import boto3
        from botocore.config import Config

        s = get_settings()
        self.bucket = s.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=s.s3_endpoint_url,
            # Self-hosted S3 (MinIO etc.) is addressed by host name, so bucket-in-hostname addressing cannot resolve.
            config=Config(s3={"addressing_style": "path"}) if s.s3_endpoint_url else None,
            aws_access_key_id=s.s3_access_key.get_secret_value() if s.s3_access_key else None,
            aws_secret_access_key=s.s3_secret_key.get_secret_value() if s.s3_secret_key else None,
            region_name=s.s3_region,
        )
        self.region = s.s3_region
        self._bucket_ready = False

    def _ensure_bucket(self) -> None:
        """Create the bucket on first use if it does not exist (a fresh MinIO starts empty)."""
        if self._bucket_ready:
            return
        from botocore.exceptions import ClientError

        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code not in ("404", "NoSuchBucket", "NotFound"):
                raise
            extra = (
                {} if self.region == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": self.region}}
            )
            try:
                self.client.create_bucket(Bucket=self.bucket, **extra)
            except ClientError as create_exc:
                if create_exc.response.get("Error", {}).get("Code") not in ("BucketAlreadyOwnedByYou",):
                    raise
        self._bucket_ready = True

    def put(self, key: str, data: bytes) -> str:
        self._ensure_bucket()
        self.client.put_object(Bucket=self.bucket, Key=_check_key(key), Body=data)
        return key

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=_check_key(key))["Body"].read()

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=_check_key(key))
            return True
        except ClientError:
            return False

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_check_key(key))

    def healthcheck(self) -> bool:
        self._ensure_bucket()
        return True


class DbStorage:
    """Files as rows of `storage_objects`, for serverless hosts with neither a persistent disk nor an object store.

    Each call uses its own short transaction, so a file written during a job is visible to other instances at once,
    independent of the caller's session. Suited to small files (model bundles, uploads of a few MB), not bulk data.
    """

    def _engine(self):  # type: ignore[no-untyped-def]
        from app.db.session import get_engine

        return get_engine()

    def put(self, key: str, data: bytes) -> str:
        from sqlalchemy import text

        with self._engine().begin() as c:
            c.execute(
                text(
                    "INSERT INTO storage_objects (key, data, size, updated_at) VALUES (:k, :d, :n, now()) "
                    "ON CONFLICT (key) DO UPDATE SET data = EXCLUDED.data, size = EXCLUDED.size, updated_at = now()"
                ),
                {"k": _check_key(key), "d": data, "n": len(data)},
            )
        return key

    def get(self, key: str) -> bytes:
        from sqlalchemy import text

        with self._engine().connect() as c:
            row = c.execute(text("SELECT data FROM storage_objects WHERE key = :k"), {"k": _check_key(key)}).first()
        if row is None:
            raise FileNotFoundError(key)
        return bytes(row[0])

    def exists(self, key: str) -> bool:
        from sqlalchemy import text

        with self._engine().connect() as c:
            return (
                c.execute(text("SELECT 1 FROM storage_objects WHERE key = :k"), {"k": _check_key(key)}).first()
                is not None
            )

    def delete(self, key: str) -> None:
        from sqlalchemy import text

        with self._engine().begin() as c:
            c.execute(text("DELETE FROM storage_objects WHERE key = :k"), {"k": _check_key(key)})

    def healthcheck(self) -> bool:
        from sqlalchemy import text

        with self._engine().connect() as c:
            c.execute(text("SELECT 1 FROM storage_objects LIMIT 1"))
        return True


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "s3":
        return S3Storage()
    if s.storage_backend == "db":
        return DbStorage()
    return LocalStorage(s.artifact_dir)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
