"""任意输入 × 标准答案的循环验证（独立于被测代码）。

用固定种子生成 300 组时段对（含固定边界），逐例把数据库排他约束的判定
（插入成功 / 23P01）与纯 Python 闭区间相交公式（标准答案）对账，任一例
不一致即以非 0 退出。结果可复算：同一 seed 必得同一序列与同一结论。

用法（先起 PG 16 并 alembic upgrade head）：
    set LEASE_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/lease_test
    python scripts/verify_arbitrary.py > evidence/arbitrary.txt
退出码：0 = 全部一致；1 = 有偏差。
"""

from __future__ import annotations

import os
import random
import sys
import uuid
from datetime import date, timedelta

import psycopg

BASE = date(2026, 1, 1)
ORG = uuid.UUID("00000000-0000-4000-8000-000000000001")
SITE = uuid.UUID("00000000-0000-4000-8000-000000000002")
COMPANY_A = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
COMPANY_B = uuid.UUID("00000000-0000-4000-8000-0000000000b2")

FIXED_PAIRS = [
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 4, 1), date(2026, 9, 30), "次日相接"),
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 3, 31), date(2026, 9, 30), "同日相接"),
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 4, 2), date(2026, 9, 30), "空一天"),
    (date(2026, 2, 1), date(2026, 5, 31), date(2026, 2, 1), date(2026, 5, 31), "完全相同"),
    (date(2026, 1, 1), date(2026, 12, 31), date(2026, 3, 1), date(2026, 5, 31), "包含"),
    (date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 30), "单日相同"),
    (date(2026, 6, 30), date(2026, 6, 30), date(2026, 7, 1), date(2026, 7, 1), "单日相邻"),
    (date(2026, 1, 1), date(2026, 1, 31), date(2026, 12, 1), date(2026, 12, 31), "完全分离"),
]


def reference_overlap(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    """标准答案：闭区间相交 ⇔ a_start <= b_end 且 b_start <= a_end。"""
    return a_start <= b_end and b_start <= a_end


def build_cases(seed: int = 3208, random_count: int = 292) -> list[tuple[date, date, date, date, str]]:
    cases = list(FIXED_PAIRS)
    rng = random.Random(seed)
    for _ in range(random_count):
        s1 = BASE + timedelta(days=rng.randint(0, 730))
        e1 = s1 + timedelta(days=rng.randint(0, 120))
        s2 = BASE + timedelta(days=rng.randint(0, 730))
        e2 = s2 + timedelta(days=rng.randint(0, 120))
        cases.append((s1, e1, s2, e2, "随机"))
    return cases


def insert_lease(cur, company_id: uuid.UUID, start: date, end: date) -> uuid.UUID:
    cur.execute(
        """
        INSERT INTO lease
            (org_id, site_id, company_id, start_date, end_date,
             monthly_rent_cents, deposit_cents, status)
        VALUES (%s, %s, %s, %s, %s, 100000, 0, 'active')
        RETURNING id
        """,
        (ORG, SITE, company_id, start, end),
    )
    return cur.fetchone()[0]


def insert_slot(cur, lease_id, workstation_id, start: date, end: date) -> None:
    cur.execute(
        """
        INSERT INTO lease_workstation
            (org_id, site_id, lease_id, workstation_id, start_date, end_date)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (ORG, SITE, lease_id, workstation_id, start, end),
    )


def main() -> int:
    dsn = os.environ.get("LEASE_DATABASE_URL")
    if not dsn:
        print("缺少 LEASE_DATABASE_URL", file=sys.stderr)
        return 2
    dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    cases = build_cases()
    matched = 0
    expected_conflicts = 0
    with psycopg.connect(dsn, autocommit=False) as conn:
        for index, (s1, e1, s2, e2, label) in enumerate(cases, start=1):
            workstation_id = uuid.uuid4()
            with conn.cursor() as cur:
                lease_a = insert_lease(cur, COMPANY_A, s1, e1)
                insert_slot(cur, lease_a, workstation_id, s1, e1)
            conn.commit()

            expected = reference_overlap(s1, e1, s2, e2)
            expected_conflicts += int(expected)
            with conn.cursor() as cur:
                lease_b = insert_lease(cur, COMPANY_B, s2, e2)
            try:
                with conn.cursor() as cur:
                    insert_slot(cur, lease_b, workstation_id, s2, e2)
                got = False
                conn.commit()
            except psycopg.errors.ExclusionViolation:
                got = True
                conn.rollback()

            verdict = "OK" if got == expected else "MISMATCH"
            matched += int(got == expected)
            print(
                f"case {index:03d} {label} 第一次[{s1},{e1}] 第二次[{s2},{e2}] "
                f"标准答案={'冲突' if expected else '允许'} 数据库={'冲突' if got else '允许'} {verdict}"
            )

    total = len(cases)
    print(f"\n参考公式：闭区间相交 ⇔ a_start <= b_end 且 b_start <= a_end（独立实现，不复用被测代码）")
    print(f"对账 {matched}/{total} 一致，{total - matched} 例偏差；其中预期冲突 {expected_conflicts} 例")
    if matched != total:
        return 1
    print("exit code 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
