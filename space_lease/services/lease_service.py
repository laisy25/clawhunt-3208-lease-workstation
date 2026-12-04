"""租约服务：所有写入都在单个事务里完成，冲突统一映射为 409。"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from space_lease import errors
from space_lease.models import Lease, LeaseWorkstation
from space_lease.queries import find_conflicts
from space_lease.schemas import LeaseCreate, LeaseStatusUpdate, WorkstationSlotIn

# 状态机：pending（已签待生效）→ active → expiring → renewed，任意时刻可 terminated
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"active", "terminated"},
    "active": {"expiring", "renewed", "terminated"},
    "expiring": {"renewed", "terminated"},
    "renewed": {"expiring", "terminated"},
    "terminated": {"active", "pending"},  # 撤销退租：重新占位，若已被别人占用会冲突
}


def _sqlstate(exc: IntegrityError) -> str | None:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None)


def _as_conflict(session: Session, org_id: uuid.UUID, slots: list[WorkstationSlotIn],
                 *, exclude_lease_id: uuid.UUID | None = None) -> errors.ProblemError:
    details = find_conflicts(session, org_id, slots, exclude_lease_id=exclude_lease_id)
    if not details:
        raise errors.ProblemError(
            409,
            "WORKSTATION_CONFLICT",
            "请求内的工位占用区间互相重叠，无法同时落库",
            [],
        )
    return errors.workstation_conflict(details)


def _get_lease(session: Session, org_id: uuid.UUID, lease_id: uuid.UUID, *, for_update: bool = False) -> Lease:
    stmt = (
        select(Lease)
        .options(selectinload(Lease.workstations))
        .where(Lease.id == lease_id, Lease.org_id == org_id, Lease.deleted_at.is_(None))
        # 触发器会改 occupying；同一 session 里必须重读，否则返回的还是旧标记
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    lease = session.execute(stmt).scalar_one_or_none()
    if lease is None:
        raise errors.not_found()
    return lease


def create_lease(session: Session, org_id: uuid.UUID, site_id: uuid.UUID,
                 created_by: uuid.UUID | None, payload: LeaseCreate) -> Lease:
    lease = Lease(
        org_id=org_id,
        site_id=site_id,
        created_by=created_by,
        company_id=payload.company_id,
        contract_id=payload.contract_id,
        start_date=payload.start_date,
        end_date=payload.end_date,
        monthly_rent_cents=payload.monthly_rent_cents,
        deposit_cents=payload.deposit_cents,
        rent_free_days=payload.rent_free_days,
        renewal_intent=payload.renewal_intent,
        status=payload.status,
    )
    session.add(lease)
    try:
        session.flush()
        for slot in payload.workstations:
            session.add(
                LeaseWorkstation(
                    org_id=org_id,
                    site_id=site_id,
                    created_by=created_by,
                    lease_id=lease.id,
                    workstation_id=slot.workstation_id,
                    start_date=slot.start_date,
                    end_date=slot.end_date,
                    note=slot.note,
                )
            )
        session.flush()
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        state = _sqlstate(exc)
        if state == "23P01":  # exclusion_violation
            raise _as_conflict(session, org_id, payload.workstations) from exc
        raise
    session.refresh(lease)
    return lease


def attach_workstations(session: Session, org_id: uuid.UUID, site_id: uuid.UUID,
                        created_by: uuid.UUID | None, lease_id: uuid.UUID,
                        slots: list[WorkstationSlotIn]) -> Lease:
    lease = _get_lease(session, org_id, lease_id)
    if lease.status == "terminated":
        raise errors.ProblemError(422, "LEASE_TERMINATED", "已终止的租约不能新增工位占用")
    for slot in slots:
        if slot.start_date < lease.start_date or slot.end_date > lease.end_date:
            raise errors.ProblemError(
                422,
                "SLOT_OUT_OF_LEASE_PERIOD",
                "工位占用区间必须落在租约起止日内",
                [{"workstation_id": str(slot.workstation_id),
                  "lease_start": lease.start_date.isoformat(),
                  "lease_end": lease.end_date.isoformat()}],
            )
    try:
        for slot in slots:
            session.add(
                LeaseWorkstation(
                    org_id=org_id,
                    site_id=site_id,
                    created_by=created_by,
                    lease_id=lease.id,
                    workstation_id=slot.workstation_id,
                    start_date=slot.start_date,
                    end_date=slot.end_date,
                    note=slot.note,
                )
            )
        session.flush()
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if _sqlstate(exc) == "23P01":
            raise _as_conflict(session, org_id, slots) from exc
        raise
    return _get_lease(session, org_id, lease_id)


def change_status(session: Session, org_id: uuid.UUID, lease_id: uuid.UUID,
                  payload: LeaseStatusUpdate) -> Lease:
    lease = _get_lease(session, org_id, lease_id, for_update=True)
    if payload.status != lease.status and payload.status not in ALLOWED_TRANSITIONS[lease.status]:
        raise errors.invalid_transition(lease.status, payload.status)
    if payload.status == "terminated":
        if not (lease.start_date <= payload.terminated_on <= lease.end_date):
            raise errors.ProblemError(
                422, "TERMINATED_ON_OUT_OF_PERIOD",
                "退租日必须落在租约起止日内",
                [{"terminated_on": payload.terminated_on.isoformat()}],
            )
        lease.terminated_on = payload.terminated_on
        lease.termination_reason_code = payload.termination_reason_code
    else:
        lease.terminated_on = None
        lease.termination_reason_code = None
    # 回滚会清掉 ORM 状态，先把本租约的占用区间抓出来，冲突明细才有话可说
    slots = [
        WorkstationSlotIn(workstation_id=ws.workstation_id,
                          start_date=ws.start_date, end_date=ws.end_date)
        for ws in lease.workstations if ws.deleted_at is None
    ]
    lease.status = payload.status
    try:
        session.flush()  # AFTER UPDATE 触发器在这里重算 occupying，可能触发排他冲突
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if _sqlstate(exc) == "23P01":
            raise _as_conflict(session, org_id, slots, exclude_lease_id=lease_id) from exc
        raise
    return _get_lease(session, org_id, lease_id)


def soft_delete_lease(session: Session, org_id: uuid.UUID, lease_id: uuid.UUID) -> None:
    lease = _get_lease(session, org_id, lease_id, for_update=True)
    lease.deleted_at = datetime.now(timezone.utc)  # 触发器把占用行 occupying 置 false，工位释放
    session.flush()
    session.commit()


def get_lease(session: Session, org_id: uuid.UUID, lease_id: uuid.UUID) -> Lease:
    return _get_lease(session, org_id, lease_id)


def workspace_slots_for(lease: Lease, start: date | None = None, end: date | None = None) -> list[dict]:
    out = []
    for ws in lease.workstations:
        if ws.deleted_at is not None:
            continue
        if start and ws.end_date < start:
            continue
        if end and ws.start_date > end:
            continue
        out.append(
            {
                "workstation_id": str(ws.workstation_id),
                "start_date": ws.start_date.isoformat(),
                "end_date": ws.end_date.isoformat(),
                "occupying": bool(ws.occupying),
            }
        )
    return out
