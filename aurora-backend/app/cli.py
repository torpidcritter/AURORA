"""Operational commands.

python -m app.cli bootstrap            # create the first organisation + admin (idempotent)
python -m app.cli seed-demo            # DEMO ONLY: load synthetic sales + inventory into the admin's org
python -m app.cli create-user EMAIL ROLE
python -m app.cli purge-expired          # delete expired refresh tokens, OAuth states, old webhook ids
python -m app.cli reencrypt-tokens       # re-encrypt stored secrets with the newest TOKEN_ENCRYPTION_KEYS key
python -m app.cli grant-app-role         # as the schema owner, after migrations: create/refresh the runtime DB role
python -m app.cli predeploy              # platform release hook: migrate + grant using MIGRATION_DATABASE_URL
python -m app.cli serverless-start       # container start on hosts with no release step: predeploy under a lock,
                                         # bootstrap, and (SEED_DEMO_ON_START=1) the synthetic demo data
"""

from __future__ import annotations

import argparse
import getpass
import random
import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Dataset, Organization, Product, SalesRecord, User
from app.db.session import session_scope
from app.services import auth_service, dataset_service, job_service, maintenance, shopify_service, stock_service


def bootstrap() -> None:
    s = get_settings()
    pw = s.bootstrap_admin_password.get_secret_value() if s.bootstrap_admin_password else None
    if not pw:
        sys.exit("Set BOOTSTRAP_ADMIN_PASSWORD (it is used once and never stored in plain text).")
    with session_scope() as db:
        existing = db.scalar(select(User).where(User.email == s.bootstrap_admin_email.lower()))
        if existing:
            print(f"Admin {existing.email} already exists; nothing to do.")
            return
        org = Organization(name=s.bootstrap_org_name)
        db.add(org)
        db.flush()
        auth_service.create_user(
            db, org_id=org.id, email=s.bootstrap_admin_email, password=pw, role="admin", full_name="Administrator"
        )
        print(f"Created organisation '{org.name}' and admin {s.bootstrap_admin_email}.")


def seed_demo(products: int, days: int) -> None:
    """DEMO ONLY: load two years of synthetic supermarket sales (real product names, made-up figures).

    Products left by the older generator ("Demo product N", SKU-NNN) are removed first, with everything linked to
    them, so an org seeded before this change switches to the new catalogue. Uploaded data is never touched.
    """
    from datetime import date, timedelta

    from sqlalchemy import delete, update

    from app.devtools.synthetic import DEMO_FILENAME, SUPERMARKET_PRODUCTS, generate_supermarket_sales, to_csv_bytes

    s = get_settings()
    with session_scope() as db:
        admin = db.scalar(select(User).where(User.email == s.bootstrap_admin_email.lower()))
        if admin is None:
            sys.exit("Run bootstrap first.")
        legacy = db.execute(
            delete(Product).where(
                Product.org_id == admin.org_id, Product.sku.like("SKU-%"), Product.name.like("Demo product %")
            )
        ).rowcount
        if legacy:
            db.execute(
                delete(Dataset).where(Dataset.org_id == admin.org_id, Dataset.filename == "DEMO-synthetic-sales.csv")
            )
            print(f"Removed {legacy} legacy demo product(s).")
        catalogue = SUPERMARKET_PRODUCTS[:products]
        keep = [c[0] for c in catalogue]
        start = date.today() - timedelta(days=days - 1)
        # a smaller demo than last time: drop the catalogue items and days it no longer covers
        dropped = db.execute(
            delete(Product).where(
                Product.org_id == admin.org_id,
                Product.sku.in_([c[0] for c in SUPERMARKET_PRODUCTS if c[0] not in keep]),
            )
        ).rowcount
        old_days = db.execute(
            delete(SalesRecord).where(
                SalesRecord.org_id == admin.org_id,
                SalesRecord.sale_date < start,
                SalesRecord.product_id.in_(
                    select(Product.id).where(Product.org_id == admin.org_id, Product.sku.in_(keep))
                ),
            )
        ).rowcount
        if dropped or old_days:
            print(f"Trimmed the demo: {dropped} product(s), {old_days} older sales row(s).")
        db.execute(
            update(Dataset)
            .where(Dataset.org_id == admin.org_id, Dataset.filename == "DEMO-supermarket-sales.csv")
            .values(filename=DEMO_FILENAME)
        )
        df = generate_supermarket_sales(days=days, end=date.today())
        df = df[df["sku"].isin(keep)]
        out = dataset_service.ingest_upload(
            db,
            org_id=admin.org_id,
            user_id=admin.id,
            filename=DEMO_FILENAME,
            data=to_csv_bytes(df),
            tags={"demo": "true"},
            missing_policy="zero",
        )
        info = {c[0]: c for c in catalogue}
        rng = random.Random(5)
        for p in db.scalars(select(Product).where(Product.org_id == admin.org_id)):
            if not p.inventory_known and p.sku in info:
                daily = info[p.sku][3]
                lead = rng.choice([3, 5, 7, 10, 14])
                stock_service.set_level(
                    db,
                    p,
                    stock_service.default_location(db, admin.org_id).id,
                    on_hand=max(0, round(daily * rng.uniform(0.3, 3.0) * lead)),
                )
                p.lead_time_days = lead
                p.unit_cost = info[p.sku][4]
                p.inventory_known = True
        print(f"Demo dataset {'already present' if out.duplicate else 'loaded'}: {out.dataset.accepted_rows} rows.")


def create_user(email: str, role: str) -> None:
    pw = getpass.getpass("Password: ")
    with session_scope() as db:
        admin = db.scalar(select(User).where(User.role == "admin").order_by(User.created_at))
        if admin is None:
            sys.exit("Run bootstrap first.")
        auth_service.create_user(db, org_id=admin.org_id, email=email, password=pw, role=role)
        print(f"Created {role} {email}.")


def grant_app_role() -> None:
    from app.db.roles import grant_app_role as grant
    from app.db.session import get_engine

    s = get_settings()
    if s.app_db_password is None:
        sys.exit("Set APP_DB_PASSWORD (at least 16 characters) for the application database role.")
    grant(get_engine(), s.app_db_role, s.app_db_password.get_secret_value())
    print(f"Role {s.app_db_role} can read and write rows; it cannot change the schema.")


def predeploy() -> None:
    """Release hook for platforms such as Railway: migrations and grants as the owner, then the app starts."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from app.core.config import normalise_db_url
    from app.db.roles import grant_app_role as grant

    s = get_settings()
    url = normalise_db_url(s.migration_database_url.get_secret_value()) if s.migration_database_url else s.database_url
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    if s.app_db_password is None:
        print("APP_DB_PASSWORD is not set: the application keeps using the owner login (see docs/RUNBOOK.md).")
        return
    engine = create_engine(url)
    try:
        grant(engine, s.app_db_role, s.app_db_password.get_secret_value())
    finally:
        engine.dispose()
    print(f"Migrated; role {s.app_db_role} refreshed.")


def serverless_start(seed: bool) -> None:
    """Start-up for hosts that run no release step (e.g. Vercel containers): every new instance calls this.

    A PostgreSQL advisory lock, held on the owner connection, makes concurrent cold starts migrate one at a time;
    the later ones find nothing to do. Bootstrap and seeding are idempotent.
    """
    from sqlalchemy import create_engine, text

    from app.core.config import normalise_db_url

    s = get_settings()
    url = normalise_db_url(s.migration_database_url.get_secret_value()) if s.migration_database_url else s.database_url
    engine = create_engine(url)
    try:
        with engine.connect() as lock:
            lock.execute(text("SELECT pg_advisory_lock(727011)"))
            try:
                predeploy()
                if s.bootstrap_admin_password:
                    bootstrap()
                if seed:
                    seed_demo(20, 500)
                with session_scope() as db:
                    reaped = job_service.reap_stale(db)
                if reaped:
                    print(f"Marked {reaped} abandoned job(s) as failed.")
            finally:
                lock.execute(text("SELECT pg_advisory_unlock(727011)"))
    finally:
        engine.dispose()


def main() -> None:
    ap = argparse.ArgumentParser(prog="aurora")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bootstrap")
    d = sub.add_parser("seed-demo")
    d.add_argument("--products", type=int, default=20)
    d.add_argument("--days", type=int, default=500)
    u = sub.add_parser("create-user")
    u.add_argument("email")
    u.add_argument("role", choices=["viewer", "operator", "analyst", "admin"])
    sub.add_parser("purge-expired")
    sub.add_parser("reencrypt-tokens")
    sub.add_parser("grant-app-role")
    sub.add_parser("predeploy")
    sub.add_parser("serverless-start")
    a = ap.parse_args()
    if a.cmd == "bootstrap":
        bootstrap()
    elif a.cmd == "seed-demo":
        seed_demo(a.products, a.days)
    elif a.cmd == "purge-expired":
        with session_scope() as db:
            print(maintenance.purge_expired(db))
    elif a.cmd == "reencrypt-tokens":
        with session_scope() as db:
            res = shopify_service.reencrypt_tokens(db)
        print(f"Re-encrypted {res['rotated']} token(s).")
        with session_scope() as db:
            other = maintenance.reencrypt_secrets(db)
        print(f"Re-encrypted {other['rotated']} other secret(s) (digest targets, webhooks, two-factor).")
        if other["failed"]:
            print(f"{other['failed']} other secret(s) could not be decrypted with any configured key", file=sys.stderr)
        if res["failed"]:
            print("Could not decrypt (reconnect these shops): " + ", ".join(res["failed"]), file=sys.stderr)
            sys.exit(1)
        if other["failed"]:
            sys.exit(1)
    elif a.cmd == "grant-app-role":
        grant_app_role()
    elif a.cmd == "predeploy":
        predeploy()
    elif a.cmd == "serverless-start":
        import os

        serverless_start(seed=os.environ.get("SEED_DEMO_ON_START") == "1")
    else:
        create_user(a.email, a.role)


if __name__ == "__main__":
    main()
