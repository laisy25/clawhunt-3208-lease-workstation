"""数据库连接：连接串只从环境变量读取（LEASE_DATABASE_URL）。"""

from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/lease_test"


def database_url() -> str:
    return os.environ.get("LEASE_DATABASE_URL", DEFAULT_URL)


def make_engine(url: str | None = None, **kwargs):
    return create_engine(url or database_url(), pool_pre_ping=True, future=True, **kwargs)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def get_session():
    """FastAPI 依赖：一个请求一个 Session。"""
    with SessionLocal() as session:
        yield session
