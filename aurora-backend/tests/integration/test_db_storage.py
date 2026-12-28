"""STORAGE_BACKEND=db keeps files in PostgreSQL (hosts without a persistent disk) and the serverless start command."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import StorageObject, User
from app.storage import DbStorage


def test_put_get_overwrite_delete(db) -> None:  # type: ignore[no-untyped-def]
    st = DbStorage()
    assert st.put("models/org/v1.pt", b"\x00\x01bundle") == "models/org/v1.pt"
    assert st.exists("models/org/v1.pt")
    assert st.get("models/org/v1.pt") == b"\x00\x01bundle"
    st.put("models/org/v1.pt", b"newer")
    assert st.get("models/org/v1.pt") == b"newer"
    assert db.scalar(select(StorageObject.size).where(StorageObject.key == "models/org/v1.pt")) == 5
    st.delete("models/org/v1.pt")
    assert not st.exists("models/org/v1.pt")
    st.delete("models/org/v1.pt")  # deleting a missing key is not an error, as with the other backends
    assert st.healthcheck()


def test_missing_key_and_bad_keys(db) -> None:  # type: ignore[no-untyped-def]
    st = DbStorage()
    with pytest.raises(FileNotFoundError):
        st.get("datasets/none.csv")
    for bad in ("../etc/passwd", "/abs", "a/../b"):
        with pytest.raises(ValueError):
            st.put(bad, b"x")


def test_serverless_start_is_repeatable(db, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from pydantic import SecretStr

    from app import cli
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "bootstrap_admin_password", SecretStr("Start-Up-Password-9"))
    monkeypatch.setattr(get_settings(), "app_db_password", None)
    cli.serverless_start(seed=True)
    cli.serverless_start(seed=True)  # a second cold start migrates nothing and loads nothing twice
    assert db.scalar(select(func.count()).select_from(User)) == 1
    from app.db.models import Dataset

    assert db.scalar(select(func.count()).select_from(Dataset)) == 1
