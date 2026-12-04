"""迁移本身也是交付物：必须能 upgrade 建出排他约束、也能 downgrade 干净回退。"""

from __future__ import annotations

import uuid

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import ADMIN_DSN, ROOT, URL


def _cfg(db_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_migration_upgrade_builds_exclusion_constraint_and_downgrade_reverts():
    name = f"lease_mig_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(ADMIN_DSN, autocommit=True)
    admin.execute(f'CREATE DATABASE "{name}"')
    dsn = URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/" + name
    db_url = URL.rsplit("/", 1)[0] + "/" + name
    try:
        command.upgrade(_cfg(db_url), "head")

        with psycopg.connect(dsn) as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                ).fetchall()
            }
            assert {"lease", "lease_workstation"} <= tables

            definition = conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'lws_no_overlap'"
            ).fetchone()
            assert definition is not None, "排他约束缺失"
            ddl = definition[0]
            assert "EXCLUDE USING gist" in ddl
            assert "workstation_id WITH =" in ddl
            assert "daterange(start_date, end_date" in ddl
            assert "WITH &&" in ddl
            assert "occupying" in ddl and "deleted_at IS NULL" in ddl

            triggers = {
                r[0]
                for r in conn.execute(
                    "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"
                ).fetchall()
            }
            assert {"trg_lws_sync_occupying", "trg_lease_sync_ws_occupying",
                    "trg_lease_touch", "trg_lws_touch"} <= triggers

            assert conn.execute(
                "SELECT extname FROM pg_extension WHERE extname = 'btree_gist'"
            ).fetchone() is not None

        command.downgrade(_cfg(db_url), "base")
        with psycopg.connect(dsn) as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                ).fetchall()
            }
            assert "lease" not in tables and "lease_workstation" not in tables
            assert conn.execute(
                "SELECT 1 FROM pg_constraint WHERE conname = 'lws_no_overlap'"
            ).fetchone() is None
    finally:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()
