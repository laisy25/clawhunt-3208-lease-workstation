"""只读查询：冲突探测与工位占用视图。"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

from space_lease.models import LeaseWorkstation
from space_lease.schemas import OccupancyOut, WorkstationSlotIn

_CONFLICT_SQL = text(
    """
    SELECT lw.id            AS lease_workstation_id,
           lw.workstation_id,
           lw.start_date,
           lw.end_date,
           lw.lease_id,
           l.company_id,
           l.status
      FROM lease_workstation lw
      JOIN lease l ON l.id = lw.lease_id
     WHERE lw.org_id = :org_id
       AND lw.deleted_at IS NULL
       AND lw.occupying
       AND lw.workstation_id = ANY(:ws_ids)
       AND lw.start_date <= :hi
       AND lw.end_date >= :lo
     ORDER BY lw.workstation_id, lw.start_date
    """
)


def _overlaps(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    # 闭区间：a.end == b.start 也算重叠；a.end + 1 day == b.start 才算首尾相接
    return a_start <= b_end and b_start <= a_end


def find_conflicts(
    session: Session,
    org_id: uuid.UUID,
    slots: list[WorkstationSlotIn] | list[tuple[uuid.UUID, date, date]],
    *,
    exclude_lease_id: uuid.UUID | None = None,
) -> list[dict]:
    """返回与给定占用区间重叠、且仍占位的既有记录（用于 409 明细与自检）。"""
    if not slots:
        return []
    norm: list[tuple[uuid.UUID, date, date]] = [
        s if isinstance(s, tuple) else (s.workstation_id, s.start_date, s.end_date) for s in slots
    ]
    rows = session.execute(
        _CONFLICT_SQL,
        {
            "org_id": org_id,
            "ws_ids": [str(ws) for ws, _, _ in norm],
            "lo": min(s for _, s, _ in norm),
            "hi": max(e for _, _, e in norm),
        },
    ).mappings()
    found: list[dict] = []
    for row in rows:
        if exclude_lease_id is not None and row["lease_id"] == exclude_lease_id:
            continue
        for ws, start, end in norm:
            if row["workstation_id"] == ws and _overlaps(start, end, row["start_date"], row["end_date"]):
                found.append(
                    {
                        "lease_workstation_id": str(row["lease_workstation_id"]),
                        "lease_id": str(row["lease_id"]),
                        "workstation_id": str(row["workstation_id"]),
                        "company_id": str(row["company_id"]),
                        "status": row["status"],
                        "start_date": row["start_date"].isoformat(),
                        "end_date": row["end_date"].isoformat(),
                        "requested_start_date": start.isoformat(),
                        "requested_end_date": end.isoformat(),
                    }
                )
                break
    return found


def list_occupancy(
    session: Session,
    org_id: uuid.UUID,
    workstation_id: uuid.UUID,
    window_start: date | None = None,
    window_end: date | None = None,
) -> list[OccupancyOut]:
    stmt = (
        "SELECT lw.id AS lease_workstation_id, lw.lease_id, l.company_id, l.status, "
        "lw.workstation_id, lw.start_date, lw.end_date "
        "FROM lease_workstation lw JOIN lease l ON l.id = lw.lease_id "
        "WHERE lw.org_id = :org_id AND lw.deleted_at IS NULL AND lw.occupying "
        "AND lw.workstation_id = :ws_id"
    )
    params: dict = {"org_id": org_id, "ws_id": workstation_id}
    if window_start is not None:
        stmt += " AND lw.end_date >= :ws_from"
        params["ws_from"] = window_start
    if window_end is not None:
        stmt += " AND lw.start_date <= :ws_to"
        params["ws_to"] = window_end
    stmt += " ORDER BY lw.start_date"
    rows = session.execute(text(stmt), params).mappings().all()
    return [
        OccupancyOut(
            lease_workstation_id=r["lease_workstation_id"],
            lease_id=r["lease_id"],
            company_id=r["company_id"],
            status=r["status"],
            workstation_id=r["workstation_id"],
            start_date=r["start_date"],
            end_date=r["end_date"],
        )
        for r in rows
    ]


def occupying_rows(session: Session, lease_id: uuid.UUID) -> list[LeaseWorkstation]:
    return (
        session.query(LeaseWorkstation)
        .filter(LeaseWorkstation.lease_id == lease_id, LeaseWorkstation.deleted_at.is_(None))
        .order_by(LeaseWorkstation.start_date)
        .all()
    )
