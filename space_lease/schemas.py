"""Pydantic 模型：金额字段一律 int（分），不接受浮点。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

LEASE_STATUS = Literal["pending", "active", "expiring", "renewed", "terminated"]
# 创建时不允许直接落 terminated（要终止请走 PATCH /status，保证退租日与原因码成对）
LEASE_CREATE_STATUS = Literal["pending", "active", "expiring", "renewed"]
REASON_CODE = Literal["lease_end", "early_exit", "relocation", "breach", "non_payment", "other"]

CENTS = Field(ge=0, description="整数，单位：分", strict=True)


class WorkstationSlotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workstation_id: uuid.UUID
    start_date: date
    end_date: date
    note: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _period(self) -> "WorkstationSlotIn":
        if self.end_date < self.start_date:
            raise ValueError("占用结束日不能早于开始日")
        return self


class LeaseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: uuid.UUID
    contract_id: uuid.UUID | None = None
    start_date: date
    end_date: date
    monthly_rent_cents: int = CENTS
    deposit_cents: int = Field(default=0, ge=0, strict=True)
    rent_free_days: int = Field(default=0, ge=0, strict=True)
    renewal_intent: bool = False
    status: LEASE_CREATE_STATUS = "pending"
    workstations: list[WorkstationSlotIn] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _period(self) -> "LeaseCreate":
        if self.end_date < self.start_date:
            raise ValueError("租约到期日不能早于起租日")
        days = (self.end_date - self.start_date).days
        if self.rent_free_days > days:
            raise ValueError(f"免租期 {self.rent_free_days} 天超过租约天数 {days} 天")
        for slot in self.workstations:
            if slot.start_date < self.start_date or slot.end_date > self.end_date:
                raise ValueError(
                    f"工位 {slot.workstation_id} 的占用区间超出租约区间"
                    f"（{self.start_date} ~ {self.end_date}）"
                )
        return self


class LeaseStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: LEASE_STATUS
    terminated_on: date | None = None
    termination_reason_code: REASON_CODE | None = None

    @model_validator(mode="after")
    def _termination_pair(self) -> "LeaseStatusUpdate":
        if self.status == "terminated":
            if self.terminated_on is None or self.termination_reason_code is None:
                raise ValueError("退租必须同时提供 terminated_on 与 termination_reason_code")
        elif self.terminated_on is not None or self.termination_reason_code is not None:
            raise ValueError("非 terminated 状态不能携带退租日/原因码")
        return self


class WorkstationSlotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workstation_id: uuid.UUID
    start_date: date
    end_date: date
    occupying: bool
    deleted_at: datetime | None = None


class LeaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    company_id: uuid.UUID
    contract_id: uuid.UUID | None
    start_date: date
    end_date: date
    monthly_rent_cents: int
    deposit_cents: int
    rent_free_days: int
    renewal_intent: bool
    status: str
    terminated_on: date | None
    termination_reason_code: str | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    workstations: list[WorkstationSlotOut] = Field(default_factory=list)


class OccupancyOut(BaseModel):
    lease_workstation_id: uuid.UUID
    lease_id: uuid.UUID
    company_id: uuid.UUID
    status: str
    workstation_id: uuid.UUID
    start_date: date
    end_date: date
