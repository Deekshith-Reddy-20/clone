from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services.role_gates import CONFIG_ROLES, OPERATE_ROLES, require_roles


def test_require_roles_denies_missing_membership() -> None:
    with pytest.raises(HTTPException) as exc:
        require_roles(None, CONFIG_ROLES)
    assert exc.value.status_code == 403
    assert exc.value.detail == "role_not_allowed"


def test_require_roles_denies_viewer_for_config() -> None:
    with pytest.raises(HTTPException) as exc:
        require_roles(SimpleNamespace(role="viewer"), CONFIG_ROLES)
    assert exc.value.status_code == 403


def test_require_roles_allows_operator_for_operate() -> None:
    require_roles(SimpleNamespace(role="operator"), OPERATE_ROLES)
