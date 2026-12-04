"""并发：两个事务同时抢同一工位同一时段，第二个必须等第一个落库后再失败。

这是「排他约束在数据库层生效」与「应用层先查后写」的关键区别：先查后写在高并发下
会双写成功，排他约束不会。
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import date

import psycopg
from sqlalchemy.exc import IntegrityError

from tests.conftest import COMPANY_A, ORG, SITE, WS_3


def _insert_lease_stmt(conn, lease_id: uuid.UUID) -> None:
    conn.exec_driver_sql(
        """
        INSERT INTO lease (id, org_id, site_id, company_id, start_date, end_date,
                           monthly_rent_cents, deposit_cents, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 'active')
        """,
        (lease_id, ORG, SITE, COMPANY_A, date(2026, 1, 1), date(2026, 12, 31), 500_000),
    )


def _insert_slot_stmt(conn, lease_id: uuid.UUID, start: date, end: date) -> None:
    conn.exec_driver_sql(
        """
        INSERT INTO lease_workstation (org_id, site_id, lease_id, workstation_id, start_date, end_date)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (ORG, SITE, lease_id, WS_3, start, end),
    )


def test_concurrent_overlapping_insert_blocks_then_conflicts(raw_engine):
    first_id, second_id = uuid.uuid4(), uuid.uuid4()

    holder = raw_engine.connect()
    holder_tx = holder.begin()
    _insert_lease_stmt(holder, first_id)
    _insert_slot_stmt(holder, first_id, date(2026, 1, 1), date(2026, 6, 30))

    outcome: dict = {"error": None, "finished": False}

    def contender() -> None:
        conn = raw_engine.connect()
        try:
            with conn.begin():
                conn.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
                _insert_lease_stmt(conn, second_id)
                _insert_slot_stmt(conn, second_id, date(2026, 4, 1), date(2026, 9, 30))
        except IntegrityError as exc:  # 期望路径（SQLAlchemy 把 23P01 包成 IntegrityError）
            outcome["error"] = exc
        finally:
            outcome["finished"] = True
            conn.close()

    worker = threading.Thread(target=contender, daemon=True)
    worker.start()
    time.sleep(0.6)
    assert outcome["finished"] is False, "第二个事务应当被排他索引挡住，而不是直接成功"

    holder_tx.commit()  # 第一个事务提交后，第二个才会拿到 23P01
    worker.join(timeout=15)
    holder.close()

    assert outcome["finished"] is True
    error = outcome["error"]
    assert isinstance(error, IntegrityError)
    assert isinstance(error.orig, psycopg.errors.ExclusionViolation)
    assert "lws_no_overlap" in str(error)
