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


def test_seed_demo_replaces_legacy_demo_products(db, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from datetime import date

    from pydantic import SecretStr

    from app import cli
    from app.core.config import get_settings
    from app.db.models import Dataset, Product, SalesRecord
    from app.devtools.synthetic import generate_sales, to_csv_bytes
    from app.services import dataset_service

    monkeypatch.setattr(get_settings(), "bootstrap_admin_password", SecretStr("Start-Up-Password-9"))
    cli.bootstrap()
    admin = db.scalar(select(User))
    # an org seeded by the old generator, plus one real upload that must survive
    old = generate_sales(n_products=3, days=60, end=date.today())
    dataset_service.ingest_upload(
        db,
        org_id=admin.org_id,
        user_id=admin.id,
        filename="DEMO-synthetic-sales.csv",
        data=to_csv_bytes(old),
        tags={"demo": "true"},
        missing_policy="zero",
    )
    mine = b"date,sku,units_sold,product_name\n2026-01-01,MY-1,4,My own item\n"
    dataset_service.ingest_upload(
        db, org_id=admin.org_id, user_id=admin.id, filename="mine.csv", data=mine, tags={}, missing_policy="zero"
    )
    db.commit()

    cli.seed_demo(5, 120)
    db.expire_all()
    names = set(db.scalars(select(Product.name)))
    assert not any(n.startswith("Demo product") for n in names)
    assert "My own item" in names and "Tata Tea Gold 500 g" in names and len(names) == 6
    assert db.scalar(select(func.count()).select_from(SalesRecord)) == 5 * 120 + 1
    assert set(db.scalars(select(Dataset.filename))) == {
        "mine.csv",
        "Aurora Supermarket Demand Dataset - simulated.csv",
    }
    p = db.scalar(select(Product).where(Product.sku == "BEV-001"))
    assert p.inventory_known and p.unit_cost == 285 and p.lead_time_days

    cli.seed_demo(3, 60)  # a smaller demo trims the products and days it no longer covers
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Product)) == 4
    assert db.scalar(select(func.count()).select_from(SalesRecord)) == 3 * 60 + 1
