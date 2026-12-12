# Protected Vercel Bandit pilot

Use a disposable Hobby project and a dedicated Neon Free database only after
account access, feature enablement, headroom and deployment authorization are
confirmed and the release-history secret gate passes. Keep the ordinary
`app.py` preview on its existing configuration.

## Initial execution budget

Use a fresh disposable database and one pinned Preview deployment. Admit one
operation for each built-in fixture. Replay the original key to recover a lost
admission response. A fresh key cannot reopen an admitted fixture. Each fixture
has one nonrefundable execution reservation shared by all subscribers. A
timeout, cancellation, or ambiguous create consumes any committed reservation.
Reconciliation can republish unclaimed work and clean up guests. It terminates
expired spent attempts without granting another scan.

The pinned SDK transport forwards at most one create request per reservation.
Verify the actual guest inventory and lifecycle on Vercel before reporting a
physical guest count. Count one short-lived builder separately from the two scan
reservations. Stop on uncertain creation, failed isolation or an unexplained
guest. Retain redacted review, event, guest and usage evidence. Keep scheduled
recovery disabled and obtain a separate environment and budget for failure
drills that require additional executions. CG-HIST-01 and CG-HIST-02 remain
unresolved. This runbook records no hosted qualification.

Protected status includes `execution_budget`, `reserved`, `remaining`,
`completed`, `failed`, `terminal_spent`, `pending_guest_cleanup`,
`creation_unconfirmed` and `executable_remaining`. `remaining` counts unspent
reservations. `executable_remaining` counts fixtures still eligible to run.
A pre-claim cancellation leaves its reservation unspent and closes the fixture.
`creation_unconfirmed` counts tracked guest operations without
accepted evidence and includes in-flight work. Check provider inventory to
determine which guests actually existed.

## Prepare the protected build

In a clean staging copy of the committed tree, copy `deploy/pilot/app.py`,
`deploy/pilot/pyproject.toml` and `deploy/pilot/requirements.txt` over the three
root files with those names. Retain root `vercel.json` and `.python-version`.
This separates the pilot package, routes and private queue subscribers from the
regular HTTP preview. Use a single pinned preview deployment for publishing and
consuming while qualifying it. No GitHub or browser callback is part of the pilot.

In the dedicated API project, select FastAPI, the repository root and Vercel
Authentication deployment protection. Enable system environment variables and
use the Preview environment only. Both operator and Queue handlers require
`VERCEL=1`, `VERCEL_ENV=preview` and `VERCEL_TARGET_ENV=preview` from Vercel.
Configure the following in Preview scope through the provider dashboard.

| Variable | Purpose |
| --- | --- |
| `HOSTED_PILOT_ENABLED` | Set to `1` only on the protected preview. |
| `HOSTED_PILOT_TOKEN` | Separate random operator bearer, at least 32 characters. |
| `HOSTED_PILOT_DATABASE_URL` | Dedicated Neon pooled staging URL with TLS. |
| `HOSTED_PILOT_BANDIT_SNAPSHOT` | Approved immutable scanner snapshot ID. |
| `HOSTED_PILOT_SCHEDULED_RECOVERY` | Leave unset for the initial proof. Set to `1` only for an authorized recovery window. |
| `VERCEL_OIDC_TOKEN` | Platform-managed controller identity for Queue and Sandbox. Enable OIDC for this project. |

The direct `ALEMBIC_URL` stays in the operator shell. Keep GitHub, Groq,
Pinecone, and main app session secrets out of the pilot project. The guest
gets an empty explicit environment and only fixture bytes after preflight.

Apply Alembic through the dedicated direct migration URL before running the
pilot. Use the exact packaged head of the authorized deployment artifact. The
manual idempotency follow-up adds `78bb627b97e4` after `45bd197e0f83`. In a clean operator shell, use the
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

From the authorized operator shell, set `CG_VERCEL_SCOPE`,
`CG_VERCEL_PROJECT`, and a unique `CG_BUILDER` name for the disposable project.
Use the approved CLI authentication. Only the builder needs access to the
public package hosts. Copy only the Bandit lock into it.

```sh
sandbox create --scope "$CG_VERCEL_SCOPE" --project "$CG_VERCEL_PROJECT" \
  --name "$CG_BUILDER" --image vercel/sandbox/python --architecture amd64 --timeout 5m \
  --allowed-domain pypi.org --allowed-domain files.pythonhosted.org
sandbox copy --scope "$CG_VERCEL_SCOPE" --project "$CG_VERCEL_PROJECT" \
  deploy/pilot/bandit.txt "$CG_BUILDER:/vercel/bandit.txt"
sandbox exec --scope "$CG_VERCEL_SCOPE" --project "$CG_VERCEL_PROJECT" \
  --interactive --tty --workdir /vercel "$CG_BUILDER" -- bash
```

In the builder, use the guest's Python and a scratch wheelhouse.

```sh
python3 -m pip download --only-binary=:all: --require-hashes -r bandit.txt -d /tmp/bandit-wheels
sudo python3 -m venv /opt/codeguardian-bandit/venv
sudo /opt/codeguardian-bandit/venv/bin/python -m pip install --no-index \
  --find-links /tmp/bandit-wheels --only-binary=:all: --require-hashes -r bandit.txt
sudo chmod -R go-w /opt/codeguardian-bandit/venv
/opt/codeguardian-bandit/venv/bin/python -I -m bandit --version
sha256sum bandit.txt
rm -r /tmp/bandit-wheels
exit
```

After the checks pass, create the snapshot and capture its ID from the CLI
confirmation for `HOSTED_PILOT_BANDIT_SNAPSHOT`.

```sh
sandbox snapshot --scope "$CG_VERCEL_SCOPE" --project "$CG_VERCEL_PROJECT" \
  "$CG_BUILDER" --stop --expiration 1d
```

[Sandbox CLI reference](https://vercel.com/docs/sandbox/sdk/cli)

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
  active review timestamp. `queue_rate_limited` counts current generations with
  a recorded Queue HTTP 429. Stop the proof on a nonzero count and check quota.
  Schedule exhaustion can prevent any invocation, so inspect the Schedules
  dashboard for `feature_blocked` or skipped runs.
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
its `pyproject.toml` with `deploy/pilot/pyproject.recovery.toml`. Then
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

The initial proof allows at most two lifetime operations, one per fixture.
Each has one nonrefundable execution reservation. A fresh request key cannot
reset it, and reconciliation cannot replace a spent execution. Allow one
separate builder guest. Additional failure-injection scans require separate
authorization. The generic dispatcher permits up to four publication attempts
per generation and three generations. Those limits govern message recovery,
not the initial pilot's execution budget. The queue requests 30-minute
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

1. Record the deployment ID, commit, Vercel Hobby and Neon Free entitlements
   and dashboard quota headroom. The first proof uses one protected Vercel
   API project and Preview deployment, one disposable Neon database or branch,
   one Bandit topic and consumer group, one build snapshot and two guest scans.
   The frontend and [Pinecone acceptance](PINECONE_SYNTHETIC_ACCEPTANCE.md)
   are separate. The initial proof has no Schedule runs and no GitHub,
   Pinecone, or Groq calls.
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
4. Qualify failure injection and scheduled recovery in separately authorized
   disposable environments. Record attempt and generation counts, terminal
   state, rejection of stale results, and guest cleanup. For scheduled
   recovery, measure the first tick and record any retry, then disable the
   schedule. Label operator-triggered recovery separately.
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

### Run the minimal two-fixture proof

After authorization, install the pinned preview using `vercel deploy` from the
prepared copy linked to the dedicated project. Leave Git integration and the
recovery overlay off for this proof. Use the exact protected deployment URL as
`CG_PILOT_URL`. Inject the bearer and, if approved for operator automation, the
separate Vercel protection header secret into a private shell. Do not enable
command tracing or print headers. Use the protected browser session if the
account has no approved automation access.

```powershell
$pilotHeaders = @{ Authorization = "Bearer $env:HOSTED_PILOT_TOKEN" }
if ($env:CG_VERCEL_PROTECTION_BYPASS) {
    $pilotHeaders['x-vercel-protection-bypass'] = $env:CG_VERCEL_PROTECTION_BYPASS
}
$origin = $env:CG_PILOT_URL.TrimEnd('/')
Invoke-RestMethod "$origin/pilot/ready" -Headers $pilotHeaders
function Invoke-PilotFixtureAdmission([string]$Fixture) {
    $requestHeaders = $pilotHeaders.Clone()
    $requestHeaders['Idempotency-Key'] = [guid]::NewGuid().ToString()
    $request = @{ Uri = "$origin/pilot/fixtures/$Fixture"; Headers = $requestHeaders; Method = 'Post' }
    $admission = Invoke-RestMethod @request
    $repeat = Invoke-RestMethod @request
    if ($repeat.review_id -ne $admission.review_id -or $repeat.event_id -ne $admission.event_id) {
        throw 'Fixture admission lost idempotency.'
    }
    return $admission
}
$clean = Invoke-PilotFixtureAdmission 'clean'
Invoke-RestMethod "$origin/pilot/reconcile" -Method Post -Headers $pilotHeaders
Invoke-RestMethod "$origin/pilot/status" -Headers $pilotHeaders
```

Wait for clean delivery and validate its persisted evidence with the query
below. Require one completed review with attempt 1 and zero findings. Compare
the event-derived guest identity with the Sandbox inventory and confirm the
guest is gone. Require `reserved=1`, `remaining=1`,
`executable_remaining=1`, and zero active reviews, pending cleanup, uncertain
creations and Queue rate-limit failures. Stop on any discrepancy, timeout or
uncertain creation. The finding operation has not yet been admitted.

Only after that operator gate passes, issue the following separate commands.
This is an operator gate. The application permits either fixture to be
admitted first.

```powershell
$finding = Invoke-PilotFixtureAdmission 'finding'
Invoke-RestMethod "$origin/pilot/reconcile" -Method Post -Headers $pilotHeaders
Invoke-RestMethod "$origin/pilot/status" -Headers $pilotHeaders
```

Verify exactly one persisted B101 finding, guest identity and cleanup, two
spent reservations, zero executable capacity and zero unresolved guest
operations. Check the event and guest inventory for any extra create request
or guest and record usage before closing the proof.

Use the Neon SQL editor on that staging branch. Run this read-only query for
the two returned review IDs and retain only redacted operational metadata.

```sql
SELECT r.id, r.pr_number, r.status, r.attempt, r.dispatch_generation,
       r.delivery_status IS NULL AS no_github_delivery,
       r.hosted_evidence::jsonb ->> 'status' AS coverage,
       r.hosted_evidence::jsonb ->> 'scanner_version' AS scanner_version,
       jsonb_array_length(r.hosted_evidence::jsonb -> 'findings') AS finding_count,
       r.hosted_evidence::jsonb #>> '{findings,0,rule_id}' AS first_rule,
       o.sandbox_name IS NULL AS no_pending_guest_cleanup
FROM reviews r JOIN review_outbox o
  ON o.review_id = r.id AND o.generation = r.dispatch_generation
WHERE r.executor = 'hosted' AND r.installation_id = 2147000000 AND r.repo_id = 2147000001
ORDER BY r.id;
```

Both rows should complete at attempt 1 and generation 1 with Bandit 1.8.2.
Expect zero findings for case 1 and exactly one `B101` for case 2. Reconcile
again and verify no further publication. Allow at most two scans in the
initial proof. At requested limits they use up to 4 vCPU-minutes and 8 GB-minutes
of Sandbox capacity, plus the builder guest, snapshot storage, function calls,
Queue operations and Neon compute. Check the dashboard before further drills.
Stop the run on the first unexpected guest, quota or authentication failure,
missing isolation evidence, or risk of going over the free budget.

For separately authorized failure drills in a fresh disposable environment with its own budget, first
cancel a newly admitted fixture and then reconcile. An already active scan may
run until its enforced time limit, but its result must be fenced out. Verify
named guest disappearance after success, timeout and cancellation. Record any
provider interruption or Queue replay from the same pinned Preview deployment.
If no safe provider-supported interruption or replay control is available,
record that case as BLOCKED. Simulated expiry in a disposable database can
exercise application reconciliation and does not prove controller interruption.

Disable the optional schedule first on rollback, remove Preview pilot settings
or roll back to the HTTP-only artifact, and revoke the temporary operator and
automation access. Let Queue retention expire or clear the disposable topic
through the approved account controls. Confirm no named guests remain. Export
sanitized evidence, then delete the disposable snapshot, deployment or project,
and Neon branch through their authorized dashboards. Do not downgrade Alembic
or delete evidence from a shared database as a rollback step.
