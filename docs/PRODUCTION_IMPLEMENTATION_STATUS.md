# Production implementation status

Pilot baseline on December 9, 2026: `codex/durable-review-pipeline` at
`46448830b061b1e448c8215142e80d2c514b3a32`. The published ref matched the audited
commit. This milestone is on `codex/production-hardening-vercel`.

## Baseline

| Check | Evidence |
| --- | --- |
| Local backend | Python 3.11.9, existing 21 pinned direct dependencies, Node.js 22.22.2 and TypeScript 5.7.3. The audited offline baseline was 583 passed and 7 PostgreSQL opt-ins skipped. |
| Frontend | Fresh lockfile install, 276 tests passed across 35 files, TypeScript/Vite 6.4.3 build succeeded. |
| Database | One Alembic head, `b94e6d27a041`. Six PostgreSQL integration tests passed against disposable schemas in an isolated loopback PostgreSQL 18 instance in the baseline. The combined real-scanner test was skipped in that baseline run and enabled for the implementation run. |
| Credential inventory | All-refs audit found six redacted matches. Four still match in the tracked candidate checkout. Classify privately before release. No exceptions were added. |

## Milestones

| Task ID | Status | Files | Tests | Verified evidence | Blockers | Next action |
| --- | --- | --- | --- | --- | --- | --- |
| Phase 0 CI | Local implementation | `.github/workflows/verification.yml` | Backend, PostgreSQL, frontend tests/build, isolated HTTP import and Gitleaks | Action revisions and scanner archive checksum traced to their upstream releases | Actions run pending a branch push. Tracked fixture matches can block the scanner check. | Classify matches privately and run the Actions jobs. |
| Phase 0 HTTP / Neon | Local implementation | `app.py`, `requirements.txt`, `.vercelignore`, API routers and DB setup | 599 passed, 0 skipped, 4 collection warnings with PostgreSQL and real scanner fixture enabled | Serverless preview rejects unsupported operations and exposes explicit readiness. Neon pool detection avoids session locks and startup PG options. | Hosted Python packaging, Vercel routing and actual Neon connection/resume pending. | Use isolated preview project and a disposable Neon branch when authorized. |
| Phase 0 Pinecone | Pending | — | — | Current Chroma path remains available locally. | Account entitlement and provider contract pending. | Prove versioned namespace retrieval and persistence with a mock first. |
| Phase 0 Sandbox / Dispatch | Pending | — | — | Python queue API and Sandbox deny-all documented. | Hosted entitlements and runner/consumer isolation unverified. | Prove one benign scanner job, then execute it from a durable outbox consumer. |
| T1 | Pending | — | — | Preview has no scanner execution route. | Real repository isolation proof pending. | Finish Sandbox feasibility milestone. |
| T2, T4 | Pending | — | — | CI scanner pin is separate from runtime. | Runtime modernization and report correctness pending. | Convert runtime scanner contract and add evidence/scope regressions. |
| T3, T5 | Pending | — | — | Preview demands secure cookies. | Provider privacy policy and tenant/approval hardening pending. | Implement policy and repository identity checks before enabling live review flows. |
| T6, T7 | Partial | CI and Vercel preview above | Local tests | Preview artifact definition and CI checks added. | Hosted build proof, same-origin frontend integration and full release gates pending. | Qualify both Hobby project builds and approve staging. |
| T8, T9 | Pending | — | — | Existing local worker and application checkpoints remain in service. | Durable cloud execution and release rehearsal pending. | Test retry, fencing, redrive, rollback and end-to-end acceptance. |

Local verification commands from the repository root with `backend/venv` active:

```powershell
npm.cmd ci --prefix backend/tools/parser --ignore-scripts
python -B -m pytest backend/tests -p no:cacheprovider --tb=short -o addopts=
python -B -m alembic heads
npm.cmd ci --prefix frontend --ignore-scripts
npm.cmd test --prefix frontend
npm.cmd run build --prefix frontend
```

For PostgreSQL tests set `CODEGUARDIAN_TEST_POSTGRES=1` and point `DATABASE_URL`
at a disposable local database. Set `CODEGUARDIAN_TEST_RUNTIME=1` only with the
three local scanners available. Keep real provider keys out of the test environment.
