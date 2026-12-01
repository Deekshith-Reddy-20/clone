# KAN-7 / KRY-002 — Tenant isolation and security (handoff)

**Status:** **OPEN** — SEC02 rehearsal RLS **PASS** (fresh); SEC01 interactive Google **BLOCKED**; independent Codex QA still required  
**Date:** 2026-12-01  
**Scope:** Authorization, tenant scoping, secret handling, cache isolation. MFA out of scope. UI/layout/navigation preserved. Google sign-in, Sandbox default, workspace switching, roles, `karyuk_cc`, customer records, external agents preserved.

## Repository / commit identity

| Item | Value |
|------|-------|
| Repository | `/root/karyuk-cc` (`origin` → `git@github.com:Deekshith-Reddy-20/clone.git`) |
| Baseline commit (pre-evidence pin) | `a567b69b9cb2344a850c2f850e477bb3bb51583d` |
| Evidence commit | *see tip after `docs/qa` pin — use `git log -1 --oneline -- docs/qa/KAN-7-KRY-002-handoff.md`* |
| Prior reported evidence | `docs/qa/artifacts/kry-002-tenant-security-20261201.json` (**preserve as reported**) |
| Fresh verification | `docs/qa/artifacts/kry-002-fresh-verification-20261201.json` (**label: fresh**) |

## Deployment identity

| Item | Value |
|------|-------|
| Pilot / public API `127.0.0.1:8010` | `voice_build_sha=kry-002-tenant-security-a567b69` (unchanged; still DSN user `karyuk` BYPASSRLS) |
| Rehearsal API `127.0.0.1:8014` | `voice_build_sha=kry-002-tenant-security-a567b69-rehearsal-rls` · DSN `karyuk_runtime@127.0.0.1:5436/karyuk_cc_rehearsal` |
| Web | `karyuk-web:local` / `127.0.0.1:3000` → `https://karyuk.wayfinderops.com` |
| Canonical pilot DB | `karyuk_cc` (read-only for this validation) |
| Rehearsal DB | `karyuk_cc_rehearsal` |

## Requirement classification

| Requirement | State | Evidence |
|-------------|-------|----------|
| Fresh admin → Sandbox default | **Partial** | Unit PASS; interactive Google **BLOCKED** at OAuth identifier |
| Workspace switch cache isolation | **Working** | Reload + BFF `workspace_not_selected` + `cache: no-store` |
| API tenant ownership | **Working** | Prior artifact PASS (reported) |
| Role gates | **Working** | Prior + fresh regressions |
| Session / registration closed | **Working** | Prior artifact |
| Credential hygiene + unsigned Outpero webhook | **Working** | Prior + six scoped fixes preserved |
| Runtime RLS under non-bypass identity | **Working (rehearsal)** | Fresh cutover + `karyuk_runtime` proof |
| Exotel / voice WS shared-secret | **Unchanged** | Pending separate secret rollout |
| MFA | **Out of scope** | — |

## Permission matrix (effective)

| Action | owner | admin | operator | viewer | non-member |
|--------|-------|-------|----------|--------|------------|
| Read calls / leads / notifications | allow | allow | allow | allow | 404 |
| Operate campaigns / lead writes | allow | allow | allow | 403 | 404 |
| Config: OmniDim provision / GVI migrate | allow | allow | 403 | 403 | 404 |
| Platform admin invite / global GVI | platform_admin only | — | — | — | 403 |
| Public registration | — | — | — | — | 403 (`invite_only`) |

## Mandatory cases

| ID | Prior (reported) | Fresh verification | Notes |
|----|------------------|--------------------|-------|
| SEC01 fresh Sandbox (interactive) | BLOCKED | **BLOCKED** | Reached Google OAuth for `wayfinderops.com`; needs account-holder completion |
| SEC01 switch / late response | PASS | PASS (unchanged) | Code/BFF path |
| SEC02 API tenant isolation | PASS | PASS (prior retained) | |
| SEC02 runtime RLS | FAIL (pilot BYPASSRLS) | **PASS (rehearsal)** | `karyuk_runtime` NOBYPASSRLS; pilot left unchanged |
| SEC03 roles | PASS | PASS (regressions) | |
| SEC04 session / registration | PASS | PASS (prior) | |
| SEC05 credentials / webhooks / media | PASS | PASS (prior) | |

## SEC02 — Runtime RLS (fresh)

### Pool identity (pilot 8010 — reported, unchanged)

- Effective DB user: `karyuk` · **superuser=true** · **BYPASSRLS=true**
- Policies present (53) and `app.enter_workspace` exists, but bypassed for the pilot connection
- Tenant context: `database.py` `after_begin` reapplies/clears `app.workspace_id` / `app.actor_user_id` when enter functions exist

### Rehearsal cutover (authorized for rehearsal only)

**Before:** `karyuk_runtime` could connect but lacked `USAGE` on schema `app` and table DML grants (inherited `karyuk_app` privileges missing).

**Applied:** `docs/qa/artifacts/kry-002-sec02-rehearsal-cutover.sql` on `karyuk_cc_rehearsal` only  
**Rollback:** `docs/qa/artifacts/kry-002-sec02-rehearsal-cutover-rollback.sql` (+ point 8014 back to owner DSN if needed)

**After (as `karyuk_runtime`):**

| Check | Result |
|-------|--------|
| superuser / BYPASSRLS | false / false |
| calls with no tenant context | 0 |
| forged `enter_workspace` | rejected (`workspace membership not verified`) |
| enter Dev Workspace | 255 calls |
| enter QA Isolation Tenant | 0 calls |
| clear GUCs | 0 calls |
| same-tenant insert + delete | PASS |
| cross-tenant insert | denied SQLSTATE `42501` |
| Rehearsal API cross-workspace call GET | 404 |
| Rehearsal API DSN | user=`karyuk_runtime` db=`karyuk_cc_rehearsal` port=5436 |

Pilot `8010` was **not** cut over (pilot read-only / live dispatch remains disabled for this validation).

## SEC01 — Interactive Google (fresh)

1. Opened `https://karyuk.wayfinderops.com/sign-in` (UI intact).
2. Started `https://karyuk.wayfinderops.com/api/auth/google/start`.
3. Landed on Google account identifier for `wayfinderops.com` — **interactive credential step required**.
4. **BLOCKED** pending approved admin + customer-only account holder completing Google sign-in, then Sandbox landing / A→B→A / refresh / re-login checks.
5. Supporting unit check retained: admin→Sandbox, customer never Sandbox (`workspace-selection.ts`).

## Six scoped fixes (preserved)

1. Outpero workspace webhook fail-closed (503) when signing secret missing  
2. `require_roles(None)` denies  
3. GVI workspace POSTs → CONFIG_ROLES  
4. OmniDim provision POSTs → CONFIG_ROLES  
5. SSE membership revoke uses `db.expire`  
6. Outpero `/tmp` dumps without body/phone preview  

## Regressions (fresh)

```bash
cd /root/karyuk-cc/api && .venv/bin/pytest tests/test_role_gates.py tests/test_outpero_webhook_http.py \
  tests/test_tenant_call_access.py::test_search_and_export_stay_inside_the_workspace \
  tests/test_tenant_call_access.py::test_http_search_export_and_audio_reject_other_workspace \
  tests/test_private_access.py -q
# 22 passed
```

## Codex independent retest checklist

1. Confirm rehearsal API `GET http://127.0.0.1:8014/health` → `kry-002-tenant-security-a567b69-rehearsal-rls`.
2. Confirm post-cutover artifact: no-context 0 rows; forged enter rejected; cross-tenant insert `42501`.
3. Confirm pilot `8010` still `kry-002-tenant-security-a567b69` and was not cut over.
4. Re-run SEC01 only after account-holder Google completion; do not mark PASS from unit check alone.
5. Treat prior `kry-002-tenant-security-20261201.json` as reported evidence; use `kry-002-fresh-verification-20261201.json` for this pass.

## Artifacts

- `docs/qa/artifacts/kry-002-tenant-security-20261201.json` (prior reported)
- `docs/qa/artifacts/kry-002-fresh-verification-20261201.json`
- `docs/qa/artifacts/kry-002-sec02-role-audit-20261201.json`
- `docs/qa/artifacts/kry-002-sec02-rehearsal-cutover.sql` / `-rollback.sql`
- `docs/qa/artifacts/kry-002-sec02-rehearsal-rls-postcutover-20261201.json`
- `docs/qa/artifacts/kry-002-sec01-interactive-20261201.json`
- `docs/qa/JIRA-KRY-002-STATUS.md`

**Close criteria (not yet met):** SEC01 interactive PASS + independent Codex sign-off. SEC02 rehearsal RLS is PASS; live/pilot RLS cutover remains a separate approval.
