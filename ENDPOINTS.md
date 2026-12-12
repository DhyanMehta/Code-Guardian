# CodeGuardian AI — API Contract (living document)

The local full application runs `backend.main:app` with the local worker.
The root `app.py` serves the restricted Vercel HTTP Preview.
The synthetic pilot overlays `deploy/pilot/app.py` and its matching package
configuration. It serves protected fixture operations only.

Base URL (frontend's local default): `http://localhost:8080`

Status legend: **[implemented]** = live as of the current session · **[planned]** = stubbed / future session.

## Current reliability changes (`Dhyan`)

- `POST /auth/installations/refresh` — authenticated, bodyless access reconciliation using the user's GitHub credential. Returns the same profile as `GET /auth/me`: `id:number`, `github_user_id:number`, `github_login:string`, `avatar_url:string|null`, `installations:Array<{id:number,account_login:string,account_type:string,target_type:string,role:string,suspended:boolean}>`. Setup URL parameters never grant access. Complete discovery updates roles, suspension metadata and links without changing review policy; failed/incomplete discovery leaves links unchanged. A fresh login is required on 401. GitHub failures surface as errors with a manual refresh path.

These updates supersede older session descriptions below. See
[the backend reliability contract](docs/BACKEND_RELIABILITY.md) for deployment and flow details.

- Reviews are queued durably; run `python -m backend.worker` separately from the API.
- Repository endpoints check the signed-in user's live GitHub access. Creating reviews and auto-fixes requires write permission. Settings and standards require verified owner/admin access.
- After migrating, existing users must sign in again. User tokens are encrypted using `TOKEN_ENCRYPTION_KEY`; logout invalidates existing sessions.
- Review detail includes `started_at`, `standards_version`, `delivery_status`, `delivery_error`, and `comment_id`. Findings include `evidence`; agent runs include `raw_findings`. Missing historical agent results are `unknown` with `recorded: false`.
- A completed analysis can have failed comment delivery. The report endpoint returns the saved Markdown snapshot; the worker retries delivery separately.
- Quality suggestions without deterministic proof are informational advisories. Degraded or unknown coverage must not be displayed as a clean review.
- Standards upload/status returns `version`; reset affects future reviews and retains previous version collections.
- Pull listings accept `page` and `per_page` (default 50, maximum 100).
- Auto-fix approval uses the signed-in user's identity. The legacy `approved_by` request value is ignored; an empty body is accepted. Approval never merges code.
- Browser mutations require a configured origin; cookie-based clients must send credentials.

## Health
- `GET /health/live` — liveness probe. Returns 200 if the process is up. **[implemented — Session 1]**
- `GET /health/ready` — readiness probe. Checks current DB migration, populated default standards, worker heartbeat, and credential configuration; degrades
  gracefully when dependencies are unavailable. **[implemented — Session 1]**

## GitHub Webhooks
- `POST /webhooks/github` — receives GitHub PR events. Verifies the HMAC signature
  (`X-Hub-Signature-256`) against `GITHUB_WEBHOOK_SECRET`. On invalid signature returns
  401/403. On a valid `pull_request` `opened`/`synchronize`/`reopened` event, creates a
  durable pending Review row for the separate worker, and returns 202
  Accepted with `review_id`. **[implemented — Session 1 (signature) + Session 5 (dispatch)]**

## Reviews (dashboard-facing)
- `GET /reviews` — list past reviews, newest first. Query params: `limit` (1-200,
  default 50), `offset`, `repo`. Returns an **envelope**
  `{items, total, limit, offset}` — `total` is the unfiltered-by-page row count so
  the dashboard can paginate without a second request. Each item carries `id`,
  `repo_full_name`, `pr_number`, `commit_sha`, `status`, `summary`, `is_fork`,
  `created_at`, `completed_at`, `finding_count`, `severity_counts` (all six severity
  keys always present), `agent_counts` (all four agents always present),
  `fixable_count`, `autofix_status`, `autofix_branch`, and `degraded_agents`.
  **[implemented — Session 5, envelope + counts added Session 6]**
  *Breaking change in Session 6: previously returned a bare JSON array.*
- `GET /reviews/{id}` — full review detail. `findings` is a flat array **pre-ranked**
  by the report builder's own ordering with a 1-based `rank`, so a finding's number
  matches the posted PR comment; `findings_by_agent` retains the grouped view with
  the same ranks. Also returns `severity_counts`, `agent_counts`, `fixable_count`,
  `agent_runs` (per-agent `outcome`/`recorded`/`finding_count`/`failure_reason`/
  `notes`/`scanner_statuses`/`scanner_info`), and an `autofix` object including
  `applied_count` and the durable `skipped_fixes` list.
  **[implemented — Session 5, extended Session 6]**
- `GET /reviews/{id}/report` — rendered PR-comment markdown for a completed or failed
  review. 409 while still pending/running. Agent statuses are read from persisted
  `review_agent_runs` rows, so the output is byte-identical to the comment that was
  posted to GitHub. **[implemented — Session 5, fidelity fixed Session 6]**

## Code Health (dashboard-facing)
- `GET /metrics/trends` — code-health metrics over time for charts. Query params:
  `repo`, `limit` (1-500, default 50), `days`, `since`. Returns `{range, repos,
  points, totals}`. `points` are **chronological (oldest first)** so charts read left
  to right — the opposite of `GET /reviews`. Each point carries per-review
  `severity_counts`, `agent_counts`, a `weighted_index`, and three coverage fields so
  a coverage gap is never rendered as an improvement: `degraded_agents` (agents that
  recorded a non-OK outcome), `unrecorded_agents` (agents with no persisted run at
  all), and `coverage_recorded` / `coverage_complete`. **`coverage_complete` is true
  only when coverage is both known and clean** — a review predating agent-run
  persistence is `coverage_recorded: false`, never `coverage_complete: true`.
  `totals` additionally reports `coverage_recorded_reviews`,
  `coverage_complete_reviews`, and `reviews_with_coverage_gap` so the dashboard can
  state how much of the series is a trustworthy baseline.
  `totals.weights_used` discloses the severity weights behind the index. No duration
  series: `completed_at` only exists from Session 6 onward. **[implemented — Session 6]**
  *Corrected in Session 6 Checkpoint 3: `coverage_complete` previously inferred a
  complete run from an empty `review_agent_runs` relationship, which reported all six
  legacy reviews as verified-complete.*

## Auto-Fix Gate
- `POST /reviews/{id}/autofix` — create an auto-fix commit on a new branch (never
  merges). Applies drafted tests and docstrings with apply-time re-validation.
  Returns 201 with branch name and applied/skipped counts. Returns 422 for fork PRs,
  409 if already pending, 400 if no fixable findings. **[implemented — Session 5]**
- `POST /reviews/{id}/autofix/approve` — record explicit human approval for the
  auto-fix branch. Approval identity comes from the authenticated session. **[implemented — Session 5]**
- `POST /reviews/{id}/autofix/reject` — reject the auto-fix branch. **[implemented — Session 5]**

## Authentication and user session

- `GET /auth/github/login` returns the GitHub authorization URL and sets a short-lived HttpOnly state cookie.
- `POST /auth/github/callback` validates state, exchanges the authorization code, verifies the complete installation inventory, and stores GitHub user credentials encrypted. It returns the user object and sets the HttpOnly, SameSite=Lax session cookie. HTTPS deployments require secure cookies. The response body contains no session or provider token.
- `GET /auth/me` uses the session cookie and returns the current profile and linked installations.
- `POST /auth/installations/refresh` reconciles a verified complete GitHub inventory. An incomplete response or unavailable role verification leaves the previous links and roles intact.
- `POST /auth/logout` revokes existing sessions and clears the session cookie.

## Installations and repository discovery

- `GET /installations` lists installations linked to the signed-in user.
- `GET /installations/{id}/repos` uses live user-scoped GitHub access to list the permitted repositories.
- `GET /installations/{id}/repos/{owner}/{repo}/pulls` lists pull requests using live user authorization.
- `POST /installations/{id}/repos/{owner}/{repo}/pulls/{number}/review` requires a UUID `Idempotency-Key` header and current repository write access. A retry with the same actor, installation, immutable repository ID and key returns the original review ID even if the PR head moved. Using that key for another PR in the same scope returns 409. Send a new key for an intentional rerun. This route uses the local executor and remains disabled in HTTP Preview.
- GitHub quota exhaustion returns HTTP 429 with a validated `Retry-After` value in seconds. GitHub permission denial and expired authorization retain their distinct 403 and 401 responses.

## CORS

The dashboard sends credentials and uses an explicit origin allowlist. Hosted frontend requests use same-origin `/api`. Browser mutations enforce the configured origins. The API allows the `Idempotency-Key` request header and exposes `Retry-After` to authorized cross-origin browser clients.

# Frontend flow additions (2026-10-09)

- `GET /auth/installation-url` (authenticated): `{url:string}`. GitHub App installer URL from `GITHUB_APP_SLUG` or known app metadata; explicit 503 if unavailable.
- `GET /profile/review-mode` (authenticated): `{installations:[{id:number,account_login:string,review_mode:"auto"|"manual"}],review_mode:"auto"|"manual"|"mixed"|null,version:string}`. Only active installations administered by the caller are included.
- `PATCH /profile/review-mode`: body `{review_mode:"auto"|"manual",version:string}`. Live administrator checks precede one atomic update across the current scope. Returns the same shape; stale scope/modes return 409. No per-user override of shared installation policy.
- `GET /reviews/{id}` additionally returns `attempt:number`, `heartbeat_at:string|null`, and `progress:[{id:number,attempt:number,stage:"checkout"|"analysis"|"agent"|"aggregation",agent:"security"|"quality"|"test_gap"|"documentation"|null,status:"started"|"ok"|"degraded"|"failed",created_at:string}]`. Events are ordered by id and separated by attempt. Historical reviews can have an empty event list. Terminal review status remains authoritative if an attempt was interrupted.
- `agent_runs[].scanner_info` is optional for historical unrecorded runs and otherwise `string|null`.
