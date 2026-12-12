# Neon connection profiles

Use a disposable then a separate staging database on the Free plan when account
access is authorized. Verify quota and region at setup. Use TLS and the exact
connection parameters from Neon. Keep credentials out of source and logs.

| Setting | Connection |
| --- | --- |
| `DATABASE_URL` | Pooled Neon URL for the hosted FastAPI application. The app uses SQLAlchemy `NullPool` for Neon pooler hostnames and sets timeouts with `SET LOCAL` per transaction. |
| `HOSTED_PILOT_DATABASE_URL` | Restricted pooled connection for the synthetic pilot only. Use a runtime role without schema administration privileges. |
| `DATABASE_URL_UNPOOLED` | Direct Neon URL for Alembic. Run migrations from a trusted operator or migration execution context. |
| `ALEMBIC_URL` | Explicit override takes precedence over both settings. |

The existing local worker and auto-fix use session advisory locks and require
a direct `DATABASE_URL`. Their lock entry points reject recognized Neon pooler
hostnames. If you put a proxy or custom hostname in front of PostgreSQL, verify
it preserves sessions before configuring the local worker. The FastAPI preview
uses neither session locks nor a long-running worker.

Verify the exact project, branch, database and role before migration. Set
`ALEMBIC_URL` to the direct TLS connection in the operator environment only.
Keep the direct migration credentials out of the application deployment.
CG-M1 packages one head, `78bb627b97e4`. Confirm the approved artifact with
`python -B -m alembic heads`.

On a freshly authorized disposable database only, activate `backend/venv` and run
`python -B -m alembic upgrade head`, followed by `python -B -m alembic current`.
Use `upgrade head` directly for Neon. The local bootstrap command also initializes
embedded Chroma, which belongs to local development. Verify one schema head and
run the health checks. Exercise rollback, disconnect/reconnect, idle resume and
concurrent review creation before attaching the staging frontend. Local PG test
results cannot establish Neon’s network or idle-resume behavior.
