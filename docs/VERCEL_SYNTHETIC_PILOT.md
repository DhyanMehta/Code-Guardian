# Protected Vercel Bandit pilot

Use a disposable Hobby project and a dedicated Neon Free database only after
account access, feature enablement, headroom and deployment authorization are
confirmed. Keep the ordinary `app.py` preview on its existing configuration.

## Prepare the protected build

In a clean staging copy of the committed tree, copy `deploy/pilot/app.py`,
`deploy/pilot/pyproject.toml` and `deploy/pilot/requirements.txt` over the three
root files with those names. Retain root `vercel.json` and `.python-version`.
This separates the pilot package, routes and private queue subscribers from the
regular HTTP preview. Use a single pinned preview deployment for publishing and
consuming while qualifying it. No GitHub or browser callback is part of the pilot.

Set `HOSTED_PILOT_ENABLED=1`, a unique operator bearer token of at least
32 characters in `HOSTED_PILOT_TOKEN`, an explicit dedicated pooled URL in
`HOSTED_PILOT_DATABASE_URL`, and an approved immutable snapshot ID in
`HOSTED_PILOT_BANDIT_SNAPSHOT`. Configure Vercel project OIDC in the trusted
controller only. The subscriber shares the pilot project's environment. Keep
GitHub, Groq, Pinecone and main app session secrets out of the pilot project.
The control-plane SDK may use Vercel OIDC. The guest gets an empty explicit
environment and only synthesized source bytes after preflight.

Apply Alembic through the dedicated direct migration URL before running the
pilot. The current head is `45bd197e0f83`. In a clean operator shell, use the
approved environment-variable mechanism to set `ALEMBIC_URL` to the direct
staging connection. Verify the selected Neon project, branch, and database
in the dashboard. With the repository venv active, run
`python -B -m alembic heads`, `python -B -m alembic upgrade head`, and
`python -B -m alembic current`. Do not run the Chroma bootstrap in staging.
The Vercel project only receives the pooled pilot URL. Call authenticated
`GET /pilot/ready` and expect HTTP 200 with both checks `ok`. This endpoint
checks the configured snapshot identifier and the database schema. Snapshot
restore and queue delivery are separate checks. Rollback disables the pilot
first and retains the outbox and evidence for inspection.

## Prepare the scanner snapshot

Build in a fresh Linux guest matching the pilot architecture, without
application secrets or source. Fetch wheels for `deploy/pilot/bandit.txt`
from the public package index using `--only-binary=:all: --require-hashes`.
Install offline into `/opt/codeguardian-bandit/venv` with
`--no-index --find-links <wheelhouse> --require-hashes`. Verify
`/opt/codeguardian-bandit/venv/bin/python -I -m bandit --version` reports
1.8.2. Snapshot only the trusted runtime, record its ID and the lockfile
digest, and keep the executable and dependency tree read-only to the scan user.
The scan session restores this ID with deny-all egress and does not install
anything. Actual snapshot creation and image permissions require hosted proof.

## Drive and recover the pilot

- Send an authenticated `POST /pilot/fixtures/clean` or
  `POST /pilot/fixtures/finding` with a UUID `Idempotency-Key` header.
  The 202 response identifies a committed review and event. There is no
  repository URL, source upload, GitHub intake or GitHub publication.
- Invoke authenticated `POST /pilot/reconcile` after admission and after any
  known interruption. It reclaims expired work, publishes up to two events,
  and retries cleanup of up to two eligible guests. Operator invocations log
  safe review/event IDs or aggregate counts. Never put the bearer in a URL.
- Check authenticated `GET /pilot/status` for the active review count and oldest
  active review timestamp. Investigate a growing count or an old timestamp.
- Invoke authenticated `POST /pilot/reviews/{id}/cancel` to invalidate the
  current execution fence. The runner ends the command at its time limit,
  and the sandbox expires independently. Reconcile again to destroy an
  abandoned named guest. Old results cannot commit after cancellation.
- Verify one result per event and an empty or B101 result as appropriate.
  Inspect the dedicated database for terminal state and validated JSON
  evidence. Confirm malformed output, aborted workers, missing acknowledgments,
  and superseded revisions produce bounded recovery.

The default pilot recovers only when an operator invokes reconciliation.
To qualify unattended recovery, use the separately authorized staging preview.
Replace its root `vercel.json` with `deploy/pilot/vercel.recovery.json` and
set `HOSTED_PILOT_SCHEDULED_RECOVERY=1` only in that preview's environment.
After verifying the private `codeguardian-pilot-recovery` Queue subscription,
enable that Preview schedule for a bounded test window in the Vercel dashboard.
A run publishes to the recovery topic, which invokes the same scoped lease,
redrive, publication and guest-cleanup code as the operator path. Disable the
schedule after verifying and retain the event history. The application flag
also gates the handler after redeploying with the flag disabled.

Vercel Schedules is a separate beta from legacy Cron Jobs. Hobby permits a
15-minute interval with a 15-minute jitter window. One such schedule accounts
for at most 2,976 nominal runs in a 31-day month, before shared account usage
and downstream Queue, Function and database usage. A run can be late or missed.
For a committed row eligible immediately, a healthy tick could be about 30
minutes away before any processing delay. A published row must also pass the
10-minute lost-delivery grace to become eligible for redrive. Measure the actual
interval and outages before accepting any unattended recovery objective.
[Schedule timing](https://vercel.com/docs/schedules/concepts)
[Hobby Schedules quota](https://vercel.com/changelog/vercel-schedules-is-now-in-public-beta)

## Hosted acceptance gates

The pilot caps lifetime admissions at eight rows, publication at four attempts
per generation, generations at three, and scan attempts at two per review.
Start with two admitted fixtures and measure usage. The queue requests 30-minute
retention and the subscriber requests concurrency one and at most three platform
deliveries. The guest requests two vCPUs, 4 GB memory, a 60-second lifetime,
a 20-second scan timeout and a 64 KiB combined stream limit. Verify provider
enforcement and billing before increasing usage. Hobby includes specific
Sandbox and Queue quotas, subject to account eligibility and actual balances.
[Sandbox pricing](https://vercel.com/docs/sandbox/pricing) · [Queue pricing](https://vercel.com/docs/queues/pricing)

Verify guest isolation on the actual Hobby deployment using only synthetic
fixtures. Confirm direct HTTPS transport and DNS are blocked, credential names
are absent, a new guest cannot see prior workspaces, cancellation terminates the
guest, and an unauthenticated request cannot invoke the generated subscriber.
The built-in preflight fails on successful DNS or direct TCP/443 connections,
detected credential environment names, or an unexpected Bandit version. Record
a separate harmless positive network control if needed to distinguish ordinary
network failure from firewall behavior. Sub-VM disk enforcement and restrictions
on the guest user remain separate acceptance gates for repository input. Keep
public review routes disabled until the hosted evidence and release gates pass.

### Evidence to collect in the authorized staging session

1. Record the deployment ID, commit, Free/Hobby/Starter plans and dashboard
   quota headroom. Keep the built-in fixture dataset isolated. The required
   resources are a protected Vercel backend project with Queues and Sandbox,
   one scanner snapshot, a disposable Neon database, the separate Vercel
   frontend project, and one synthetic Pinecone Starter index for Phase 4.
   The Bandit pilot requires no GitHub, Pinecone or Groq credentials.
2. Verify the build selected the locked pilot dependencies and registered the
   `codeguardian-bandit-pilot` subscriber and `bandit-pilot` consumer group.
   Get the generated route from the deployment metadata. An unauthenticated
   invocation must fail without increasing the run count or changing the
   scoped outbox. Verify the operator routes also reject a missing bearer.
3. Admit one clean and one finding fixture. Record the returned IDs and the
   result of `/pilot/reconcile`. Verify the scoped rows reach `completed`,
   the clean fixture has zero findings, and the finding fixture has one
   validated B101 finding. Verify the duplicate admission returns the same
   review and event and that redelivery preserves one committed result.
4. In the disposable database only, exercise lost acknowledgement, expired
   execution, competing deliveries, cancellation and exhausted retry budgets.
   Capture attempt and generation counts, terminal status, and whether a
   stale result was rejected. With the optional schedule active, leave an
   event stranded after committing admission and record the first tick and
   resulting terminal state without calling the operator route. Repeat across
   an interrupted consumer and a lost acknowledgement, then disable the
   schedule. Record whether a named guest was destroyed and whether the queue
   actually retried a failed scheduled delivery. Operator recovery stays
   classified as operator-triggered even when it succeeds.
5. For each fresh guest, record credential absence, DNS and connection denial,
   the pinned scanner version, the requested and enforced CPU/memory/disk
   limits, timeout, and cleanup status. Confirm that success, scanner failure,
   timeout, cancellation and controller exit leave no earlier guest accessible.
   Keep provider-enforced limits separate from application admission/output
   bounds. If a control cannot be exercised safely with the protected staging
   budget, record it as BLOCKED and retain the ban on repository input.
6. Verify direct migrations, transactional pooled connections, idle suspension
   and reconnect, and consistency of review, outbox and standards revisions.
   For Pinecone, use only the three local golden passages and mock-derived
   review fixtures. Select a dense 384-dimensional Euclidean index using the
   verified `all-MiniLM-L6-v2` artifact. Record expected matches, score order,
   version isolation, citation integrity, failed activation, reindexing and
   quota handling. Keep any secret strings and connection details out of the
   evidence. The hosted four-agent pipeline remains gated on these checks.
