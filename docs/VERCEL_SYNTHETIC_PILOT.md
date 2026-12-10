# Protected Vercel Bandit pilot

Use a disposable Hobby project and a dedicated Neon Free database only after
account access, feature enablement, headroom and deployment authorization are
confirmed. Keep the ordinary `app.py` preview on its existing configuration.

## Prepare the protected build

In a clean staging copy of the committed tree, copy `deploy/pilot/app.py`,
`deploy/pilot/pyproject.toml` and `deploy/pilot/requirements.txt` over the three
root files with those names. Retain root `vercel.json` and `.python-version`.
This separates the pilot package, routes and private queue subscriber from the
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
pilot. It needs head `e2a63d91ca44`. Verify the actual database target before
the migration. Rollback disables the pilot first and retains the outbox and
evidence for inspection. Avoid downgrade after collecting hosted evidence.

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

There is no high-frequency or guaranteed automatic schedule in this build.
Run operator reconciliation after project interruptions and periodically during
an active proof session. The 10-minute lost-delivery grace precedes a new
generation when an operator next reconciles. Hobby cron permits a daily
production schedule with per-hour precision. It does not provide a short
recovery objective for protected preview runs. [Hobby cron limits](https://vercel.com/docs/cron-jobs/usage-and-pricing)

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
