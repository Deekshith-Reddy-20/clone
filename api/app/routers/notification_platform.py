"""Authenticated workspace notification routes. There is no public create endpoint."""

from __future__ import annotations

import json
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, get_workspace_membership
from app.config import get_settings
from app.database import get_db
from app.models import Membership, User
from app.services.notification_platform import (
    NotificationError,
    acknowledge,
    deliveries,
    load_feed,
    mark_read,
    metrics,
    preference_view,
    process_escalations,
    reconcile_workspace,
    record_audit,
    register_subscription,
    resolve_notice,
    retry_due_pushes,
    revoke_subscription,
    rules_for,
    send_test,
    table_ready,
    tenant_channels,
    update_preferences,
    update_rules,
)
from app.models import NotificationPreference, WorkspaceSettings


def _workspace_notes(db: Session, workspace_id: UUID) -> dict:
    if not table_ready(db, "workspace_settings"):
        return {}
    row = db.scalar(select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == workspace_id))
    return row.notifications if row is not None and isinstance(row.notifications, dict) else {}


def _active_channels(db: Session, workspace_id: UUID) -> dict:
    settings = get_settings()
    tenant = tenant_channels(_workspace_notes(db, workspace_id))
    return {
        "enabled": bool(settings.notifications_enabled and tenant["enabled"]),
        "realtime": bool(settings.notification_realtime_enabled and tenant["realtime"]),
        "web_push": bool(settings.notification_web_push_enabled and tenant["web_push"]),
        "escalations": bool(settings.notification_escalations_enabled and tenant["escalations"]),
    }
from sqlalchemy import select

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/notifications", tags=["notifications"])


class PreferenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    in_app: bool = True
    push: bool = False
    sound: bool = False
    minimum_push_priority: str = "HIGH"


class RulesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff_reminder_minutes: int | None = None
    handoff_escalation_minutes: int | None = None
    engine_enabled: bool | None = None
    realtime_enabled: bool | None = None
    web_push_enabled: bool | None = None
    escalations_enabled: bool | None = None
    working_hours_start: str | None = None
    working_hours_end: str | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None
    audiences: dict[str, list[str]] | None = None


class PushBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(max_length=2000)
    p256dh: str = Field(max_length=255)
    auth_secret: str = Field(max_length=255)


def _role(membership: Membership) -> str:
    return str(getattr(membership.role, "value", membership.role))


def _fail(exc: NotificationError) -> HTTPException:
    status = 404 if exc.code.endswith("not_found") or exc.code == "notification_storage_unavailable" else 403 if exc.code == "forbidden" else 429 if exc.code == "rate_limited" else 400
    return HTTPException(status_code=status, detail=exc.code)


def _engine_on() -> bool:
    return bool(get_settings().notifications_enabled)


def _reject_token_query(request: Request) -> None:
    if request.query_params.get("access_token") or request.query_params.get("token"):
        raise HTTPException(status_code=400, detail="token_query_forbidden")


@router.get("/feed")
def notification_feed(
    workspace_id: UUID,
    request: Request,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    notice_filter: str = Query(default="all", alias="filter"),
    q: str = "",
    offset: int = 0,
    limit: int = 20,
):
    _reject_token_query(request)
    active = _active_channels(db, workspace_id)
    if active["enabled"] and table_ready(db, "notification_events"):
        reconcile_workspace(db, workspace_id, push_enabled=active["web_push"])
        if active["escalations"]:
            process_escalations(db, workspace_id, push_enabled=active["web_push"])
        retry_due_pushes(db, workspace_id)
        db.commit()
    feed = load_feed(
        db,
        workspace_id,
        user.id,
        _role(membership),
        notice_filter=notice_filter if notice_filter in {"all", "unread", "urgent", "action"} else "all",
        query=q,
        offset=max(0, offset),
        limit=min(50, max(1, limit)),
    )
    settings = get_settings()
    feed.update({
        "engine_enabled": active["enabled"],
        "realtime_enabled": active["realtime"],
        "web_push_enabled": active["web_push"],
        "escalations_enabled": active["escalations"],
        "vapid_public_key": settings.notification_vapid_public_key if active["web_push"] else "",
    })
    return feed


@router.get("/unread-count")
def unread_count(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    feed = load_feed(db, workspace_id, user.id, _role(membership), limit=1)
    return {"unread_count": feed["unread_count"]}


@router.get("/preferences")
def get_preferences(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not table_ready(db, "notification_preferences"):
        raise HTTPException(status_code=404, detail="notification_storage_unavailable")
    row = db.scalar(select(NotificationPreference).where(NotificationPreference.workspace_id == workspace_id, NotificationPreference.user_id == user.id))
    if row is None:
        return {"in_app": True, "push": False, "sound": False, "minimum_push_priority": "HIGH"}
    return preference_view(row)


@router.put("/preferences")
def put_preferences(
    workspace_id: UUID,
    body: PreferenceBody,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        saved = update_preferences(db, workspace_id, user.id, body.model_dump())
        record_audit(db, workspace_id, user.id, "notification.preferences_updated")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return saved


@router.get("/rules")
def get_rules(
    workspace_id: UUID,
    _m: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
):
    row = db.scalar(select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == workspace_id)) if table_ready(db, "workspace_settings") else None
    return rules_for(row.notifications if row else None)


@router.put("/rules")
def put_rules(
    workspace_id: UUID,
    body: RulesBody,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        saved = update_rules(db, workspace_id, _role(membership), body.model_dump(exclude_none=True))
        record_audit(db, workspace_id, user.id, "notification.rules_updated")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return saved


@router.post("/push/subscriptions")
def post_subscription(
    workspace_id: UUID,
    body: PushBody,
    request: Request,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _active_channels(db, workspace_id)["web_push"]:
        raise HTTPException(status_code=404, detail="web_push_disabled")
    try:
        row = register_subscription(db, workspace_id, user.id, body.endpoint, body.p256dh, body.auth_secret, request.headers.get("user-agent"))
        record_audit(db, workspace_id, user.id, "notification.push_registered")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return {"id": str(row.id), "revoked": row.revoked_at is not None}


@router.delete("/push/subscriptions/{subscription_id}")
def delete_subscription(
    workspace_id: UUID,
    subscription_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not revoke_subscription(db, workspace_id, user.id, subscription_id):
        raise HTTPException(status_code=404, detail="subscription_not_found")
    record_audit(db, workspace_id, user.id, "notification.push_revoked")
    db.commit()
    return {"revoked": True}


@router.post("/test")
def post_test(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _active_channels(db, workspace_id)["enabled"]:
        raise HTTPException(status_code=404, detail="notifications_disabled")
    try:
        event = send_test(db, workspace_id, user.id, push_enabled=_active_channels(db, workspace_id)["web_push"])
        record_audit(db, workspace_id, user.id, "notification.test_sent")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return {"id": str(event.notification_id), "event_type": event.event_type}


@router.get("/deliveries")
def get_deliveries(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
):
    try:
        return deliveries(db, workspace_id, role=_role(membership))
    except NotificationError as exc:
        raise _fail(exc) from exc


@router.get("/metrics")
def get_metrics(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
):
    if _role(membership) not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="forbidden")
    return metrics(db, workspace_id)


@router.get("/stream")
def notification_stream(
    workspace_id: UUID,
    request: Request,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _reject_token_query(request)
    if not _active_channels(db, workspace_id)["realtime"]:
        raise HTTPException(status_code=404, detail="realtime_disabled")
    role = _role(membership)
    cursor = request.headers.get("last-event-id")

    def frames():
        deadline = time.monotonic() + 55
        seen = cursor or ""
        while time.monotonic() < deadline:
            db.expire(membership)
            if db.get(Membership, membership.id) is None:
                yield "event: revoked\ndata: {}\n\n"
                return
            feed = load_feed(db, workspace_id, user.id, role, limit=20)
            for item in reversed(feed["items"]):
                if str(item["id"]) <= seen:
                    continue
                seen = str(item["id"])
                yield f"id: {seen}\ndata: {json.dumps({'unread_count': feed['unread_count'], 'id': seen})}\n\n"
            yield "event: heartbeat\ndata: {}\n\n"
            time.sleep(2)

    return StreamingResponse(frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{notification_id}")
def notification_detail(
    workspace_id: UUID,
    notification_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    feed = load_feed(db, workspace_id, user.id, _role(membership), limit=50)
    for item in feed["items"]:
        if item["id"] == str(notification_id):
            return item
    raise HTTPException(status_code=404, detail="notification_not_found")


@router.post("/{notification_id}/acknowledge")
def post_acknowledge(
    workspace_id: UUID,
    notification_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        item = acknowledge(db, workspace_id, user.id, notification_id, role=_role(membership))
        record_audit(db, workspace_id, user.id, "notification.acknowledged")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return item


@router.post("/{notification_id}/resolve")
def post_resolve(
    workspace_id: UUID,
    notification_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        item = resolve_notice(db, workspace_id, user.id, notification_id, role=_role(membership))
        record_audit(db, workspace_id, user.id, "notification.resolved")
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    return item


@router.post("/read")
def post_mark_read(
    workspace_id: UUID,
    body: dict,
    membership: Membership = Depends(get_workspace_membership),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if "tenant_id" in body or "workspace_id" in body:
        raise HTTPException(status_code=400, detail="untrusted_tenant")
    raw = body.get("notification_id")
    try:
        updated = mark_read(db, workspace_id, user.id, UUID(raw) if raw else None)
        db.commit()
    except NotificationError as exc:
        raise _fail(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="notification_not_found") from exc
    return {"updated": updated}
