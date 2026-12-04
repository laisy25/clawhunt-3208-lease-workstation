"""统一错误信封：{code, message, details}。"""

from __future__ import annotations

from typing import Any


class ProblemError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or []


def not_found(message: str = "租约不存在") -> ProblemError:
    return ProblemError(404, "LEASE_NOT_FOUND", message)


def workstation_conflict(details: list[dict]) -> ProblemError:
    return ProblemError(
        409,
        "WORKSTATION_CONFLICT",
        "该工位在所选时段已被其他有效租约占用",
        details,
    )


def invalid_transition(current: str, target: str) -> ProblemError:
    return ProblemError(
        422,
        "INVALID_STATUS_TRANSITION",
        f"租约状态不允许从 {current} 变为 {target}",
        [{"from": current, "to": target}],
    )
