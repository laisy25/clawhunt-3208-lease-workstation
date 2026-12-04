"""跑全部测试并写 evidence/tests.txt（UTF-8，pytest 汇总行原样保留）。

用法：
    python scripts/run_tests.py            # 用环境变量 LEASE_DATABASE_URL 的库
证据文件内容 = 环境信息(几行) + pytest 原始输出。
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "evidence" / "tests.txt"
DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/lease_test"


def pg_version() -> str:
    import psycopg

    dsn = os.environ.get("LEASE_DATABASE_URL", DEFAULT_URL).replace(
        "postgresql+psycopg://", "postgresql://"
    )
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            return conn.execute("SHOW server_version").fetchone()[0]
    except Exception as exc:  # 探针失败要在证据里留痕，不静默
        return f"unavailable ({exc})"


def main() -> int:
    os.environ.setdefault("LEASE_DATABASE_URL", DEFAULT_URL)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    header = [
        "# S2-SPACE-003 租约模型与工位排他约束 · 测试证据",
        f"# 生成时间(UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"# Python: {platform.python_version()} / {platform.platform()}",
        f"# PostgreSQL server_version: {pg_version()}",
        f"# 数据库: {os.environ.get('LEASE_DATABASE_URL', DEFAULT_URL)}",
        f"# 命令: {sys.executable} -m pytest -q (cwd={ROOT})",
        "# ---- pytest 原始输出 ----",
        "",
    ]
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(header) + output, encoding="utf-8")
    sys.stdout.write(output)
    print(f"\n[evidence] {EVIDENCE} ({EVIDENCE.stat().st_size} bytes, utf-8)")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
