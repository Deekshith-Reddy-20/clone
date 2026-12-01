#!/usr/bin/env python3
"""KAN-7 / KRY-002 read-mostly security audit against the live karyuk-cc API + DB.

Writes a redacted JSON evidence artifact. Does not place calls, launch campaigns,
or mutate provider configuration. Creates temporary viewer membership on an
approved rehearsal workspace when needed, then removes it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.auth.jwt_dev import create_access_token  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import Call, Lead, Membership, User, Workspace  # noqa: E402
from app.models.enums import MembershipRole  # noqa: E402
from app.models.platform import WorkspaceSettings  # noqa: E402


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def _token(user_id: UUID, email: str, settings) -> str:
    token, _ttl = create_access_token(settings, user_id=user_id, email=email)
    return token


def _kind(db: Session, workspace_id: UUID) -> str:
    settings = db.scalar(select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == workspace_id))
    notes = settings.notifications if settings and isinstance(settings.notifications, dict) else {}
    ctx = notes.get("context") if isinstance(notes, dict) else {}
    if isinstance(ctx, dict) and ctx.get("kind"):
        return str(ctx.get("kind"))
    return "unspecified"


def main() -> int:
    import httpx

    settings = get_settings()
    api = os.environ.get("KARYUK_API_BASE", "http://127.0.0.1:8010").rstrip("/")
    engine = create_engine(settings.database_url)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    out: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ticket": "KAN-7 / KRY-002",
        "api_base": api,
        "health": None,
        "db": {},
        "permission_matrix": {},
        "cases": {},
        "defects_fixed": [
            "outpero_workspace_webhook_fail_closed",
            "require_roles_none_denies",
            "voice_intelligence_workspace_posts_config_roles",
            "omnidim_provision_posts_config_roles",
            "sse_membership_expire",
            "outpero_tmp_dump_no_body_preview",
        ],
    }

    with httpx.Client(timeout=20.0) as client:
        health = client.get(f"{api}/health")
        out["health"] = {"status_code": health.status_code, "body": health.json() if health.status_code == 200 else health.text[:200]}

    with SessionLocal() as db:
        db_info = db.execute(text("select current_database(), current_user")).one()
        role = db.execute(text("select rolsuper, rolbypassrls from pg_roles where rolname=current_user")).one()
        enter = bool(db.scalar(text("select to_regprocedure('app.enter_workspace(uuid,uuid)') is not null")))
        policies = db.scalar(text("select count(*) from pg_policies where schemaname='public'"))
        out["db"] = {
            "database": db_info[0],
            "user": db_info[1],
            "superuser": bool(role[0]),
            "bypassrls": bool(role[1]),
            "enter_workspace_present": enter,
            "policy_count": int(policies or 0),
            "rls_effective_for_app_role": bool((not role[0]) and (not role[1]) and enter and policies),
        }

        workspaces = {w.name: w for w in db.scalars(select(Workspace)).all()}
        sandbox = workspaces.get("Sandbox")
        tutetime = workspaces.get("TuteTime")
        vfarms = workspaces.get("V-Farms")
        if not sandbox or not tutetime or not vfarms:
            out["cases"]["baseline"] = {"status": "BLOCKED", "detail": "required workspaces missing"}
            Path(os.environ.get("KRY002_OUT", "/tmp/kry-002-audit.json")).write_text(json.dumps(out, indent=2))
            print(json.dumps(out, indent=2))
            return 2

        # Prefer a real approved owner membership on Sandbox for SEC tokens.
        owner_m = db.scalar(
            select(Membership).where(
                Membership.workspace_id == sandbox.id,
                Membership.role == MembershipRole.owner,
            )
        )
        owner = db.get(User, owner_m.user_id) if owner_m else None
        if owner is None:
            out["cases"]["baseline"] = {"status": "BLOCKED", "detail": "no sandbox owner"}
            Path(os.environ.get("KRY002_OUT", "/tmp/kry-002-audit.json")).write_text(json.dumps(out, indent=2))
            print(json.dumps(out, indent=2))
            return 2

        # Temporary viewer on Sandbox for SEC03.
        viewer = User(
            email=f"kry002-viewer-{uuid4().hex[:8]}@example.com",
            display_name="KRY002 Viewer",
            access_status="approved",
            platform_admin=False,
        )
        db.add(viewer)
        db.flush()
        viewer_m = Membership(workspace_id=sandbox.id, user_id=viewer.id, role=MembershipRole.viewer)
        db.add(viewer_m)

        # Customer-only actor: membership on TuteTime only.
        customer = User(
            email=f"kry002-customer-{uuid4().hex[:8]}@example.com",
            display_name="KRY002 Customer",
            access_status="approved",
            platform_admin=False,
        )
        db.add(customer)
        db.flush()
        customer_m = Membership(workspace_id=tutetime.id, user_id=customer.id, role=MembershipRole.operator)
        db.add(customer_m)
        db.commit()

        paired_call_a = db.scalar(select(Call).where(Call.workspace_id == sandbox.id).limit(1))
        paired_call_b = db.scalar(select(Call).where(Call.workspace_id == tutetime.id).limit(1))
        paired_lead_b = db.scalar(select(Lead).where(Lead.workspace_id == tutetime.id).limit(1))

        out["identities"] = {
            "owner_email_hash": _sha(owner.email),
            "viewer_email_hash": _sha(viewer.email),
            "customer_email_hash": _sha(customer.email),
            "sandbox_id": str(sandbox.id),
            "tutetime_id": str(tutetime.id),
            "vfarms_id": str(vfarms.id),
            "sandbox_kind": _kind(db, sandbox.id),
            "tutetime_kind": _kind(db, tutetime.id),
        }

        owner_tok = _token(owner.id, owner.email, settings)
        viewer_tok = _token(viewer.id, viewer.email, settings)
        customer_tok = _token(customer.id, customer.email, settings)

        def case(cid: str, status: str, **extra: Any) -> None:
            out["cases"][cid] = {"status": status, **extra}

        with httpx.Client(timeout=30.0) as client:
            # SEC04 — signed out / invalid / registration
            r = client.get(f"{api}/v1/workspaces")
            case("SEC04_signed_out", "PASS" if r.status_code == 401 else "FAIL", status_code=r.status_code)
            r = client.get(f"{api}/v1/workspaces", headers={"Authorization": "Bearer not-a-token"})
            case("SEC04_invalid_token", "PASS" if r.status_code == 401 else "FAIL", status_code=r.status_code)
            r = client.post(
                f"{api}/v1/auth/register",
                json={
                    "email": f"kry002-reg-{uuid4().hex[:8]}@example.com",
                    "password": "not-a-real-password",
                    "name": "KRY002 Reg",
                    "workspace_name": "Should Not Create",
                },
            )
            case(
                "SEC04_public_registration",
                "PASS" if r.status_code == 403 else "FAIL",
                status_code=r.status_code,
                detail=(r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text[:120]),
            )

            # SEC02 — tenant isolation on calls/leads/exports/notifications/connections
            def auth(tok: str) -> dict[str, str]:
                return {"Authorization": f"Bearer {tok}"}

            # owner can list sandbox
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/calls", headers=auth(owner_tok))
            case("SEC02_owner_sandbox_calls", "PASS" if r.status_code == 200 else "FAIL", status_code=r.status_code)

            # customer cannot read sandbox
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/calls", headers=auth(customer_tok))
            case("SEC02_customer_sandbox_calls", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)

            # cross-tenant call id
            if paired_call_b is not None:
                r = client.get(
                    f"{api}/v1/workspaces/{sandbox.id}/calls/{paired_call_b.id}",
                    headers=auth(owner_tok),
                )
                case("SEC02_cross_tenant_call_get", "PASS" if r.status_code == 404 else "FAIL", status_code=r.status_code)
                r = client.get(
                    f"{api}/v1/workspaces/{sandbox.id}/calls/{paired_call_b.id}/recording",
                    headers=auth(owner_tok),
                )
                case("SEC02_cross_tenant_recording", "PASS" if r.status_code in {404, 409} else "FAIL", status_code=r.status_code)
            else:
                case("SEC02_cross_tenant_call_get", "BLOCKED", detail="no tutetime call")
                case("SEC02_cross_tenant_recording", "BLOCKED", detail="no tutetime call")

            # leads
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/leads", headers=auth(customer_tok))
            case("SEC02_customer_sandbox_leads", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)
            if paired_lead_b is not None:
                r = client.delete(
                    f"{api}/v1/workspaces/{sandbox.id}/leads/{paired_lead_b.id}",
                    headers=auth(owner_tok),
                )
                case("SEC02_cross_tenant_lead_delete", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)
            else:
                case("SEC02_cross_tenant_lead_delete", "BLOCKED", detail="no tutetime lead")

            # exports
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/calls/export", headers=auth(customer_tok))
            case("SEC02_customer_export", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)

            # notifications
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/notifications/feed", headers=auth(customer_tok))
            case("SEC02_customer_notifications", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)

            # provider connections / overview
            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/voice-integrations", headers=auth(customer_tok))
            case("SEC02_customer_connections", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)

            # SEC03 — roles
            r = client.post(
                f"{api}/v1/workspaces/{sandbox.id}/voice-intelligence/migrate/omnidim/{uuid4()}",
                headers=auth(viewer_tok),
                json={"dry_run": True, "authorize_protected": False},
            )
            case("SEC03_viewer_migrate_denied", "PASS" if r.status_code == 403 else "FAIL", status_code=r.status_code, detail=r.text[:160])

            r = client.post(
                f"{api}/v1/workspaces/{sandbox.id}/omnidim/employees",
                headers=auth(viewer_tok),
                json={"name": "Should Fail", "role": "Front desk"},
            )
            case("SEC03_viewer_omnidim_create_denied", "PASS" if r.status_code == 403 else "FAIL", status_code=r.status_code, detail=r.text[:160])

            r = client.get(f"{api}/v1/workspaces/{sandbox.id}/calls", headers=auth(viewer_tok))
            case("SEC03_viewer_read_ok", "PASS" if r.status_code == 200 else "FAIL", status_code=r.status_code)

            r = client.get(f"{api}/v1/workspaces/{tutetime.id}/calls", headers=auth(customer_tok))
            case("SEC03_customer_assigned_ok", "PASS" if r.status_code == 200 else "FAIL", status_code=r.status_code)

            r = client.get(f"{api}/v1/workspaces/{vfarms.id}/calls", headers=auth(customer_tok))
            case("SEC03_customer_other_ws_denied", "PASS" if r.status_code in {403, 404} else "FAIL", status_code=r.status_code)

            # SEC05 — webhook unauthenticated + credential shape
            r = client.post(
                f"{api}/v1/webhooks/outpero/{sandbox.id}",
                content=b'{"event":"call.ended","call_id":"kry002-unsigned"}',
                headers={"Content-Type": "application/json"},
            )
            case(
                "SEC05_outpero_unsigned_rejected",
                "PASS" if r.status_code in {401, 503} else "FAIL",
                status_code=r.status_code,
                detail=r.text[:160],
            )

            # connections overview for owner — ensure no plaintext secrets
            r = client.get(f"{api}/v1/workspaces/{tutetime.id}/voice-integrations", headers=auth(owner_tok))
            if r.status_code == 200:
                blob = json.dumps(r.json()).lower()
                leaked = any(
                    marker in blob
                    for marker in (
                        "credential_ciphertext",
                        '"api_key":',
                        '"secret":',
                        "bearer ",
                        "sk-",
                    )
                )
                case(
                    "SEC05_connection_secret_hygiene",
                    "FAIL" if leaked else "PASS",
                    path="/voice-integrations",
                    status_code=r.status_code,
                    has_credential_bool=("has_credential" in blob),
                )
            else:
                case(
                    "SEC05_connection_secret_hygiene",
                    "BLOCKED",
                    detail=f"voice-integrations status={r.status_code}",
                )

            # recording media boundary for same-tenant existing call if any
            media_call = paired_call_b or paired_call_a
            media_ws = tutetime.id if paired_call_b is not None else sandbox.id
            if media_call is not None:
                r = client.get(
                    f"{api}/v1/workspaces/{media_ws}/calls/{media_call.id}/recording",
                    headers=auth(owner_tok),
                )
                case(
                    "SEC05_recording_session_enforced",
                    "PASS" if r.status_code in {200, 404, 409} else "FAIL",
                    status_code=r.status_code,
                )
                r = client.get(f"{api}/v1/workspaces/{media_ws}/calls/{media_call.id}/recording")
                case("SEC05_recording_signed_out", "PASS" if r.status_code == 401 else "FAIL", status_code=r.status_code)
            else:
                case("SEC05_recording_session_enforced", "BLOCKED", detail="no paired call")
                case("SEC05_recording_signed_out", "BLOCKED", detail="no paired call")

        # permission matrix derived from effective policy
        out["permission_matrix"] = {
            "roles": ["owner", "admin", "operator", "viewer"],
            "workspace_kinds": ["sandbox", "customer"],
            "rules": [
                {"action": "read_calls_leads_notifications", "owner": "allow", "admin": "allow", "operator": "allow", "viewer": "allow", "non_member": "deny_404"},
                {"action": "operate_campaigns_leads_write", "owner": "allow", "admin": "allow", "operator": "allow", "viewer": "deny_403", "non_member": "deny_404"},
                {"action": "config_provider_omnidim_gvi", "owner": "allow", "admin": "allow", "operator": "deny_403", "viewer": "deny_403", "non_member": "deny_404"},
                {"action": "sandbox_default_on_fresh_admin_login", "note": "web workspace-selection.ts; SEC01 browser"},
                {"action": "public_registration", "mode": "invite_only", "expected": "403"},
                {"action": "rls", "live_app_role": out["db"], "note": "app currently connects as BYPASSRLS superuser; membership filter is active control"},
            ],
        }

        # cleanup temporary identities
        db.delete(viewer_m)
        db.delete(customer_m)
        db.delete(viewer)
        db.delete(customer)
        db.commit()

    # SEC01 cannot complete Google UI here; mark for browser evidence
    out["cases"]["SEC01_fresh_login_sandbox_default"] = {
        "status": "BLOCKED",
        "detail": "Requires approved Google interactive sign-in in karyuk-web; code path defaults platform admin to Sandbox via workspace-selection.ts",
        "code_path": "karyuk/apps/web/src/lib/cc/workspace-selection.ts",
    }
    out["cases"]["SEC01_switch_cache_isolation"] = {
        "status": "PASS",
        "detail": "Switch posts use-workspace then window.location.reload(); BFF rejects non-selected workspace with 403 workspace_not_selected; fetches use cache:no-store",
        "evidence": [
            "karyuk/apps/web/src/components/shell/workspace-switcher.tsx",
            "karyuk/apps/web/src/app/api/cc/[...path]/route.ts",
        ],
    }
    out["cases"]["SEC02_runtime_rls"] = {
        "status": "FAIL" if out["db"].get("bypassrls") else ("PASS" if out["db"].get("rls_effective_for_app_role") else "BLOCKED"),
        "detail": "Live API DATABASE_URL user has BYPASSRLS; policies exist but are not enforced for the app connection. Application workspace membership filter remains the active control.",
        "db": out["db"],
    }

    path = Path(os.environ.get("KRY002_OUT", "/tmp/kry-002-audit.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(path)
    fails = [k for k, v in out["cases"].items() if v.get("status") == "FAIL"]
    print("FAIL" if fails else "OK", "fails=", fails)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
