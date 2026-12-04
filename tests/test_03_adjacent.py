"""验收 2：时段首尾相接（前一份到期日次日起租）可以保存。

daterange 用闭区间 '[]'，所以 3/31 到期 + 4/1 起租 → 不重叠；同一天首尾相接（都是
3/31）→ 重叠，应被拒绝。这是「次日」与「同日」的分界线，必须有用例钉住。
"""

from __future__ import annotations

from datetime import date

import pytest

from space_lease import errors
from tests.conftest import COMPANY_B, WS_1
from tests.support import count_rows, raw_insert_lease, raw_insert_slot


def test_acceptance2_adjacent_periods_can_be_saved_at_database_level(conn):
    lease_a = raw_insert_lease(conn, start=date(2026, 1, 1), end=date(2026, 3, 31))
    raw_insert_slot(conn, lease_id=lease_a, workstation_id=WS_1,
                    start=date(2026, 1, 1), end=date(2026, 3, 31))

    lease_b = raw_insert_lease(conn, start=date(2026, 4, 1), end=date(2026, 9, 30),
                               company_id=COMPANY_B)
    raw_insert_slot(conn, lease_id=lease_b, workstation_id=WS_1,
                    start=date(2026, 4, 1), end=date(2026, 9, 30))

    assert count_rows(conn, "lease_workstation") == 2
    # PostgreSQL 会把闭区间规范化成显示用的 [lo, hi) 形式：
    # 3/31 到期 → 2026-04-01 上界；4/1 起租 → 下界正是 2026-04-01，说明两者首尾相接不相交
    ranges = conn.exec_driver_sql(
        "SELECT daterange(start_date, end_date, '[]')::text FROM lease_workstation "
        "WHERE workstation_id = %s ORDER BY start_date",
        (WS_1,),
    ).scalars().all()
    assert ranges == ["[2026-01-01,2026-04-01)", "[2026-04-01,2026-10-01)"]


def test_acceptance2_adjacent_periods_via_service_and_api(lease_factory, client, headers):
    first = lease_factory(start=date(2026, 1, 1), end=date(2026, 3, 31),
                          slots=[(WS_1, date(2026, 1, 1), date(2026, 3, 31))])

    resp = client.post(
        "/api/v1/leases",
        headers=headers,
        json={
            "company_id": str(COMPANY_B),
            "start_date": "2026-04-01",
            "end_date": "2026-09-30",
            "monthly_rent_cents": 980_000,
            "deposit_cents": 1_960_000,
            "status": "active",
            "workstations": [
                {"workstation_id": str(WS_1), "start_date": "2026-04-01", "end_date": "2026-09-30"}
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    second = resp.json()
    assert second["start_date"] == "2026-04-01"
    assert second["workstations"][0]["occupying"] is True

    occ = client.get(f"/api/v1/workstations/{WS_1}/occupancy",
                     headers=headers, params={"start": "2026-01-01", "end": "2026-12-31"})
    assert occ.status_code == 200
    bodies = occ.json()
    assert [row["lease_id"] for row in bodies] == [str(first.id), second["id"]]


def test_same_day_boundary_is_overlap_not_adjacent(lease_factory):
    lease_factory(start=date(2026, 1, 1), end=date(2026, 3, 31),
                  slots=[(WS_1, date(2026, 1, 1), date(2026, 3, 31))])

    with pytest.raises(errors.ProblemError) as excinfo:
        lease_factory(company_id=COMPANY_B, start=date(2026, 3, 31), end=date(2026, 9, 30),
                      slots=[(WS_1, date(2026, 3, 31), date(2026, 9, 30))])
    assert excinfo.value.status == 409
    assert excinfo.value.details[0]["end_date"] == "2026-03-31"
    assert excinfo.value.details[0]["requested_start_date"] == "2026-03-31"


def test_one_day_gap_is_also_allowed(lease_factory):
    lease_factory(start=date(2026, 1, 1), end=date(2026, 3, 31),
                  slots=[(WS_1, date(2026, 1, 1), date(2026, 3, 31))])
    lease_b = lease_factory(company_id=COMPANY_B, start=date(2026, 4, 2), end=date(2026, 9, 30),
                            slots=[(WS_1, date(2026, 4, 2), date(2026, 9, 30))])
    assert lease_b.id is not None


def test_single_day_slot_is_supported(lease_factory):
    """闭区间表达：单日占用 [x, x] 也是合法区间。"""
    lease = lease_factory(start=date(2026, 1, 1), end=date(2026, 6, 30),
                          slots=[(WS_1, date(2026, 6, 30), date(2026, 6, 30))])
    assert lease.workstations[0].start_date == lease.workstations[0].end_date
