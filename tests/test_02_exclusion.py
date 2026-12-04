"""验收 1：同一工位时段重叠的两份有效租约无法同时存在。

覆盖三个层次：
- 数据库层直接用 SQL 插入 → 排他约束抛 23P01（exclusion_violation）
- 服务层/接口 → 统一映射为 409 WORKSTATION_CONFLICT，并带冲突明细
- 绕过企图 → 客户端自填 occupying 会被触发器覆盖，仍无法插入
"""

from __future__ import annotations

from datetime import date

import psycopg
import pytest
from sqlalchemy.exc import IntegrityError

from space_lease import errors
from tests.conftest import COMPANY_B, WS_1, WS_2
from tests.support import count_rows, raw_insert_lease, raw_insert_slot


def test_acceptance1_overlap_rejected_at_database_level(conn):
    lease_a = raw_insert_lease(conn, start=date(2026, 1, 1), end=date(2026, 6, 30))
    raw_insert_slot(conn, lease_id=lease_a, workstation_id=WS_1,
                    start=date(2026, 1, 1), end=date(2026, 6, 30))
    lease_b = raw_insert_lease(conn, start=date(2026, 3, 1), end=date(2026, 9, 30),
                               company_id=COMPANY_B)

    with pytest.raises(IntegrityError) as excinfo:
        raw_insert_slot(conn, lease_id=lease_b, workstation_id=WS_1,
                        start=date(2026, 3, 1), end=date(2026, 9, 30), commit=False)
    assert isinstance(excinfo.value.orig, psycopg.errors.ExclusionViolation)
    assert "lws_no_overlap" in str(excinfo.value)
    conn.rollback()

    assert count_rows(conn, "lease_workstation") == 1


def test_acceptance1_service_returns_409_with_conflict_detail(lease_factory):
    lease_a = lease_factory(slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])

    with pytest.raises(errors.ProblemError) as excinfo:
        lease_factory(company_id=COMPANY_B, start=date(2026, 3, 1), end=date(2026, 9, 30),
                      slots=[(WS_1, date(2026, 3, 1), date(2026, 9, 30))])

    err = excinfo.value
    assert err.status == 409 and err.code == "WORKSTATION_CONFLICT"
    assert len(err.details) == 1
    detail = err.details[0]
    assert detail["workstation_id"] == str(WS_1)
    assert detail["lease_id"] == str(lease_a.id)
    assert detail["status"] == "active"
    assert detail["start_date"] == "2026-01-01"
    assert detail["requested_start_date"] == "2026-03-01"


def test_same_lease_cannot_double_book_same_workstation(lease_factory):
    with pytest.raises(errors.ProblemError) as excinfo:
        lease_factory(slots=[
            (WS_1, date(2026, 1, 1), date(2026, 6, 30)),
            (WS_1, date(2026, 3, 1), date(2026, 5, 31)),
        ])
    assert excinfo.value.status == 409
    assert excinfo.value.code == "WORKSTATION_CONFLICT"


def test_batch_attach_is_atomic_when_one_slot_conflicts(lease_factory, session):
    lease_factory(slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])

    with pytest.raises(errors.ProblemError) as excinfo:
        lease_factory(company_id=COMPANY_B,
                      slots=[
                          (WS_2, date(2026, 2, 1), date(2026, 5, 31)),  # 不冲突，但同批回滚
                          (WS_1, date(2026, 2, 1), date(2026, 5, 31)),  # 冲突
                      ])
    assert excinfo.value.status == 409

    from space_lease.models import Lease

    assert session.query(Lease).filter(Lease.company_id == COMPANY_B).count() == 0
    assert session.query(Lease).count() == 1


def test_terminated_lease_frees_workstation_for_new_lease(lease_factory, session):
    from space_lease.models import LeaseWorkstation
    from space_lease.schemas import LeaseStatusUpdate
    from space_lease.services import lease_service
    from tests.conftest import ORG

    lease_a = lease_factory(slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])
    lease_service.change_status(
        session, ORG, lease_a.id,
        LeaseStatusUpdate(status="terminated", terminated_on=date(2026, 3, 31),
                          termination_reason_code="early_exit"),
    )

    # 退租后整个原时段都能重新出租
    lease_b = lease_factory(company_id=COMPANY_B,
                            slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])
    assert lease_b.id != lease_a.id

    session.expire_all()  # 触发器改的是数据库里的 occupying，会话里要重读
    occupying = {
        str(r.lease_id): r.occupying
        for r in session.query(LeaseWorkstation).all()
    }
    assert occupying[str(lease_a.id)] is False
    assert occupying[str(lease_b.id)] is True


def test_reactivating_terminated_lease_is_rejected(lease_factory, session):
    """撤销退租要重新占位：工位已被别的有效租约拿走时，UPDATE 命中排他冲突并回滚。"""
    from space_lease.models import Lease
    from space_lease.schemas import LeaseStatusUpdate
    from space_lease.services import lease_service
    from tests.conftest import ORG

    lease_a = lease_factory(slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])
    lease_service.change_status(
        session, ORG, lease_a.id,
        LeaseStatusUpdate(status="terminated", terminated_on=date(2026, 3, 31),
                          termination_reason_code="lease_end"),
    )
    lease_factory(company_id=COMPANY_B, start=date(2026, 2, 1), end=date(2026, 8, 31),
                  slots=[(WS_1, date(2026, 2, 1), date(2026, 8, 31))])

    with pytest.raises(errors.ProblemError) as excinfo:
        lease_service.change_status(session, ORG, lease_a.id,
                                    LeaseStatusUpdate(status="active"))
    assert excinfo.value.status == 409
    assert excinfo.value.code == "WORKSTATION_CONFLICT"
    assert excinfo.value.details[0]["lease_id"] != str(lease_a.id)

    session.expire_all()
    assert session.get(Lease, lease_a.id).status == "terminated"


def test_pending_lease_also_occupies(lease_factory):
    """pending（已签待生效）也预占工位，否则生效当天才会发现撞车。"""
    lease_factory(status="pending", slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])
    with pytest.raises(errors.ProblemError) as excinfo:
        lease_factory(company_id=COMPANY_B, start=date(2026, 2, 1), end=date(2026, 4, 30),
                      slots=[(WS_1, date(2026, 2, 1), date(2026, 4, 30))])
    assert excinfo.value.status == 409
    assert excinfo.value.details[0]["status"] == "pending"


def test_client_cannot_bypass_constraint_by_setting_occupying(conn):
    """自填 occupying=false 会被触发器按租约状态覆盖回 true，约束照样生效。"""
    lease_a = raw_insert_lease(conn, start=date(2026, 1, 1), end=date(2026, 6, 30))
    raw_insert_slot(conn, lease_id=lease_a, workstation_id=WS_1,
                    start=date(2026, 1, 1), end=date(2026, 6, 30), occupying=False)
    occupying = conn.exec_driver_sql(
        "SELECT occupying FROM lease_workstation WHERE workstation_id = %s", (WS_1,)
    ).scalar_one()
    assert occupying is True

    lease_b = raw_insert_lease(conn, start=date(2026, 2, 1), end=date(2026, 8, 31),
                               company_id=COMPANY_B)
    with pytest.raises(IntegrityError) as excinfo:
        raw_insert_slot(conn, lease_id=lease_b, workstation_id=WS_1,
                        start=date(2026, 2, 1), end=date(2026, 8, 31),
                        occupying=False, commit=False)
    assert isinstance(excinfo.value.orig, psycopg.errors.ExclusionViolation)
    conn.rollback()


def test_slot_outside_lease_period_rejected_by_trigger(conn):
    lease_a = raw_insert_lease(conn, start=date(2026, 1, 1), end=date(2026, 3, 31))
    with pytest.raises(IntegrityError) as excinfo:
        raw_insert_slot(conn, lease_id=lease_a, workstation_id=WS_1,
                        start=date(2026, 1, 1), end=date(2026, 6, 30), commit=False)
    assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)
    assert "超出租约区间" in str(excinfo.value)
    conn.rollback()


def test_soft_deleted_slot_releases_workstation(conn):
    lease_a = raw_insert_lease(conn, start=date(2026, 1, 1), end=date(2026, 6, 30))
    slot = raw_insert_slot(conn, lease_id=lease_a, workstation_id=WS_1,
                           start=date(2026, 1, 1), end=date(2026, 6, 30))
    conn.exec_driver_sql(
        "UPDATE lease_workstation SET deleted_at = now() WHERE id = %s", (slot,)
    )
    conn.commit()

    lease_b = raw_insert_lease(conn, start=date(2026, 2, 1), end=date(2026, 5, 31),
                               company_id=COMPANY_B)
    raw_insert_slot(conn, lease_id=lease_b, workstation_id=WS_1,
                    start=date(2026, 2, 1), end=date(2026, 5, 31))
    assert count_rows(conn, "lease_workstation") == 2


def test_different_workstations_do_not_conflict(lease_factory):
    lease_factory(slots=[(WS_1, date(2026, 1, 1), date(2026, 6, 30))])
    lease_b = lease_factory(company_id=COMPANY_B,
                            slots=[(WS_2, date(2026, 1, 1), date(2026, 6, 30))])
    assert lease_b.id is not None
