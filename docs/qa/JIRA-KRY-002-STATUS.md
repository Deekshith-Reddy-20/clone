# KRY-002 — Jira status packet (2026-12-01)

**Ticket:** KRY-002 (KAN-7 tenant isolation and security)  
**Verdict:** **OPEN** — SEC02 rehearsal RLS closed PASS; SEC01 interactive Google still BLOCKED; Codex sign-off pending

## Suggested Jira comment (paste)

```
KAN-7 / KRY-002 update (2026-12-01) — fresh verification after rehearsal RLS cutover.

Repo: karyuk-cc on origin Deekshith-Reddy-20/clone.git
Prior reported artifact (preserved): kry-002-tenant-security-20261201.json
Fresh verification: kry-002-fresh-verification-20261201.json
Handoff: docs/qa/KAN-7-KRY-002-handoff.md

Deployed identity:
- Pilot API 8010: voice_build_sha=kry-002-tenant-security-a567b69 (unchanged; still BYPASSRLS karyuk; pilot read-only)
- Rehearsal API 8014: voice_build_sha=kry-002-tenant-security-a567b69-rehearsal-rls · karyuk_runtime @ karyuk_cc_rehearsal

Mandatory cases:
- SEC01 interactive Google: BLOCKED — OAuth reached accounts.google.com for wayfinderops.com; needs approved admin + customer-only account-holder completion. Unit Sandbox-default check retained as supporting evidence.
- SEC01 switch/cache isolation: PASS (prior)
- SEC02 API tenant isolation: PASS (prior retained)
- SEC02 runtime RLS: PASS in rehearsal — karyuk_runtime NOSUPERUSER/NOBYPASSRLS; no-context 0 rows; forged enter rejected; cross-tenant insert SQLSTATE 42501; rehearsal API cross-GET 404. Cutover SQL + rollback attached. Live/pilot DSN not changed.
- SEC03–SEC05: PASS (prior + regressions 22 passed)

Six scoped fixes preserved. Exotel/voice WS secret rollout still deferred.

Keep OPEN until SEC01 interactive PASS + Codex sign-off.
```

## Attachments

1. `docs/qa/KAN-7-KRY-002-handoff.md`
2. `docs/qa/artifacts/kry-002-tenant-security-20261201.json` (prior reported)
3. `docs/qa/artifacts/kry-002-fresh-verification-20261201.json`
4. `docs/qa/artifacts/kry-002-sec02-rehearsal-rls-postcutover-20261201.json`
5. `docs/qa/artifacts/kry-002-sec02-rehearsal-cutover.sql`
6. `docs/qa/artifacts/kry-002-sec02-rehearsal-cutover-rollback.sql`
7. `docs/qa/artifacts/kry-002-sec01-interactive-20261201.json`
