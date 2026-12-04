"""把关键 schema 定义导出到 evidence/schema.txt，便于评审直接看排他约束与触发器。"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evidence" / "schema.txt"
DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/lease_test"

QUERIES = [
    ("server", "SELECT version()"),
    ("tables", "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1"),
    (
        "constraints",
        "SELECT conrelid::regclass::text AS table_name, conname, pg_get_constraintdef(oid) "
        "FROM pg_constraint WHERE connamespace='public'::regnamespace AND conrelid <> 0 "
        "ORDER BY 1, 2",
    ),
    ("triggers", "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger "
                 "WHERE NOT tgisinternal ORDER BY 1"),
    ("functions", "SELECT proname FROM pg_proc WHERE pronamespace='public'::regnamespace ORDER BY 1"),
]


def main() -> int:
    dsn = os.environ.get("LEASE_DATABASE_URL", DEFAULT_URL).replace(
        "postgresql+psycopg://", "postgresql://"
    )
    lines: list[str] = []
    with psycopg.connect(dsn) as conn:
        for title, sql in QUERIES:
            lines.append(f"===== {title} =====")
            for row in conn.execute(sql).fetchall():
                lines.append(" | ".join(str(c) for c in row))
            lines.append("")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"[schema] {OUT} ({OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
