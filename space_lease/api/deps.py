"""请求上下文：org/site/用户与权限码。上线后只换这里的实现（IAM token scope）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header

from space_lease import errors


@dataclass(frozen=True)
class Principal:
    org_id: uuid.UUID
    site_id: uuid.UUID
    user_id: uuid.UUID | None
    permissions: frozenset[str]


def _uuid_or_none(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def get_principal(
    x_org_id: str | None = Header(default=None),
    x_site_id: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
    x_permissions: str | None = Header(default=None),
) -> Principal:
    org_id = _uuid_or_none(x_org_id)
    site_id = _uuid_or_none(x_site_id)
    if org_id is None or site_id is None:
        raise errors.ProblemError(
            401,
            "TENANT_CONTEXT_MISSING",
            "缺少或非法的 X-Org-Id / X-Site-Id 请求头",
        )
    perms = frozenset(p.strip() for p in (x_permissions or "").split(",") if p.strip())
    return Principal(org_id=org_id, site_id=site_id, user_id=_uuid_or_none(x_user_id), permissions=perms)


def require(principal: Principal, code: str) -> None:
    if code not in principal.permissions:
        raise errors.ProblemError(403, "PERMISSION_DENIED", f"缺少权限码 {code}", [{"required": code}])
