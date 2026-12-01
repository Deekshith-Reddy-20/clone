"""Global Multilingual Voice Intelligence — status, preview, migration (admin)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.auth.deps import get_workspace_membership
from app.models import Membership
from app.models import User
from app.services.role_gates import CONFIG_ROLES, require_roles
from app.services.voice_intelligence.admin_deps import require_platform_admin
from app.services.voice_intelligence.audio_evaluation import (
    load_job,
    prepare_omnidim_web_session_evaluation,
    run_sarvam_tts_probe,
    run_synthetic_audio_evaluation,
)
from app.services.voice_intelligence.capabilities import capabilities_report
from app.services.voice_intelligence.conflicts import analyze_instructions, analyze_vfarms_287873_snapshot
from app.services.voice_intelligence.config import GVI_VERSION, global_voice_intelligence_enabled
from app.services.voice_intelligence.datasets import dataset_stats, load_split
from app.services.voice_intelligence.evaluation import load_scenarios, run_text_batch
from app.services.voice_intelligence.improvement_pipeline import (
    advance_run,
    approve_candidate,
    create_run,
    load_run,
)
from app.services.voice_intelligence.migration import (
    apply_omnidim_employee,
    preview_external_agent_context,
    preview_omnidim_employee,
)
from app.services.voice_intelligence.pronunciation import load_global_rules, merge_pronunciation
from app.services.voice_intelligence.prompt import load_master_prompt, version_marker
from app.services.voice_intelligence.provider_registry import provider_capability_report
from app.services.voice_intelligence.provider_sync import (
    compare_omnidim_agent,
    preview_omnidim_sync,
    rollback_omnidim_agent,
    sync_all_omnidim_agents,
    sync_omnidim_agent,
    sync_sarvam_status,
)
from app.services.voice_intelligence.samvaad_sync import build_samvaad_export_bundle, verify_export_checksum
from app.config import get_settings
from app.services.voice_integrations.omnidim_client import OmnidimClient

router = APIRouter(tags=["voice-intelligence"])


class MigrateBody(BaseModel):
    dry_run: bool = True
    authorize_protected: bool = False


class ProviderSyncBody(BaseModel):
    dry_run: bool = True
    authorize_protected: bool = False
    agent_ids: list[int] = Field(default_factory=list)


class ExternalPreviewBody(BaseModel):
    context_breakdown: list[dict[str, Any]] = Field(default_factory=list)


class TextEvalBody(BaseModel):
    replies_by_id: dict[str, str] = Field(default_factory=dict)
    limit: int = 50


class ConflictAnalyzeBody(BaseModel):
    welcome_message: str = ""
    context_breakdown: list[dict[str, Any]] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    voice_name: str = ""
    asr_service: str = ""
    agent_id: str | int | None = None


class PronunciationBody(BaseModel):
    tenant_overrides: dict[str, Any] = Field(default_factory=dict)
    business_names: list[str] = Field(default_factory=list)


class SamvaadExportBody(BaseModel):
    agent_label: str
    business_sections: list[dict[str, str]] = Field(default_factory=list)
    tenant_pronunciation: dict[str, Any] = Field(default_factory=dict)


class AudioSyntheticBody(BaseModel):
    scenario_ids: list[str] = Field(default_factory=list)
    transcript_by_id: dict[str, str] = Field(default_factory=dict)


class TrainingRunBody(BaseModel):
    duration_hours: int = Field(default=1, ge=1, le=24)
    max_spend_paise: int = 0
    max_api_calls: int = 500


class ApproveTrainingBody(BaseModel):
    approve: bool = False


@router.get("/v1/workspaces/{workspace_id}/voice-intelligence/status")
def gvi_status(
    workspace_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
) -> dict[str, Any]:
    _ = membership
    s = get_settings()
    return {
        "gvi_version": GVI_VERSION,
        "enabled": global_voice_intelligence_enabled(),
        "auto_apply_new_agents": s.global_voice_intelligence_auto_apply_new_agents,
        "migration_writes_enabled": s.global_voice_intelligence_migration_writes_enabled,
        "default_greeting_inbound_template": s.global_voice_intelligence_greeting_inbound,
        "default_greeting_outbound_template": s.global_voice_intelligence_greeting_outbound,
        "default_tts_pace": s.global_voice_intelligence_tts_pace,
        "primary_languages_omnidim": s.global_voice_intelligence_omnidim_languages,
        "capabilities": capabilities_report(),
        "provider_surfaces": provider_capability_report(),
        "prompt_version_marker": version_marker(),
        "dataset": dataset_stats(),
        "legacy_seed_scenarios": len(load_scenarios()),
        "master_prompt_chars": len(load_master_prompt()),
        "production_safety": {
            "global_enabled": global_voice_intelligence_enabled(),
            "migration_writes": s.global_voice_intelligence_migration_writes_enabled,
        },
    }


@router.post("/v1/workspaces/{workspace_id}/voice-intelligence/preview/omnidim/{employee_id}")
def preview_omnidim(
    workspace_id: UUID,
    employee_id: UUID,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_roles(membership, CONFIG_ROLES)
    return preview_omnidim_employee(db, workspace_id=workspace_id, employee_id=employee_id)


@router.post("/v1/workspaces/{workspace_id}/voice-intelligence/migrate/omnidim/{employee_id}")
def migrate_omnidim(
    workspace_id: UUID,
    employee_id: UUID,
    body: MigrateBody,
    membership: Membership = Depends(get_workspace_membership),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_roles(membership, CONFIG_ROLES)
    try:
        return apply_omnidim_employee(
            db,
            workspace_id=workspace_id,
            employee_id=employee_id,
            dry_run=body.dry_run,
            authorize_protected=body.authorize_protected,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/v1/workspaces/{workspace_id}/voice-intelligence/preview/context-breakdown")
def preview_context_breakdown(
    workspace_id: UUID,
    body: ExternalPreviewBody,
    membership: Membership = Depends(get_workspace_membership),
) -> dict[str, Any]:
    require_roles(membership, CONFIG_ROLES)
    _ = workspace_id
    return preview_external_agent_context(body.context_breakdown)


@router.post("/v1/workspaces/{workspace_id}/voice-intelligence/evaluation/text-batch")
def evaluation_text_batch(
    workspace_id: UUID,
    body: TextEvalBody,
    membership: Membership = Depends(get_workspace_membership),
) -> dict[str, Any]:
    require_roles(membership, CONFIG_ROLES)
    _ = workspace_id
    results = run_text_batch(body.replies_by_id, prompt_version=GVI_VERSION, limit=body.limit)
    passed = sum(1 for r in results if r.get("passed"))
    return {
        "gvi_version": GVI_VERSION,
        "total": len(results),
        "passed": passed,
        "results": results,
        "audio_pronunciation_validated": False,
    }


@router.post("/v1/admin/voice-intelligence/conflicts/analyze")
def admin_conflict_analyze(
    body: ConflictAnalyzeBody,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    return analyze_instructions(
        welcome_message=body.welcome_message,
        context_breakdown=body.context_breakdown,
        languages=body.languages,
        voice_name=body.voice_name,
        asr_service=body.asr_service,
        agent_id=body.agent_id,
    )


@router.get("/v1/admin/voice-intelligence/conflicts/agent-287873-dry-run")
def admin_conflict_287873_dry_run(_admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    """Static dry-run from training backup — does not mutate live agent 287873."""
    import json
    from pathlib import Path

    backup = Path("/root/Karyuk-Omnidimension-agent-training/backups/287873-agent-2026-11-27-post-availability.json")
    if not backup.is_file():
        return {"error": "backup_not_found", "path": str(backup)}
    agent = json.loads(backup.read_text(encoding="utf-8"))
    report = analyze_vfarms_287873_snapshot(agent)
    report["source"] = "backup_file_dry_run"
    report["live_agent_modified"] = False
    return report


@router.get("/v1/admin/voice-intelligence/pronunciation")
def admin_pronunciation_global(_admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    return load_global_rules()


@router.post("/v1/workspaces/{workspace_id}/voice-intelligence/pronunciation/preview")
def pronunciation_preview(
    workspace_id: UUID,
    body: PronunciationBody,
    membership: Membership = Depends(get_workspace_membership),
) -> dict[str, Any]:
    require_roles(membership, CONFIG_ROLES)
    _ = workspace_id
    merged = merge_pronunciation(tenant_overrides=body.tenant_overrides, business_names=body.business_names)
    from app.services.voice_intelligence.pronunciation import pronunciation_prompt_block

    return {
        "merged": merged,
        "prompt_block_en": pronunciation_prompt_block(bcp47="en-IN", tenant_overrides=body.tenant_overrides),
    }


@router.post("/v1/admin/voice-intelligence/samvaad/export")
def admin_samvaad_export(body: SamvaadExportBody, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    bundle = build_samvaad_export_bundle(
        agent_label=body.agent_label,
        business_sections=body.business_sections,
        tenant_pronunciation=body.tenant_pronunciation,
    )
    bundle["checksum_valid"] = verify_export_checksum(bundle)
    return bundle


@router.get("/v1/workspaces/{workspace_id}/voice-intelligence/datasets/{split}")
def dataset_list(
    workspace_id: UUID,
    split: str,
    membership: Membership = Depends(get_workspace_membership),
) -> dict[str, Any]:
    _ = (workspace_id, membership)
    if split not in {"development", "validation", "regression_holdout"}:
        raise HTTPException(status_code=400, detail="invalid_split")
    rows = load_split(split)  # type: ignore[arg-type]
    return {"split": split, "count": len(rows), "scenarios": [row.id for row in rows[:200]]}


@router.post("/v1/admin/voice-intelligence/evaluation/audio-synthetic")
def admin_audio_synthetic(body: AudioSyntheticBody, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    job = run_synthetic_audio_evaluation(scenario_ids=body.scenario_ids, transcript_by_id=body.transcript_by_id)
    return {"job": job.__dict__, "pronunciation_validated": job.pronunciation_validated}


@router.get("/v1/admin/voice-intelligence/evaluation/audio-jobs/{job_id}")
def admin_audio_job(job_id: str, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    job = load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return job.__dict__


@router.post("/v1/admin/voice-intelligence/evaluation/omnidim-session/{agent_id}")
def admin_omnidim_eval_session(
    agent_id: int,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    """Documented flow: workspace omnidim session or dashboard Web Call — no invented session API here."""
    return {
        "agent_id": agent_id,
        "audio_required": True,
        "pronunciation_validated": False,
        "operator_steps": [
            "POST /v1/workspaces/{workspace_id}/omnidim/employees/{employee_id}/session (existing API)",
            "Or OmniDimension dashboard → Test with Web Call",
        ],
        "gvi_version": GVI_VERSION,
    }


@router.post("/v1/admin/voice-intelligence/evaluation/sarvam-tts-probe")
def admin_sarvam_probe(_admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    return run_sarvam_tts_probe()


@router.post("/v1/admin/voice-intelligence/training/runs")
def admin_training_create(body: TrainingRunBody, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    hours = body.duration_hours if body.duration_hours in (1, 6, 12, 24) else 1
    run = create_run(duration_hours=hours, max_spend_paise=body.max_spend_paise, max_api_calls=body.max_api_calls)
    return run.__dict__


@router.get("/v1/admin/voice-intelligence/training/runs/{run_id}")
def admin_training_get(run_id: str, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    run = load_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return run.__dict__


@router.post("/v1/admin/voice-intelligence/training/runs/{run_id}/advance")
def admin_training_advance(run_id: str, _admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    run = advance_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return run.__dict__


@router.post("/v1/admin/voice-intelligence/training/runs/{run_id}/approve")
def admin_training_approve(
    run_id: str,
    body: ApproveTrainingBody,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    run = approve_candidate(run_id, approve=body.approve)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return run.__dict__


def _omnidim_admin_client() -> OmnidimClient:
    s = get_settings()
    key = (s.omnidim_api_key or "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="omnidim_api_key_missing")
    return OmnidimClient(api_key=key, base_url=s.omnidim_api_base_url)


@router.get("/v1/admin/voice-intelligence/provider-sync/sarvam")
def admin_provider_sync_sarvam(_admin: User = Depends(require_platform_admin)) -> dict[str, Any]:
    return sync_sarvam_status()


@router.get("/v1/admin/voice-intelligence/provider-sync/omnidim/preview/{agent_id}")
def admin_provider_sync_omnidim_preview(
    agent_id: int,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    return preview_omnidim_sync(_omnidim_admin_client(), agent_id)


@router.post("/v1/admin/voice-intelligence/provider-sync/omnidim")
def admin_provider_sync_omnidim(
    body: ProviderSyncBody,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    client = _omnidim_admin_client()
    ids = body.agent_ids or None
    reports = sync_all_omnidim_agents(
        client,
        dry_run=body.dry_run,
        allow_protected=body.authorize_protected,
        agent_ids=ids,
    )
    return {"gvi_version": GVI_VERSION, "dry_run": body.dry_run, "reports": reports}


@router.get("/v1/admin/voice-intelligence/provider-sync/omnidim/compare/{agent_id}")
def admin_provider_sync_omnidim_compare(
    agent_id: int,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    return compare_omnidim_agent(_omnidim_admin_client(), agent_id)


class RollbackBody(BaseModel):
    backup_path: str
    dry_run: bool = True


@router.post("/v1/admin/voice-intelligence/provider-sync/omnidim/{agent_id}/rollback")
def admin_provider_sync_omnidim_rollback(
    agent_id: int,
    body: RollbackBody,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    result = rollback_omnidim_agent(_omnidim_admin_client(), body.backup_path, dry_run=body.dry_run)
    result["agent_id"] = agent_id
    return result


@router.post("/v1/admin/voice-intelligence/provider-sync/omnidim/{agent_id}")
def admin_provider_sync_omnidim_one(
    agent_id: int,
    body: ProviderSyncBody,
    _admin: User = Depends(require_platform_admin),
) -> dict[str, Any]:
    from dataclasses import asdict

    report = sync_omnidim_agent(
        _omnidim_admin_client(),
        agent_id,
        dry_run=body.dry_run,
        allow_protected=body.authorize_protected,
    )
    return {"gvi_version": GVI_VERSION, "report": asdict(report)}