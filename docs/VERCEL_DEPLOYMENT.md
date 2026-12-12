# Vercel HTTP preview and free-tier feasibility

The current artifact is an HTTP compatibility preview for a personal,
non-commercial Vercel Hobby pilot. Preview writes are limited to OAuth callback,
installation access refresh and logout. Review intake, GitHub webhook processing,
auto-fix, review settings and standards writes return HTTP 503 in this profile. The local
FastAPI entrypoint and durable worker remain the complete development path.

## Preview deployment

1. Use a clean checkout of the implementation commit as the source. Use a
   separate Hobby preview project for the backend with repository root as its
   Root Directory and the FastAPI preset. Its entrypoint is `app.py` and its
   dependency manifest is the root `requirements.txt`, the hash-locked closure
   generated from `requirements-http.in`. The install command in `vercel.json`
   explicitly selects this file and requires hashes and binary wheels. The root
   `.python-version` selects Python 3.12. Vercel documents Python
   3.12 as the default and a 500 MB standard uncompressed function limit. Confirm
   the selected Python version, package source and build output on the hosted
   preview before sharing it. [FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi) · [Python runtime](https://vercel.com/docs/functions/runtimes/python)
2. Configure a disposable database using the direct/pooled split in
   [Neon setup](NEON_DATABASE_SETUP.md). Set `COOKIE_SECURE=true`,
   `LEGACY_PAT_ENABLED=false` and exact HTTPS `CORS_ALLOWED_ORIGINS`. Provide
   staging values for `SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY`,
   `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET` and `GITHUB_APP_SLUG`.
   Preview readiness checks these OAuth settings. No scanner, Groq or Pinecone credentials
   are needed to start the preview.
3. Check `GET /health/live` and `GET /health/ready`. Preview readiness checks
   the DB migration head and configuration and includes `review_execution: disabled`.
   Confirm a request to each unavailable operation returns 503 before registering
   a live callback or adding any repository.
4. For the second project use a separate clean staging copy and set Root
   Directory to `frontend`. From the activated repository venv, run
   `python -B -m scripts.prepare_vercel_frontend --frontend-dir <staging-copy>/frontend --backend-origin <https-staging-backend.vercel.app>`.
   The generated `vercel.json` sends `/api` requests to the exact HTTP preview
   origin and serves `index.html` for the app's browser routes. Point it at the
   HTTP preview build. The synthetic Bandit pilot has no dashboard API. Keep the
   generated config in the staging copy. Build the Vite project and test reloads
   of `/auth/callback`, `/repos/:owner/:repo`, and `/reviews/:reviewId`. Verify a
   backend 404 remains an API response and genuine site assets still load.
   Confirm an approved staging OAuth callback sets a secure cookie used by
   `/api/auth/me` and that an untrusted Origin cannot invoke a mutation. Hosted
   deployment protection and rewrite compatibility must be proven on the two
   projects. Keep protection credentials in operator or server-only settings.
   [Vercel rewrites](https://vercel.com/docs/routing/rewrites)
5. When authorized, use separate staging GitHub App settings. Callback points to
   the frontend `/auth/callback`, setup to frontend `/auth/install`, and webhook
   later to backend `/webhooks/github`. Keep webhook ingress disabled until the
   bounded durable consumer passes acceptance. A future change to
   `codeguardian.dhyan-mehta.dev` affects proxy and GitHub URLs, not data storage.

## Provider feasibility and release gates

| Component | Documented capability | Acceptance needed |
| --- | --- | --- |
| Vercel Hobby | Personal project plan. Published Fluid Compute limits allow up to 300 s on Hobby. [Plan](https://vercel.com/docs/plans/hobby) | Confirm account quota, both projects and hosted import. |
| Vercel Queues | Beta on all plans. Vercel documents Python publishing, subscribed consumers, an embedded test queue and DB outbox recovery. Queue retention is bounded and at-least-once delivery requires application idempotency. [Queues](https://vercel.com/docs/queues) · [Python guide](https://vercel.com/kb/guide/python-and-vercel-queues) | Confirm account enablement, trigger packaging, quotas and recovery. Use identifiers, durable claims and a fenced result. Never use the hosted preview as a worker. |
| Vercel Sandbox | The platform documents a deny-all egress policy and Hobby limits. [Firewall](https://vercel.com/docs/sandbox/concepts/firewall) · [Quotas](https://vercel.com/docs/sandbox/pricing) | Confirm team entitlement and actual network, storage, credential and quota controls with a benign isolated fixture. |
| Neon | Hosted pool uses transaction pooling. Free plan storage and compute are capped. [Pooler](https://neon.com/docs/connect/connection-pooling) · [Plan](https://neon.com/pricing) | Prove direct migrations, pooled rollback/resume and app readiness on a disposable Neon branch. |
| Pinecone | Database API has project, index and request limits. [Limits](https://docs.pinecone.io/reference/api/database-limits) · [Plans](https://www.pinecone.io/pricing/) | Confirm Starter region, index, namespace and operation limits before creation. Qualify embeddings, tenant/version isolation, missing versions, source citations and recovery from authoritative text. |
| Groq | Model and quotas vary by account and model. [Rate limits](https://console.groq.com/docs/rate-limits) | Confirm privacy opt-in and budget, then run an authorized controlled provider test. |

Verify actual free limits in each account before provisioning. For rollback, restore
the last qualified artifact and configuration on the preview project. This slice
adds no schema revision. If a later rollout writes new data, retain queue and
delivery identities and rehearse restore on an isolated environment before
switching database or vector versions.

## Regenerate and verify the HTTP dependency lock

From the repository root with `backend/venv` active, use uv 0.13.5 to
resolve the Python 3.12 Linux x86-64 dependency closure.

```sh
uv pip compile requirements-http.in --python-version 3.12 \
  --python-platform x86_64-manylinux_2_28 --only-binary :all: \
  --generate-hashes --no-header --output-file requirements.txt
```

The HTTP CI job downloads only hash-checked wheels, installs them in a second
clean environment with the index disabled, runs `pip check` and exercises the
actual ASGI entry point with synthetic OAuth and an in-memory test database.
Record the selected Python interpreter, install command and function bundle
from the first authorized Vercel build. The local wheel and dependency sizes
measure inputs to that build.
