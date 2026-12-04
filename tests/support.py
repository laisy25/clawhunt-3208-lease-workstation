"""直接走 SQL 的小工具（绕过服务层，专门验数据库约束）。"""

from __future__ import annotations

import uuid
from datetime import date

from tests.conftest import COMPANY_A, ORG, SITE


def raw_insert_lease(
    conn,
    *,
    start: date,
    end: date,
    status: str = "active",
    company_id: uuid.UUID = COMPANY_A,
    rent_cents: int = 1_000_000,
    deposit_cents: int = 0,
    commit: bool = True,
) -> uuid.UUID:
    lease_id = conn.exec_driver_sql(
        """
        INSERT INTO lease
            (org_id, site_id, company_id, start_date, end_date,
             monthly_rent_cents, deposit_cents, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (ORG, SITE, company_id, start, end, rent_cents, deposit_cents, status),
    ).scalar_one()
    if commit:
        conn.commit()
    return lease_id


def raw_insert_slot(
    conn,
    *,
    lease_id: uuid.UUID,
    workstation_id: uuid.UUID,
    start: date,
    end: date,
    occupying: bool | None = None,
    commit: bool = True,
) -> uuid.UUID:
    if occupying is None:
        row = conn.exec_driver_sql(
            """
            INSERT INTO lease_workstation
                (org_id, site_id, lease_id, workstation_id, start_date, end_date)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (ORG, SITE, lease_id, workstation_id, start, end),
        )
    else:
        row = conn.exec_driver_sql(
            """
            INSERT INTO lease_workstation
                (org_id, site_id, lease_id, workstation_id, start_date, end_date, occupying)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (ORG, SITE, lease_id, workstation_id, start, end, occupying),
        )
    slot_id = row.scalar_one()
    if commit:
        conn.commit()
    return slot_id


def count_rows(conn, table: str) -> int:
    return conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()
