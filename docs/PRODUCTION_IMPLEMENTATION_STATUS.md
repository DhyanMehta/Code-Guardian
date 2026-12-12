# Production implementation status

CG-M1 uses the packaged Alembic head `78bb627b97e4` without a schema change.
The initial pilot uses a durable one-attempt reservation per built-in fixture
and a single forwarded create request per reservation. Hosted guest counts,
Queue delivery, cleanup, and costs still require provider evidence.
CG-HIST-01 and CG-HIST-02 remain unresolved.

## Local application correctness follow-up

- `CG-AUTH-01`: callback and refresh share bounded inventory validation. Invalid responses
  and failed authorization checks preserve the last verified links. OAuth upstream errors
  use stable public messages. A successful callback establishes the session via cookie.
- `CG-AUTH-02`: GitHub quota failures return HTTP 429 with validated retry timing.
  Permission denial stays separate. A delayed 401 from an older request cannot clear
  a newer frontend session.
- `CG-DB-01`: both readiness profiles require the exact packaged Alembic revision set.
- `CG-IN-01`: the local manual admission endpoint requires a UUID operation key.
  A scoped PostgreSQL constraint makes concurrent retries converge. The browser keeps
  the operation key through an uncertain response and allocates a new one after success.
- Regression coverage includes incomplete GitHub pages, rollback, quota and permission
  distinctions, delayed frontend reads and writes, PostgreSQL readiness and concurrent
  admission, and browser retry with the original operation key.
- Follow-up schema head: `78bb627b97e4`. Existing rows keep null manual keys. A schema
  downgrade removes the keys and their replay protection, so drain or reconcile
  outstanding manual requests before a separately authorized rollback.
- Hosted CI and protected cloud verification are pending for this follow-up. Both
  historical incident dispositions remain open. The protected synthetic pilot and
  public review intake remain gated.


## Sanitized publication candidate

- The release candidate uses a clean ancestry and is verified separately
  from the original release range. CG-HIST-01 and CG-HIST-02 remain open
  for the previously published refs. See the
  [owner procedure](RELEASE_SECRET_DISPOSITION.md).
- **PASS, local secret gate regression.** The first-push CI path compares
  against the default-branch merge base and scans all reachable candidate
  commits if no comparison is available. Gitleaks 8.30.1 rejects a newly
  generated fixture in a previously affected path in directory, staged and
  commit-range modes. The workflow retains strict default rules and an empty
  ignore file.
- **PASS, local protected staging controls.** The API and Queue consumers
  fail closed outside Vercel Preview. The default pilot registers one scanner
  subscriber. The optional overlay registers scheduled recovery separately.
  The operator status reports scoped Queue 429 counts, and a throttled batch
  stops publishing until a later attempt. The local tests exercised overlapping
  recovery calls, shared publication leases, and bounded retry handling.
- **PASS, local regressions.** Windows Python 3.11.9 with disposable PostgreSQL
  18 and real scanners passed 663 backend tests, zero skips, and four existing
  collection warnings. The Vite build and 277 frontend tests passed in the same
  shell with the staging `/api` environment. The separate Vitest configuration
  kept unit fixtures deterministic. Linux Python 3.12.3 passed the locked
  HTTP and embedded Queue checks. The packaged head at that historical checkpoint was `45bd197e0f83`.
- **BLOCKED, protected and public deployment.** Track the open legacy incidents separately
  and authorize the disposable Vercel Hobby and Neon Free proof before cloud
  operations. The [two-fixture runbook](VERCEL_SYNTHETIC_PILOT.md) documents
  quota and rollback. [Pinecone](PINECONE_SYNTHETIC_ACCEPTANCE.md) uses a
  separately authorized synthetic test. Actual Queue, Sandbox, Neon, Pinecone
  and Schedules enforcement remain unverified. No cloud resources were used.

## Protected cloud qualification (BLOCKED)

- **PASS locally.** Protected pilot admission requires a configured scanner
  snapshot identifier. The authenticated `/pilot/ready` route compares the
  staging database schema against the head packaged by the deployed artifact.
  That earlier local test used `45bd197e0f83`.
  Queue publication, claims, recovery, status, cancellation, and cleanup use
  the synthetic installation and repository pair. Regression tests exercise
  an unrelated review under the same installation.
- **PARTIAL, unattended recovery.** The optional Vercel Schedules overlay
  can send a private Queue message to the same bounded reconciliation service
  used by the operator. It requires an explicit staging flag and the default
  deployment has no schedule. Hobby beta documentation allows a 15-minute
  cadence with a 15-minute jitter window and permits late or skipped runs.
  Measure actual recovery under interruption and confirm account quota before
  establishing a production recovery objective. If the measured timing or
  failure behavior misses the required target, take that decision to the
  requested architecture review. [Vercel Schedules](https://vercel.com/docs/schedules/concepts)
- **PASS, local frontend packaging.** An explicit approved HTTP preview
  origin generates the Vite staging configuration with a same-origin `/api`
  rewrite and browser deep-link rules. Protected cross-project rewrite,
  browser cookies, OAuth and CSRF behavior still require hosted evidence.
- **PASS, local regression.** The full backend suite passed 658 tests with
  zero skips and four existing collection warnings on Windows Python 3.11.9,
  disposable PostgreSQL 18 and real local scanners. The frontend suite passed
  277 tests and the `/api` Vite build and bundle secret scan passed. The locked
  Linux Python 3.12.3 environments passed the HTTP preview and embedded Queue
  SDK smoke tests, including dispatch of a synthetic schedule occurrence.
  All nine CI shell blocks passed Bash syntax checks.
- **FAIL, push-range secret gate.** The tracked tree is clean under native
  Gitleaks 8.30.1 with strict default rules. Four historical matches are in the
  range from the local `origin/HEAD` merge base to the candidate. Six matches
  appear across all local refs. They are the same two candidate values copied
  through three fixture paths, and neither matches the published AWS example.
  Their source context suggests fixture use. Their origin and issuer status
  remain unverified. Keep the history gate in place and obtain trustworthy
  generator or issuer evidence before any exact historical remediation.
  The previously removed literals remain absent from the release tree.
  [AWS credential examples](https://docs.aws.amazon.com/AmazonS3/latest/developerguide/MakingRequests.html)
- **BLOCKED, hosted providers.** No authorized account access, confirmed
  quota, or permission to create resources, deploy, run live migrations or
  push was available. Vercel HTTP, Queues, Sandbox, Neon, and Pinecone all
  require actual acceptance evidence. Hosted four-agent integration stays
  gated on the protected pilot. No public intake, production webhook,
  comment delivery or auto-fix traffic was enabled. Cloud cost was $0.
  See [pilot qualification steps](VERCEL_SYNTHETIC_PILOT.md) and
  [frontend and HTTP deployment steps](VERCEL_DEPLOYMENT.md).

## Phase 4 — Versioned standards and complete local reviews (partial)

- Migration `45bd197e0f83` adds immutable standards source revisions and a
  separate active Pinecone version per installation. PostgreSQL owns the text,
  filename, ownership and version metadata. A migration downgrade refuses to
  discard authoritative revisions. Local Chroma standards and uploads continue
  to use their existing pointer.
- The Pinecone adapter uses installation-derived namespaces, version-filtered
  search and canonical PostgreSQL passages for citations. The Quality Agent
  can enumerate all passages from the pinned version for deterministic rules.
  Activation verifies vector visibility before replacing the active version
  and checks for concurrent pointer changes. Retained versions can be rebuilt
  from their original text.
- The local review service accepts an injected standards reader, captures
  the active version on the first attempt and preserves it on retries. The
  controlled review exercises the same four agents and report persistence as
  the Chroma path, with a disposable PostgreSQL database, real local scanners,
  synthetic model responses, an in-memory Pinecone transport and no GitHub write.
- The local golden corpus uses the cached `all-MiniLM-L6-v2` model and a
  synthetic Euclidean index. A fixture cutoff of `1.1` accepts the three
  expected citations and rejects an unrelated query. The fixture cutoff has
  no production default.
- Local verification passed 651 backend tests with zero skips and four
  existing collection warnings, 276 frontend tests, the Vite build, and the
  Linux HTTP smoke test. Alembic reported one head and the PostgreSQL suite
  exercised fresh upgrades and the migration round trip.
- Hosted wiring remains open. Advance the Phase 2 acceptance gates with real
  protected Vercel, Neon, Queue and Sandbox evidence. Validate Pinecone search
  against the golden corpus with the deployed model artifact and index.
  Review authorization for transmitting repository-derived embeddings,
  and verify bounded recovery and quota behavior before enabling any provider
  traffic, public review intake or report delivery.

## Phase 3 — Application correctness, privacy and authorization (local gate passed)

### Local hardening follow-up

- Migration `f41bc8e72d60` adds nullable `reviews.merge_base_sha`. Review
  execution verifies the detached checkout against the recorded head, rejects
  absent or ambiguous Git history, and uses the exact resolved revision pair
  for the change list, patch, checkpoint identity and report. Hosted Bandit
  fixtures have no Git history, so their value remains null.
- `reviews.repo_id IS NULL` is the durable marker for unresolved historical
  repository identity. Local and hosted review lists, metrics, detail, reports
  and auto-fix exclude these rows. The worker also refuses installation-backed
  analysis or bot delivery without a recorded ID. Nothing backfills IDs from
  repository names. The available review rows and fixture history do not
  establish historical ownership for those records. Only authenticated
  historical ingestion evidence tied to the original review could justify a
  later, audited reconciliation.
- Opted-in repository prompts require a successful native Gitleaks 8.30.1
  stdin screen in addition to the credential-pattern screen. Scanner failure,
  uncertain classification, oversized input and disabled installation policy
  prevent a send. Retries reuse copies of the classified payload. Screening
  remains a defense in depth for approved content.
- Gitleaks never invokes Docker. Local development uses the pinned native
  executable or the verified executable already built into the backend image.
  Hosted sandbox images require their own trusted native scanner and must not
  receive a Docker socket or host path mounts.
- The two tracked test scripts no longer carry the historical credential-like
  literals. The path probe generates disposable synthetic data locally. The
  public release gate still requires private review of the six prior history
  matches. The script context establishes fixture intent but there is no
  issuer or trustworthy provenance record for every historical literal.
  No values were reproduced, no scanner exception was added, and no history
  was rewritten.
- The full backend suite passed 648 tests with zero skips and four collection
  warnings using Windows Python 3.11.9, disposable PostgreSQL 18 and real local
  scanners. The frontend suite and Vite build passed. The Linux Python 3.12.3
  HTTP smoke test passed using previously installed locked wheels. Native
  Gitleaks stdin checks passed for both clean and harmless synthetic input,
  and the candidate tracked release tree passed the secret scan. The all-refs
  scan still returned six historical matches. No hosted resources were used.

### Previous Phase 3 checkpoint

Runtime Gitleaks commit `356249ff7c93f4c478b64d4a6adf597aeedc5642`.

- **Scanner evidence, T4.** Security aggregation starts from deterministic
  scanner observations. It deduplicates matching fingerprints while preserving
  independent scanner evidence. PostgreSQL and the dashboard use the existing
  evidence fields for scanner identity, rule ID, fingerprint and original
  severity. AI severity and explanations appear separately when available.
- **PR scope, T4.** A detached checkout requires a full recorded head SHA.
  Diff construction requires the recorded base SHA and a reachable merge base.
  An empty PR diff does not run a workspace scan. Invalid scope and paths with
  no analyzable lines are surfaced as coverage gaps. Diff parsing accepts at
  most 500 changed paths and 4 MiB of Git output. Repository-wide scanner
  resource limits, full rename and unusual-filename acceptance, and a
  persisted merge-base audit field remain open.
- **Gitleaks, T2.** The runtime and Linux container use version 8.30.1 and
  the supported `dir` command. The container build checks the release archive
  hash. The scanner uses explicit rules, full redaction, a private temporary
  directory and bounded report reads. Invalid or missing evidence is a failure.
  Safe entries survive a partial scanner error. Real native clean and
  synthetic-finding cases passed. The Docker fallback was not exercised.
  A fresh all-refs scan reported six redacted matches, including the four
  tracked fixture matches. Provenance remains a private release check.
- **Provider privacy, T3.** Repository-derived prompts are blocked by default.
  `LLM_SOURCE_INSTALLATIONS` explicitly lists permitted installations.
  `LLM_ALLOW_LOCAL_SOURCE` enables standalone local use. Opted-in prompts
  are screened for recognized credential forms and bounded before the first
  request and every retry. Provider exception bodies are omitted from logs
  and errors. This screening does not establish that an opted-in repository
  is free of sensitive material. No real provider calls were made.
- **Tenant access and auto-fix, T5.** Review lists and metrics use exact
  installation-scoped repository access. Known IDs protect against transferred
  and reused names. The HTTP preview excludes historical rows without a
  repository ID. The local app preserves installation-scoped historical
  name access pending a verified identity backfill. Approval requires an
  authenticated collaborator, live permission, the recorded proposal SHA,
  and the current reviewed PR head. The update is conditional on the original
  proposal still being pending. There is no merge.
- At that checkpoint, no migration was added and the Alembic head was `e2a63d91ca44`. Phase 2's
  hosted isolation, quota and recovery gates remain open, as does the release
  secret gate. The public review intake remains disabled. Phase 4 awaits the
  remaining Phase 3 local acceptance work.
- Verification on Windows Python 3.11.9 used disposable UTF-8 PostgreSQL 18
  with the database and real-scanner opt-ins enabled.
  `python -B -m pytest backend/tests -p no:cacheprovider --tb=short`
  passed 641 tests with zero skips and four collection warnings.
  `npm.cmd test --prefix frontend` passed 276 tests and
  `npm.cmd run build --prefix frontend` passed. The current
  `scripts.verify_http_preview` smoke test passed on Linux Python 3.12.3
  using the previously installed hash-locked HTTP wheel set. All nine CI
  shell blocks passed Bash syntax checks. Hosted cost was $0.

## Phase 2 — Secure and durable review execution (PARTIAL)

Local scanner contract commit `c368e250d197e7942f14542b174d51ab2ee57d42`.

- `backend/tools/sandbox_evidence.py` implements the trusted-side Bandit
  contract for T1. It bounds and hashes the Python snapshot, validates scanner
  exit codes and JSON against submitted paths and line ranges, and retains safe
  partial findings on incomplete coverage. It has no credentials or provider
  dependency.
- `backend/tests/test_tools/test_sandbox_evidence.py` passed 13 tests with
  Python 3.11.9 and Bandit 1.8.2. Two tests ran real Bandit against harmless
  clean and B101 fixtures. The other tests verify invalid paths and results,
  size bounds, process failure and safe partial evidence.
- Hosted isolation is blocked pending an authorized Hobby project. Prove
  deny-all DNS and HTTPS, absence of sensitive environment variables,
  writable storage and output bounds, timeout and cancellation cleanup with a
  prebuilt scanner bundle before accepting repository source. The local Bandit
  checks establish evidence parsing. They do not exercise the Vercel firewall,
  process limits or microVM lifecycle.
- For T8, `backend/db/models.py` and additive migration `c3f8e422a913`
  introduce hosted executor ownership, immutable repository IDs at admission,
  scoped request keys and review outbox events. Existing rows default to local.
  `backend/services/review_outbox.py` inserts the review and its outbox event in
  the caller's transaction. Concurrent duplicate admissions return the original
  IDs, and the same request key cannot identify a different revision.
- `backend/worker.py`, `backend/services/review_service.py` and
  `backend/api/autofix.py` keep hosted rows out of legacy recovery, execution,
  delivery and auto-fix paths. Apply the migration before running this revision's
  local worker. The previous worker must be retired before sharing a database
  with hosted execution.
- `backend/services/hosted_dispatch.py` adds bounded publication leases,
  stable event idempotency keys, retry/backoff, generation redrive, PostgreSQL
  execution fencing, cancellation and abandoned guest recovery.
  `backend/db/migrations/versions/e2a63d91ca44_hosted_execution_leases.py`
  stores bounded state and validated synthetic evidence. Its downgrade
  refuses to discard durable execution or publication state.
- `backend/pilot_app.py` exposes protected synthetic fixture admission,
  reconciliation, status and cancellation in a separate opt-in build.
  `backend/services/pilot_subscriber.py` registers the queue receiver, and
  `backend/tools/vercel_bandit.py` implements the deny-all Bandit snapshot
  runner with input, process and stream limits. Public intake and GitHub
  delivery stay off. [Protected pilot runbook](VERCEL_SYNTHETIC_PILOT.md)
- `deploy/pilot/` contains the separate build overlay and hash locks for
  Queue 0.11.2, Sandbox 1.3.0 and Bandit 1.8.2. The 46-wheel pilot lock
  installed offline on Ubuntu 24.04 x86-64 with Python 3.12.3. `pip check`
  and `python -B -m scripts.verify_pilot_sdk` passed using the real embedded
  Vercel Queue SDK in the test process. The new CI job repeats that proof.
- Full local backend verification with disposable UTF-8 PostgreSQL 18 and real
  scanner opt-ins passed 629 tests with four collection warnings. The tests
  cover a lost publish receipt, simultaneous claims, late results, cancellation,
  lost delivery redrive and protected admission through persisted fixture
  evidence with mocked provider boundaries. The Alembic head at that checkpoint was
  `e2a63d91ca44`.
- Hosted entitlement, private subscriber invocation, restore from the trusted
  scanner snapshot, actual DNS/HTTPS denial, resource boundaries and cleanup
  remain blocked on an authorized Hobby project and dedicated Neon Free
  database. The pilot uses operator reconciliation. Hobby's daily cron does
  not meet a short recovery target. Hosted cost was $0.
- The full backend run passed 619 tests with four collection warnings on
  disposable UTF-8 PostgreSQL 18 with real scanners enabled. This includes
  concurrent duplicate admission, rollback, worker ownership and migration
  round-trip coverage. Alembic reported the single head `c3f8e422a913`.
  The clean Linux HTTP smoke test also passed with that revision.

## Phase 1 — Production foundation

Local implementation commit `520d397933882336746cf9e1efad869bd5f47545`.

- `requirements-http.in`, `requirements.txt`, `.python-version` and
  `vercel.json` pin the Linux HTTP package and explicitly select the
  hash-checked install in the Vercel builder. The clean Linux CI job downloads
  wheels before installing offline and runs `scripts/verify_http_preview.py`.
  On disposable Ubuntu 24.04 x86-64 with Python 3.12.3, 32 hash-verified
  wheels installed with the index disabled. `pip check` and the ASGI
  health, synthetic OAuth, encryption and mutation checks passed. The
  wheelhouse was 19 MiB and the installed dependencies were 87 MiB.
- `backend/main.py`, `backend/api/runtime.py` and `backend/api/health.py`
  restrict preview writes to the three OAuth/session paths and require OAuth
  configuration for preview readiness. Local route behavior remains covered by
  the existing suites.
- `backend/db/migrations/env.py` checks both configured and supplied migration
  connections for recognized Neon pooler URLs. A PostgreSQL regression exercises
  the serverless engine's transaction settings, rollback and fresh connection.
- Local Windows checks passed with Python 3.11.9 and a disposable UTF-8
  PostgreSQL 18 instance. With both PG and real-scanner opt-ins enabled,
  `python -B -m pytest backend/tests -p no:cacheprovider --tb=short` yielded
  604 passed and four collection warnings. `npm.cmd test --prefix frontend`
  yielded 276 passed and `npm.cmd run build --prefix frontend` passed.
  Eight CI shell blocks and the Vercel install command passed Bash syntax checks.
- Hosted Actions, the actual Vercel artifact and Neon pooler behavior remain
  blocked pending authorized access. The secret gate still detects four tracked
  fixture matches and two additional historical matches. Fixture intent is
  evident but credential provenance remains unverified. No exceptions apply.
- This phase addresses T6 and T7 and strengthens the connection boundary for T8.
  All work used local tooling and publicly available packages. Hosted cost was $0.

## Phase 0 baseline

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
