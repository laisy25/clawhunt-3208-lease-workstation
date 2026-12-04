"""真 HTTP 冒烟：起 uvicorn → 用 httpx 走真实网络请求 → 落 evidence/smoke.txt。

覆盖「建租约 → 重叠被 409 拦下 → 首尾相接可以建 → 终止退租释放工位 → 立刻能再租」。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evidence" / "smoke.txt"
DEFAULT_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/lease_dev"


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


PORT = int(os.environ.get("SMOKE_PORT") or 0) or _free_port()
BASE = f"http://127.0.0.1:{PORT}"

ORG = "11111111-1111-4111-8111-111111111111"
SITE = "11111111-1111-4111-8111-111111111112"
USER = "11111111-1111-4111-8111-111111111113"
COMPANY_A = "11111111-1111-4111-8111-1111111111a1"
COMPANY_B = "11111111-1111-4111-8111-1111111111b2"
WS = str(uuid.uuid4())  # 每次冒烟用新工位，脚本可反复跑，互不干扰
HEADERS = {
    "X-Org-Id": ORG,
    "X-Site-Id": SITE,
    "X-User-Id": USER,
    "X-Permissions": "space.lease.read,space.lease.write",
}

lines: list[str] = []


def log(text: str = "") -> None:
    lines.append(text)
    print(text)


def record(label: str, resp: httpx.Response) -> None:
    log(f"\n### {label}")
    log(f">>> {resp.request.method} {resp.request.url.path}")
    try:
        body = resp.request.content.decode("utf-8")
        if body:
            log(f">>> {body}")
    except Exception:
        pass
    log(f"<<< {resp.status_code}")
    log(json.dumps(resp.json(), ensure_ascii=False, indent=2) if resp.content else "")


def wait_ready(client: httpx.Client, deadline_s: float = 40.0) -> bool:
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            resp = client.get(f"{BASE}/healthz", timeout=1.0)
            # 端口可能被别的进程占着：必须确认是我们自己的服务
            if resp.status_code == 200 and resp.json() == {"status": "ok"}:
                return True
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(0.4)
    return False


def main() -> int:
    env = dict(os.environ)
    env["LEASE_DATABASE_URL"] = DEFAULT_URL
    env["PYTHONIOENCODING"] = "utf-8"
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "space_lease.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    failures: list[str] = []
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            if not wait_ready(client):
                log(f"启动 uvicorn 失败（端口 {PORT}）")
                return 2
            log(f"# 会员空间平台 · 租约与工位占用 · HTTP 冒烟（真实 uvicorn + httpx）")
            log(f"# {BASE} / 数据库 {DEFAULT_URL}")

            resp = client.get(f"{BASE}/healthz")
            record("健康检查", resp)

            payload = {
                "company_id": COMPANY_A,
                "start_date": "2026-01-01",
                "end_date": "2026-03-31",
                "monthly_rent_cents": 1234500,
                "deposit_cents": 2469000,
                "rent_free_days": 7,
                "status": "active",
                "workstations": [
                    {"workstation_id": WS, "start_date": "2026-01-01", "end_date": "2026-03-31"}
                ],
            }
            first = client.post(f"{BASE}/api/v1/leases", headers=HEADERS, json=payload)
            record("建租约（工位 WS，2026-01-01 ~ 2026-03-31）", first)
            if first.status_code != 201:
                failures.append("建租约失败")

            overlap = client.post(
                f"{BASE}/api/v1/leases",
                headers=HEADERS,
                json={**payload, "company_id": COMPANY_B},
            )
            record("同工位同重叠时段再建一份（应 409）", overlap)
            if overlap.status_code != 409:
                failures.append("重叠未被拦下")

            adjacent = client.post(
                f"{BASE}/api/v1/leases",
                headers=HEADERS,
                json={**payload, "company_id": COMPANY_B,
                      "start_date": "2026-04-01", "end_date": "2026-06-30", "rent_free_days": 0,
                      "workstations": [{"workstation_id": WS,
                                        "start_date": "2026-04-01", "end_date": "2026-06-30"}]},
            )
            record("次日续租（2026-04-01 起租，应 201）", adjacent)
            if adjacent.status_code != 201:
                failures.append("首尾相接被误拒")

            occ = client.get(f"{BASE}/api/v1/workstations/{WS}/occupancy",
                             headers=HEADERS, params={"start": "2026-01-01", "end": "2026-12-31"})
            record("工位占用视图", occ)
            if occ.status_code != 200 or len(occ.json()) != 2:
                failures.append("占用视图条数不对")

            lease_id = first.json()["id"]
            terminated = client.patch(
                f"{BASE}/api/v1/leases/{lease_id}/status",
                headers=HEADERS,
                json={"status": "terminated", "terminated_on": date(2026, 3, 31).isoformat(),
                      "termination_reason_code": "early_exit"},
            )
            record("终止第一份租约（退租日 2026-03-31）", terminated)
            if terminated.json().get("workstations", [{}])[0].get("occupying") is not False:
                failures.append("终止后 occupying 未置 false")

            reuse = client.post(
                f"{BASE}/api/v1/leases",
                headers=HEADERS,
                json={**payload, "company_id": COMPANY_B, "rent_free_days": 0},
            )
            record("退租后原时段重新出租（应 201）", reuse)
            if reuse.status_code != 201:
                failures.append("退租后工位未释放")

            missing = client.post(f"{BASE}/api/v1/leases", json=payload)
            record("缺租户头（应 401）", missing)
            if missing.status_code != 401:
                failures.append("缺租户头未拒绝")
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        try:
            tail = (server.stdout.read() or "").strip() if server.stdout else ""
            if tail:
                log("\n### uvicorn 日志（尾部）")
                log(tail[-2000:])
        except Exception:
            pass

    log("")
    log("===== 结果 =====")
    log("全部通过" if not failures else "失败: " + "；".join(failures))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[smoke] {OUT} ({OUT.stat().st_size} bytes)")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
