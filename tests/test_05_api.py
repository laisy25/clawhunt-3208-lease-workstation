"""接口层：租户上下文、权限、错误码、软删、占用视图。"""

from __future__ import annotations

import uuid
from datetime import date

from tests.conftest import COMPANY_A, COMPANY_B, WS_1, WS_2


def _payload(**overrides) -> dict:
    body = {
        "company_id": str(COMPANY_A),
        "start_date": "2026-01-01",
        "end_date": "2026-06-30",
        "monthly_rent_cents": 1_500_000,
        "deposit_cents": 3_000_000,
        "rent_free_days": 15,
        "status": "active",
        "workstations": [
            {"workstation_id": str(WS_1), "start_date": "2026-01-01", "end_date": "2026-06-30"}
        ],
    }
    body.update(overrides)
    return body


def test_create_and_fetch_lease(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload())
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["monthly_rent_cents"] == 1_500_000
    assert body["deposit_cents"] == 3_000_000
    assert body["rent_free_days"] == 15
    assert body["status"] == "active"
    assert body["workstations"][0]["workstation_id"] == str(WS_1)
    assert body["deleted_at"] is None

    fetched = client.get(f"/api/v1/leases/{body['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == body["id"]


def test_contract_id_is_optional_stub(client, headers):
    data = _payload(contract_id=None)
    data.pop("workstations")
    resp = client.post("/api/v1/leases", headers=headers, json=data)
    assert resp.status_code == 201
    assert resp.json()["contract_id"] is None


def test_missing_tenant_headers_returns_401(client):
    resp = client.post("/api/v1/leases", json=_payload())
    assert resp.status_code == 401
    assert resp.json()["code"] == "TENANT_CONTEXT_MISSING"


def test_missing_permission_returns_403(client, headers):
    read_only = dict(headers, **{"X-Permissions": "space.lease.read"})
    resp = client.post("/api/v1/leases", headers=read_only, json=_payload())
    assert resp.status_code == 403
    assert resp.json()["code"] == "PERMISSION_DENIED"


def test_conflict_returns_409_with_detail(client, headers):
    assert client.post("/api/v1/leases", headers=headers, json=_payload()).status_code == 201

    resp = client.post(
        "/api/v1/leases",
        headers=headers,
        json=_payload(company_id=str(COMPANY_B), start_date="2026-03-01", end_date="2026-12-31",
                      workstations=[{"workstation_id": str(WS_1),
                                     "start_date": "2026-03-01", "end_date": "2026-12-31"}]),
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "WORKSTATION_CONFLICT"
    assert body["details"][0]["workstation_id"] == str(WS_1)


def test_cross_org_lease_is_404(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    other = dict(headers, **{"X-Org-Id": str(uuid.uuid4())})
    assert client.get(f"/api/v1/leases/{created['id']}", headers=other).status_code == 404


def test_attach_workstations_endpoint(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    resp = client.post(
        f"/api/v1/leases/{created['id']}/workstations",
        headers=headers,
        json=[{"workstation_id": str(WS_2), "start_date": "2026-02-01", "end_date": "2026-05-31"}],
    )
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["workstations"]) == 2


def test_attach_outside_lease_period_is_422(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    resp = client.post(
        f"/api/v1/leases/{created['id']}/workstations",
        headers=headers,
        json=[{"workstation_id": str(WS_2), "start_date": "2026-02-01", "end_date": "2027-01-31"}],
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "SLOT_OUT_OF_LEASE_PERIOD"


def test_invalid_status_transition_is_422(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    # active 不能退回 pending（状态机单向：pending → active → expiring → renewed / terminated）
    resp = client.patch(f"/api/v1/leases/{created['id']}/status", headers=headers,
                        json={"status": "pending"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_STATUS_TRANSITION"


def test_terminate_requires_reason_code(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    resp = client.patch(f"/api/v1/leases/{created['id']}/status", headers=headers,
                        json={"status": "terminated", "terminated_on": "2026-03-31"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_terminate_then_release_then_get(client, headers):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    terminated = client.patch(
        f"/api/v1/leases/{created['id']}/status",
        headers=headers,
        json={"status": "terminated", "terminated_on": "2026-03-31",
              "termination_reason_code": "early_exit"},
    )
    assert terminated.status_code == 200
    assert terminated.json()["status"] == "terminated"
    assert terminated.json()["workstations"][0]["occupying"] is False

    # 工位释放后可以租给别人
    resp = client.post(
        "/api/v1/leases",
        headers=headers,
        json=_payload(company_id=str(COMPANY_B), start_date="2026-04-01",
                      end_date="2026-12-31", rent_free_days=0,
                      workstations=[{"workstation_id": str(WS_1),
                                     "start_date": "2026-04-01", "end_date": "2026-12-31"}]),
    )
    assert resp.status_code == 201, resp.text


def test_soft_delete_lease_returns_404_afterwards(client, headers, session):
    created = client.post("/api/v1/leases", headers=headers, json=_payload()).json()
    resp = client.delete(f"/api/v1/leases/{created['id']}", headers=headers)
    assert resp.status_code == 204
    assert client.get(f"/api/v1/leases/{created['id']}", headers=headers).status_code == 404

    # 软删后工位释放，同一时段可以再租
    again = client.post("/api/v1/leases", headers=headers,
                        json=_payload(company_id=str(COMPANY_B)))
    assert again.status_code == 201


def test_occupancy_endpoint_lists_only_active_ranges(client, headers, session):
    client.post("/api/v1/leases", headers=headers, json=_payload())
    resp = client.get(f"/api/v1/workstations/{WS_1}/occupancy", headers=headers,
                      params={"start": "2026-03-01", "end": "2026-03-31"})
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    assert rows[0]["start_date"] == "2026-01-01"
    assert rows[0]["end_date"] == "2026-06-30"

    outside = client.get(f"/api/v1/workstations/{WS_1}/occupancy", headers=headers,
                         params={"start": date(2027, 1, 1).isoformat(),
                                 "end": date(2027, 2, 1).isoformat()})
    assert outside.json() == []
