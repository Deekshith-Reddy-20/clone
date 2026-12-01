"""Employee-scoped OmniDimension provisioning API. Feature-gated; unused by Outpero."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import get_workspace_membership
from app.config import get_settings
from app.database import get_db
from app.models import Membership
from app.services.role_gates import CONFIG_ROLES, require_roles
from app.services.vfarms.actions import check_stay_availability
from app.services.voice_integrations.omnidim_client import OmnidimApiError
from app.services.voice_integrations.service import (
    VoiceIntegrationsDisabled,
    VoiceIntegrationsForbidden,
    omnidim_workspace_allowed,
    omnidim_workspace_allowed_for_db,
)
from app.services.voice_integrations import provisioning as prov

router = APIRouter(tags=["omnidim-provision"])


def _require_config(membership: Membership) -> None:
    require_roles(membership, CONFIG_ROLES)


def _sandbox_blocks_omnidim_phone(db: Session, workspace_id: UUID) -> bool:
    """Sandbox may use fixture DIDs for wizard E2E; live number spend stays off."""
    from app.services.pilot_controls import workspace_record_kind

    if workspace_record_kind(db, workspace_id) != "sandbox":
        return False
    return get_settings().omnidim_number_purchase_mode != "fixture"


def _enabled(workspace_id: UUID | None = None, db: Session | None = None) -> None:
    if not get_settings().voice_integrations_enabled or not get_settings().omnidim_enabled:
        raise HTTPException(status_code=404, detail="OmniDimension provisioning is not enabled")
    if workspace_id is None:
        return
    allowed = (
        omnidim_workspace_allowed_for_db(db, workspace_id)
        if db is not None
        else omnidim_workspace_allowed(workspace_id)
    )
    if not allowed:
        raise HTTPException(status_code=403, detail="omnidim_workspace_not_authorized")


def _map(exc: Exception) -> None:
    if isinstance(exc, VoiceIntegrationsDisabled):
        raise HTTPException(status_code=404, detail="Voice integrations are not enabled") from exc
    if isinstance(exc, VoiceIntegrationsForbidden):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, OmnidimApiError):
        raise HTTPException(status_code=502, detail="OmniDimension request failed") from exc
    raise exc


class IdentityBody(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    role: str = "Front desk"
    department: str = ""
    scope: str = ""
    employee_id: UUID | None = None
    greeting: str | None = None
    wizard_step: int = 1


class VoiceBody(BaseModel):
    greeting: str | None = None
    languages: list[str] | None = None
    voice_id: str | None = None
    voice_provider: str | None = None


class AssociateBody(BaseModel):
    external_assistant_id: str
    authorize_protected: bool = False


class KnowledgeBody(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(default="", max_length=24_000)
    remove: bool = False


class PurchasePrepareBody(BaseModel):
    mode: str = "automatic"
    phone_number: str | None = None


class PurchaseExecuteBody(BaseModel):
    approve: bool
    approval_id: UUID | None = None


class BookingModeBody(BaseModel):
    mode: str


class QuoteBody(BaseModel):
    check_in: str
    check_out: str
    guest_count: int = 10


class ReservationBody(BaseModel):
    quote_id: str
    confirm: bool = True


class HandoffBody(BaseModel):
    reason: str
    priority: str = "Normal"


class CallIngestBody(BaseModel):
    provider_call_sid: str
    transcript: str | None = None
    duration_seconds: int = 0
    is_test: bool = True


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees")
def save_identity(
    workspace_id: UUID,
    body: IdentityBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    extra = {"greeting": body.greeting} if body.greeting else {}
    try:
        return prov.save_identity(
            db,
            workspace_id=workspace_id,
            actor_user_id=membership.user_id,
            name=body.name,
            role=body.role,
            department=body.department,
            scope=body.scope,
            employee_id=body.employee_id,
            wizard_step=body.wizard_step,
            extra=extra,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.get("/v1/workspaces/{workspace_id}/omnidim/employees")
def list_employees(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    try:
        return prov.list_voice_employees(db, workspace_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.get("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}")
def get_employee(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    row = prov.get_record(db, workspace_id, employee_id)
    if not row:
        raise HTTPException(status_code=404, detail="Employee draft not found")
    return prov.serialize_record(row)


@router.get("/v1/workspaces/{workspace_id}/omnidim/voices")
def voices(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    try:
        return prov.list_voice_catalogue(db, workspace_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/voice")
def provision_voice(
    workspace_id: UUID,
    employee_id: UUID,
    body: VoiceBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    voice = None
    if body.voice_id:
        voice = {"voice_id": body.voice_id, "provider": body.voice_provider}
    try:
        return prov.provision_voice(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            actor_user_id=membership.user_id,
            greeting=body.greeting,
            languages=body.languages,
            voice=voice,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/associate")
def associate(
    workspace_id: UUID,
    employee_id: UUID,
    body: AssociateBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.associate_assistant(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            external_assistant_id=body.external_assistant_id,
            actor_user_id=membership.user_id,
            authorize_protected=body.authorize_protected,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/session")
def web_session(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.create_web_session(db, workspace_id=workspace_id, employee_id=employee_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.get("/v1/workspaces/{workspace_id}/omnidim/account")
def account(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _ = membership
    try:
        return prov.account_snapshot(db, workspace_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/phone/prepare")
def phone_prepare(
    workspace_id: UUID,
    employee_id: UUID,
    body: PurchasePrepareBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    if _sandbox_blocks_omnidim_phone(db, workspace_id):
        raise HTTPException(status_code=403, detail="sandbox_isolated")
    try:
        return prov.prepare_number_purchase(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            mode=body.mode,
            phone_number=body.phone_number,
            actor_user_id=membership.user_id,
            actor_role=membership.role.value if hasattr(membership.role, "value") else str(membership.role),
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/phone/purchase")
def phone_purchase(
    workspace_id: UUID,
    employee_id: UUID,
    body: PurchaseExecuteBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    if _sandbox_blocks_omnidim_phone(db, workspace_id):
        raise HTTPException(status_code=403, detail="sandbox_isolated")
    try:
        return prov.execute_fixture_purchase(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            approve=body.approve,
            actor_user_id=membership.user_id,
            actor_role=membership.role.value if hasattr(membership.role, "value") else str(membership.role),
            approval_id=body.approval_id,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/phone/attach")
def phone_attach(
    workspace_id: UUID,
    employee_id: UUID,
    approve_activation: bool = False,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.attach_fixture_number(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            approve_activation=approve_activation,
            actor_user_id=membership.user_id,
            actor_role=membership.role.value if hasattr(membership.role, "value") else str(membership.role),
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/business-actions")
def business_actions(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.attach_business_actions(db, workspace_id=workspace_id, employee_id=employee_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/knowledge")
def knowledge(
    workspace_id: UUID,
    employee_id: UUID,
    body: KnowledgeBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.sync_knowledge(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            title=body.title,
            content=body.content,
            remove=body.remove,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/test-question")
def test_question(
    workspace_id: UUID,
    employee_id: UUID,
    body: QuoteBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    if not prov.get_record(db, workspace_id, employee_id):
        raise HTTPException(status_code=404, detail="Employee draft not found")
    availability = check_stay_availability(
        db,
        workspace_id=workspace_id,
        check_in=body.check_in,
        check_out=body.check_out,
        guest_count=body.guest_count,
    )
    quote = prov.record_fixture_quote(
        db,
        workspace_id=workspace_id,
        employee_id=employee_id,
        check_in=body.check_in,
        check_out=body.check_out,
        guest_count=body.guest_count,
        availability=availability,
    )
    return {"availability": availability, "quote": quote, "canned": False}


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/fixture-reservation")
def fixture_reservation(
    workspace_id: UUID,
    employee_id: UUID,
    body: ReservationBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.record_fixture_reservation(
            db, workspace_id=workspace_id, employee_id=employee_id, quote_id=body.quote_id, confirm=body.confirm
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/booking-mode")
def booking_mode(
    workspace_id: UUID,
    employee_id: UUID,
    body: BookingModeBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.set_booking_mode(db, workspace_id=workspace_id, employee_id=employee_id, mode=body.mode)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/handoff")
def handoff(
    workspace_id: UUID,
    employee_id: UUID,
    body: HandoffBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.record_fixture_handoff(
            db, workspace_id=workspace_id, employee_id=employee_id, reason=body.reason, priority=body.priority
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.get("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/readiness")
def readiness(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _ = membership
    try:
        return prov.activation_readiness(db, workspace_id, employee_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/activate")
def activate(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.refuse_public_activation(db, workspace_id, employee_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.post("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/calls/ingest")
def ingest_call(
    workspace_id: UUID,
    employee_id: UUID,
    body: CallIngestBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    _require_config(membership)
    try:
        return prov.ingest_completed_call(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            provider_call_sid=body.provider_call_sid,
            transcript=body.transcript,
            duration_seconds=body.duration_seconds,
            is_test=body.is_test,
        )
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise


@router.get("/v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/operations")
def operations(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _enabled(workspace_id, db)
    try:
        return prov.operations_snapshot(db, workspace_id, employee_id)
    except Exception as exc:  # noqa: BLE001
        _map(exc)
        raise
