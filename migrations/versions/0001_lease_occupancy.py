"""lease / lease_workstation 模型、排他约束与占用标记触发器

Revision ID: 0001_lease_occupancy
Revises:
Create Date: 2026-12-04

设计要点
--------
1. 金额一律 BIGINT/INTEGER 存「分」，不用 NUMERIC/FLOAT，避免浮点误差。
2. lease_workstation 用 PostgreSQL 排他约束保证「同一工位同一时段只属于一份有效租约」：
       EXCLUDE USING gist (workstation_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
       WHERE (occupying AND deleted_at IS NULL)
   - daterange 用 '[]'（起止都含），因此前一份 3/31 到期、后一份 4/1 起租不重叠，可以保存。
   - WHERE 让 terminated 租约与已软删的占用关系自动退出约束范围。
   - workstation_id 的 = 比较需要 btree_gist 扩展提供 GiST 操作符类。
3. occupying 只由触发器维护（应用层写入会被覆盖），保证状态与约束永远一致：
   - BEFORE INSERT/UPDATE ON lease_workstation：按 lease.status / lease.deleted_at 重算，
     并校验占用区间必须落在租约区间内。
   - AFTER UPDATE OF status/deleted_at ON lease：把新状态同步到该租约的全部占用行。
     触发 reactivated 时若与其他有效租约重叠，UPDATE 会命中外键式排他冲突，整个事务回滚，
     不会出现「恢复租约把工位悄悄抢回来」。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_lease_occupancy"
down_revision = None
branch_labels = None
depends_on = None

LEASE_STATUSES = ("pending", "active", "expiring", "renewed", "terminated")
REASONS = ("lease_end", "early_exit", "relocation", "breach", "non_payment", "other")


def _in_list(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "lease",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("monthly_rent_cents", sa.BigInteger(), nullable=False),
        sa.Column("deposit_cents", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("rent_free_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("renewal_intent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("terminated_on", sa.Date(), nullable=True),
        sa.Column("termination_reason_code", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_lease"),
        sa.CheckConstraint(f"status IN {_in_list(LEASE_STATUSES)}", name="status"),
        sa.CheckConstraint("end_date >= start_date", name="period"),
        sa.CheckConstraint("monthly_rent_cents >= 0", name="rent_cents_nonnegative"),
        sa.CheckConstraint("deposit_cents >= 0", name="deposit_cents_nonnegative"),
        sa.CheckConstraint(
            "rent_free_days >= 0 AND rent_free_days <= (end_date - start_date)",
            name="rent_free_days",
        ),
        sa.CheckConstraint(
            "(status = 'terminated') = (terminated_on IS NOT NULL "
            "AND termination_reason_code IS NOT NULL)",
            name="termination_fields",
        ),
        sa.CheckConstraint(
            "terminated_on IS NULL OR terminated_on BETWEEN start_date AND end_date",
            name="terminated_on_window",
        ),
        sa.CheckConstraint(
            f"termination_reason_code IS NULL OR termination_reason_code IN {_in_list(REASONS)}",
            name="termination_reason",
        ),
    )
    op.create_index("ix_lease_org_id", "lease", ["org_id"])
    op.create_index("ix_lease_site_id", "lease", ["site_id"])
    op.create_index("ix_lease_org_company_status", "lease", ["org_id", "company_id", "status"])
    op.create_index("ix_lease_org_period", "lease", ["org_id", "start_date", "end_date"])

    op.create_table(
        "lease_workstation",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lease_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workstation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("occupying", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_lease_workstation"),
        sa.ForeignKeyConstraint(["lease_id"], ["lease.id"], name="fk_lease_workstation_lease_id",
                                ondelete="CASCADE"),
        sa.CheckConstraint("end_date >= start_date", name="period"),
    )
    op.create_index("ix_lease_workstation_org_id", "lease_workstation", ["org_id"])
    op.create_index("ix_lease_workstation_site_id", "lease_workstation", ["site_id"])
    op.create_index("ix_lws_lease_id", "lease_workstation", ["lease_id"])
    op.create_index("ix_lws_org_workstation", "lease_workstation", ["org_id", "workstation_id"])

    # ---- 核心：工位时段互斥（排他约束） ----
    op.execute(
        """
        ALTER TABLE lease_workstation
          ADD CONSTRAINT lws_no_overlap
          EXCLUDE USING gist (
            workstation_id WITH =,
            daterange(start_date, end_date, '[]') WITH &&
          ) WHERE (occupying AND deleted_at IS NULL)
        """
    )

    # ---- occupying 标记：只由触发器维护 ----
    op.execute(
        """
        CREATE OR REPLACE FUNCTION lease_ws_sync_occupying() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            l_status  text;
            l_deleted timestamptz;
            l_start   date;
            l_end     date;
        BEGIN
            SELECT status, deleted_at, start_date, end_date
              INTO l_status, l_deleted, l_start, l_end
              FROM lease WHERE id = NEW.lease_id;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'lease % 不存在', NEW.lease_id
                    USING ERRCODE = '23503', CONSTRAINT = 'fk_lease_workstation_lease_id';
            END IF;

            IF NEW.start_date < l_start OR NEW.end_date > l_end THEN
                RAISE EXCEPTION '占用区间 % ~ % 超出租约区间 % ~ %',
                        NEW.start_date, NEW.end_date, l_start, l_end
                    USING ERRCODE = '23514', CONSTRAINT = 'ck_lease_workstation_period_within_lease';
            END IF;

            NEW.occupying := (l_deleted IS NULL AND l_status <> 'terminated');
            NEW.updated_at := now();
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_lws_sync_occupying
          BEFORE INSERT OR UPDATE ON lease_workstation
          FOR EACH ROW EXECUTE FUNCTION lease_ws_sync_occupying();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION lease_sync_ws_occupying() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status
               OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
                UPDATE lease_workstation
                   SET occupying = (NEW.deleted_at IS NULL AND NEW.status <> 'terminated'),
                       updated_at = now()
                 WHERE lease_id = NEW.id AND deleted_at IS NULL;
            END IF;
            RETURN NULL;
        END $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_lease_sync_ws_occupying
          AFTER UPDATE ON lease
          FOR EACH ROW EXECUTE FUNCTION lease_sync_ws_occupying();
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN NEW.updated_at := now(); RETURN NEW; END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_lease_touch BEFORE UPDATE ON lease "
        "FOR EACH ROW EXECUTE FUNCTION touch_updated_at();"
    )
    op.execute(
        "CREATE TRIGGER trg_lws_touch BEFORE UPDATE ON lease_workstation "
        "FOR EACH ROW EXECUTE FUNCTION touch_updated_at();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_lws_touch ON lease_workstation")
    op.execute("DROP TRIGGER IF EXISTS trg_lease_touch ON lease")
    op.execute("DROP TRIGGER IF EXISTS trg_lease_sync_ws_occupying ON lease")
    op.execute("DROP TRIGGER IF EXISTS trg_lws_sync_occupying ON lease_workstation")
    op.execute("DROP FUNCTION IF EXISTS lease_sync_ws_occupying()")
    op.execute("DROP FUNCTION IF EXISTS lease_ws_sync_occupying()")
    op.execute("DROP FUNCTION IF EXISTS touch_updated_at()")
    op.drop_table("lease_workstation")
    op.drop_table("lease")
