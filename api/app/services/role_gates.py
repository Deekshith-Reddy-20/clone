"""Workspace role checks for the voice API membership enum.

The approved membership names are owner, admin, operator, and viewer.
There is no separate platform-administrator membership in this API.
"""

from __future__ import annotations

from fastapi import HTTPException

CONFIG_ROLES = {"owner", "admin"}
OPERATE_ROLES = {"owner", "admin", "operator"}


def role_name(membership: object | None) -> str:
    if membership is None:
        return ""
    role = getattr(membership, "role", "")
    return role.value if hasattr(role, "value") else str(role)


def require_roles(membership: object | None, allowed: set[str]) -> None:
    if membership is None or role_name(membership) not in allowed:
        raise HTTPException(status_code=403, detail="role_not_allowed")
