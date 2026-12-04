"""SQLAlchemy 2 models: lease + lease_workstation (工位占用关系).

金额字段一律以「分」存整数（BIGINT / INTEGER），不使用 NUMERIC / FLOAT。
工位互斥由 PostgreSQL 排他约束保证（见 migrations/versions/0001_lease_occupancy.py）：

    ALTER TABLE lease_workstation ADD CONSTRAINT lws_no_overlap
      EXCLUDE USING gist (
        workstation_id WITH =,
        daterange(start_date, end_date, '[]') WITH &&
      ) WHERE (occupying AND deleted_at IS NULL);

`occupying` 是「该租约此刻是否占用工位」的物化标记，只由数据库触发器维护
（租约状态/软删变化时同步），应用层不能自行写入，避免出现「状态已终止但工位
仍被占着」或「手工把 occupying 置 false 绕过约束」。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# 租约状态机：pending（已签待生效，预占工位）→ active → expiring → renewed / terminated
LEASE_STATUSES: tuple[str, ...] = ("pending", "active", "expiring", "renewed", "terminated")
# 除 terminated 之外的都算「有效租约」：占据工位、参与互斥
OCCUPYING_STATUSES: tuple[str, ...] = ("pending", "active", "expiring", "renewed")
# 退租原因编码（枚举白名单，不用自由文本）
TERMINATION_REASON_CODES: tuple[str, ...] = (
    "lease_end",       # 到期不续
    "early_exit",      # 提前退租
    "relocation",      # 搬迁
    "breach",          # 违约清退
    "non_payment",     # 欠费清退
    "other",           # 其他
)

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class OrgScopedMixin:
    """统一列：id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at。"""

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


class Lease(OrgScopedMixin, Base):
    __tablename__ = "lease"

    # 关联合同：S2-CRM 合同工单未落地，先存 UUID，落地后补外键（见 README 对接点）
    company_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    contract_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 金额：整数分
    monthly_rent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deposit_cents: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    rent_free_days: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    renewal_intent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    terminated_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    termination_reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)

    workstations: Mapped[list["LeaseWorkstation"]] = relationship(
        back_populates="lease", cascade="all, delete-orphan", order_by="LeaseWorkstation.start_date"
    )

    __table_args__ = (
        CheckConstraint(_in_list("status", LEASE_STATUSES), name="status"),
        CheckConstraint("end_date >= start_date", name="period"),
        CheckConstraint("monthly_rent_cents >= 0", name="rent_cents_nonnegative"),
        CheckConstraint("deposit_cents >= 0", name="deposit_cents_nonnegative"),
        CheckConstraint(
            "rent_free_days >= 0 AND rent_free_days <= (end_date - start_date)", name="rent_free_days"
        ),
        # 终止态必须同时有退租日与原因码；非终止态两者都必须为空
        CheckConstraint(
            "(status = 'terminated') = (terminated_on IS NOT NULL "
            "AND termination_reason_code IS NOT NULL)",
            name="termination_fields",
        ),
        CheckConstraint(
            "terminated_on IS NULL OR terminated_on BETWEEN start_date AND end_date",
            name="terminated_on_window",
        ),
        CheckConstraint(
            "termination_reason_code IS NULL OR " + _in_list("termination_reason_code", TERMINATION_REASON_CODES),
            name="termination_reason",
        ),
        Index("ix_lease_org_company_status", "org_id", "company_id", "status"),
        Index("ix_lease_org_period", "org_id", "start_date", "end_date"),
    )


class LeaseWorkstation(OrgScopedMixin, Base):
    """租约 × 工位占用区间。同一工位同一时段只允许一条 occupying 记录。"""

    __tablename__ = "lease_workstation"

    lease_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("lease.id", ondelete="CASCADE"), nullable=False
    )
    workstation_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 只读标记：由触发器按租约状态/软删维护，应用层写入会被覆盖
    occupying: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    lease: Mapped[Lease] = relationship(back_populates="workstations")

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="period"),
        # 核心：同一工位、同一时段（闭区间）只允许一份有效租约
        ExcludeConstraint(
            (text("workstation_id"), "="),
            (text("daterange(start_date, end_date, '[]')"), "&&"),
            using="gist",
            where=text("occupying AND deleted_at IS NULL"),
            name="lws_no_overlap",
        ),
        Index("ix_lws_lease_id", "lease_id"),
        Index("ix_lws_org_workstation", "org_id", "workstation_id"),
    )
