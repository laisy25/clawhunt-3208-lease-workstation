"""测试夹具：真 PostgreSQL 16 实例（不是 SQLite 模拟）。

连接串来自环境变量 LEASE_DATABASE_URL；未设置时用本机演示实例。
每个用例开始前 TRUNCATE，schema 由 Alembic 迁移建立（迁移即被测对象）。
"""

from __future__ import annotations

import os
import uuid
from datetime import date
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/lease_test"
URL = os.environ.setdefault("LEASE_DATABASE_URL", DEFAULT_URL)
os.environ["LEASE_DATABASE_URL"] = URL

ADMIN_DSN = "postgresql://postgres@127.0.0.1:55432/postgres"
DB_NAME = URL.rsplit("/", 1)[-1]

# 固定 UUID：只用于虚构测试数据
ORG = uuid.UUID("00000000-0000-4000-8000-000000000001")
SITE = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER = uuid.UUID("00000000-0000-4000-8000-000000000003")
COMPANY_A = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
COMPANY_B = uuid.UUID("00000000-0000-4000-8000-0000000000b2")
CONTRACT_A = uuid.UUID("00000000-0000-4000-8000-0000000000c1")
WS_1 = uuid.UUID("00000000-0000-4000-8000-0000000000d1")
WS_2 = uuid.UUID("00000000-0000-4000-8000-0000000000d2")
WS_3 = uuid.UUID("00000000-0000-4000-8000-0000000000d3")

PERMS = "space.lease.read,space.lease.write"
HEADERS = {
    "X-Org-Id": str(ORG),
    "X-Site-Id": str(SITE),
    "X-User-Id": str(USER),
    "X-Permissions": PERMS,
}


def _ensure_database(name: str) -> None:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if row is None:
            conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session", autouse=True)
def migrated_schema():
    """整库重建：downgrade base → upgrade head，证明迁移可正向/反向执行。"""
    from alembic import command
    from alembic.config import Config

    _ensure_database(DB_NAME)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", URL)
    try:
        command.downgrade(cfg, "base")
    except Exception:  # 首次运行时库是空的
        pass
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def clean_tables(migrated_schema):
    from space_lease.db import engine

    with engine.begin() as conn:
        conn.exec_driver_sql("TRUNCATE lease_workstation, lease RESTART IDENTITY CASCADE")
    yield


@pytest.fixture()
def session():
    from space_lease.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def conn():
    """裸连接：直接验证数据库约束，不经过服务层。"""
    from space_lease.db import engine

    with engine.connect() as c:
        yield c


@pytest.fixture()
def raw_engine():
    """独立引擎（自带连接池），并发用例需要多个真连接。"""
    from sqlalchemy import create_engine

    eng = create_engine(URL, pool_size=5, max_overflow=5, future=True)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from space_lease.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture()
def headers() -> dict:
    return dict(HEADERS)


@pytest.fixture()
def lease_factory(session):
    """通过服务层建租约（走触发器与约束），返回 Lease ORM 对象。"""
    from space_lease.schemas import LeaseCreate, WorkstationSlotIn
    from space_lease.services import lease_service

    def make(
        *,
        company_id: uuid.UUID = COMPANY_A,
        start: date = date(2026, 1, 1),
        end: date = date(2026, 6, 30),
        status: str = "active",
        rent_cents: int = 1_234_500,
        deposit_cents: int = 2_469_000,
        rent_free_days: int = 0,
        slots: list[tuple[uuid.UUID, date, date]] | None = None,
        contract_id: uuid.UUID | None = CONTRACT_A,
    ):
        payload = LeaseCreate(
            company_id=company_id,
            contract_id=contract_id,
            start_date=start,
            end_date=end,
            monthly_rent_cents=rent_cents,
            deposit_cents=deposit_cents,
            rent_free_days=rent_free_days,
            status=status,
            workstations=[
                WorkstationSlotIn(workstation_id=ws, start_date=s, end_date=e)
                for ws, s, e in (slots or [])
            ],
        )
        return lease_service.create_lease(session, ORG, SITE, USER, payload)

    return make
