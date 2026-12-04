"""租约与工位占用接口。"""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Body, Depends, Query, Response
from sqlalchemy.orm import Session

from space_lease import queries, schemas
from space_lease.api.deps import Principal, get_principal, require
from space_lease.db import get_session
from space_lease.services import lease_service

router = APIRouter(prefix="/api/v1", tags=["lease"])

PERM_READ = "space.lease.read"
PERM_WRITE = "space.lease.write"


@router.post("/leases", response_model=schemas.LeaseOut, status_code=201)
def create_lease(
    payload: schemas.LeaseCreate,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_WRITE)
    lease = lease_service.create_lease(
        session, principal.org_id, principal.site_id, principal.user_id, payload
    )
    return schemas.LeaseOut.model_validate(lease)


@router.get("/leases/{lease_id}", response_model=schemas.LeaseOut)
def get_lease(
    lease_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_READ)
    return schemas.LeaseOut.model_validate(
        lease_service.get_lease(session, principal.org_id, lease_id)
    )


@router.post("/leases/{lease_id}/workstations", response_model=schemas.LeaseOut)
def attach_workstations(
    lease_id: uuid.UUID,
    slots: list[schemas.WorkstationSlotIn] = Body(..., min_length=1, max_length=200),
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_WRITE)
    lease = lease_service.attach_workstations(
        session, principal.org_id, principal.site_id, principal.user_id, lease_id, slots
    )
    return schemas.LeaseOut.model_validate(lease)


@router.patch("/leases/{lease_id}/status", response_model=schemas.LeaseOut)
def change_status(
    lease_id: uuid.UUID,
    payload: schemas.LeaseStatusUpdate,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_WRITE)
    lease = lease_service.change_status(session, principal.org_id, lease_id, payload)
    return schemas.LeaseOut.model_validate(lease)


@router.delete("/leases/{lease_id}", status_code=204)
def delete_lease(
    lease_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_WRITE)
    lease_service.soft_delete_lease(session, principal.org_id, lease_id)
    return Response(status_code=204)


@router.get("/workstations/{workstation_id}/occupancy", response_model=list[schemas.OccupancyOut])
def occupancy(
    workstation_id: uuid.UUID,
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
):
    require(principal, PERM_READ)
    return queries.list_occupancy(session, principal.org_id, workstation_id, start, end)
