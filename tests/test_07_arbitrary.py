"""任意时段输入 × 独立标准答案：把数据库判定与纯 Python 参考实现逐例对账。

参考实现只用一行闭区间相交公式（标准答案），不复用被测代码；用例包含
固定边界（次日相接、同日相接、隔一天、包含、完全相同、单日）与 40 组
由固定种子生成器产出的随机区间。任何一例不一致即失败。
"""

from __future__ import annotations

import random
import uuid
from datetime import date, timedelta

import psycopg
from sqlalchemy.exc import IntegrityError

from tests.support import count_rows, raw_insert_lease, raw_insert_slot

BASE = date(2026, 1, 1)

FIXED_PAIRS: list[tuple[date, date, date, date]] = [
    # 前一份 01-01~03-31，后一份 04-01 起租：首尾相接（次日），允许
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 4, 1), date(2026, 9, 30)),
    # 同日相接（都是 03-31）：闭区间相交，拒绝
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 3, 31), date(2026, 9, 30)),
    # 空一天：允许
    (date(2026, 1, 1), date(2026, 3, 31), date(2026, 4, 2), date(2026, 9, 30)),
    # 完全相同：拒绝
    (date(2026, 2, 1), date(2026, 5, 31), date(2026, 2, 1), date(2026, 5, 31)),
    # 包含：拒绝
    (date(2026, 1, 1), date(2026, 12, 31), date(2026, 3, 1), date(2026, 5, 31)),
    # 单日相同：拒绝
    (date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 30)),
    # 单日相邻：允许
    (date(2026, 6, 30), date(2026, 6, 30), date(2026, 7, 1), date(2026, 7, 1)),
    # 完全分离：允许
    (date(2026, 1, 1), date(2026, 1, 31), date(2026, 12, 1), date(2026, 12, 31)),
]


def reference_overlap(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    """标准答案：闭区间 [start, end] 相交当且仅当 a_start <= b_end 且 b_start <= a_end。"""
    return a_start <= b_end and b_start <= a_end


def _random_pairs(seed: int = 3208, count: int = 40) -> list[tuple[date, date, date, date]]:
    rng = random.Random(seed)
    pairs = []
    for _ in range(count):
        s1 = BASE + timedelta(days=rng.randint(0, 730))
        e1 = s1 + timedelta(days=rng.randint(0, 120))
        s2 = BASE + timedelta(days=rng.randint(0, 730))
        e2 = s2 + timedelta(days=rng.randint(0, 120))
        pairs.append((s1, e1, s2, e2))
    return pairs


def test_arbitrary_intervals_match_reference(conn):
    pairs = FIXED_PAIRS + _random_pairs()
    expected_conflicts = 0
    for index, (s1, e1, s2, e2) in enumerate(pairs, start=1):
        workstation_id = uuid.uuid4()  # 每例独立工位，互不干扰
        lease_a = raw_insert_lease(conn, start=s1, end=e1)
        raw_insert_slot(conn, lease_id=lease_a, workstation_id=workstation_id, start=s1, end=e1)

        lease_b = raw_insert_lease(conn, start=s2, end=e2)
        expected = reference_overlap(s1, e1, s2, e2)
        if expected:
            expected_conflicts += 1
        try:
            raw_insert_slot(
                conn, lease_id=lease_b, workstation_id=workstation_id,
                start=s2, end=e2, commit=False,
            )
            got = False
            conn.commit()
        except IntegrityError as exc:
            got = True
            assert isinstance(exc.orig, psycopg.errors.ExclusionViolation)
            conn.rollback()

        assert got == expected, (
            f"case {index} 与标准答案不一致：第一次 [{s1},{e1}]，第二次 [{s2},{e2}]，"
            f"标准答案={'冲突' if expected else '允许'}，数据库={'冲突' if got else '允许'}"
        )

    assert count_rows(conn, "lease_workstation") == len(pairs) * 2 - expected_conflicts
    assert len(pairs) == len(FIXED_PAIRS) + 40
