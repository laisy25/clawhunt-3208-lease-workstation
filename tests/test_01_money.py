"""验收 3：金额字段为整数分（模型断言 + 数据库列类型 + 落库往返）。"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import BigInteger, Float, Integer, Numeric

from space_lease.models import Lease


def test_acceptance3_money_fields_are_integer_cents():
    """模型断言：月租金/押金列是整数类型（BIGINT），不是 NUMERIC/FLOAT。"""
    for name in ("monthly_rent_cents", "deposit_cents"):
        col = Lease.__table__.c[name]
        assert isinstance(col.type, Integer), f"{name} 必须是整数类型"
        assert isinstance(col.type, BigInteger), f"{name} 用 BIGINT 防溢出"
        assert not isinstance(col.type, (Numeric, Float)), f"{name} 不能用小数类型"
        assert col.type.python_type is int
    assert Lease.__table__.c.rent_free_days.type.python_type is int


def test_money_columns_are_bigint_in_information_schema(conn):
    rows = conn.exec_driver_sql(
        """
        SELECT column_name, data_type, numeric_scale
          FROM information_schema.columns
         WHERE table_name = 'lease'
           AND column_name IN ('monthly_rent_cents', 'deposit_cents', 'rent_free_days')
         ORDER BY column_name
        """
    ).fetchall()
    assert {r[0]: r[1] for r in rows} == {
        "deposit_cents": "bigint",
        "monthly_rent_cents": "bigint",
        "rent_free_days": "integer",
    }
    # BIGINT 没有小数位，写死 scale 就是 None 或 0
    assert all(r[2] in (None, 0) for r in rows)


def test_money_roundtrip_keeps_exact_cents(lease_factory, session):
    lease = lease_factory(rent_cents=123_456_789, deposit_cents=246_913_578)
    from space_lease.models import Lease as LeaseModel

    fresh = session.get(LeaseModel, lease.id)
    session.refresh(fresh)
    assert fresh.monthly_rent_cents == 123_456_789
    assert fresh.deposit_cents == 246_913_578
    assert isinstance(fresh.monthly_rent_cents, int)


def test_api_rejects_fractional_cents(client, headers):
    """JSON 里传 1000.5 元/分都行不通：金额只接受整数分。"""
    resp = client.post(
        "/api/v1/leases",
        headers=headers,
        json={
            "company_id": "00000000-0000-4000-8000-0000000000a1",
            "start_date": "2026-01-01",
            "end_date": "2026-06-30",
            "monthly_rent_cents": 1000.5,
        },
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_api_rejects_negative_money(client, headers):
    resp = client.post(
        "/api/v1/leases",
        headers=headers,
        json={
            "company_id": "00000000-0000-4000-8000-0000000000a1",
            "start_date": "2026-01-01",
            "end_date": "2026-06-30",
            "monthly_rent_cents": -1,
        },
    )
    assert resp.status_code == 422


def test_db_rejects_negative_money(conn):
    import psycopg
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError) as excinfo:
        conn.exec_driver_sql(
            """
            INSERT INTO lease (org_id, site_id, company_id, start_date, end_date,
                               monthly_rent_cents, deposit_cents, status)
            VALUES (%s, %s, %s, %s, %s, %s, 0, 'active')
            """,
            (
                "00000000-0000-4000-8000-000000000001",
                "00000000-0000-4000-8000-000000000002",
                "00000000-0000-4000-8000-0000000000a1",
                date(2026, 1, 1),
                date(2026, 6, 30),
                -100,
            ),
        )
    assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)
    assert "ck_lease_rent_cents_nonnegative" in str(excinfo.value)
    conn.rollback()
