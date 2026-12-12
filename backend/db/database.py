"""Database engine / session setup (SQLAlchemy 2.0).

The engine is created lazily so the application and test suite can import this module
without a live PostgreSQL connection. Connections are only opened when a session or the
readiness probe actually uses the engine.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from backend.config import get_settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def is_neon_pooler(url: URL) -> bool:
    """Identify Neon transaction-pooling hosts."""
    hostname = (url.host or "").lower().rstrip(".")
    endpoint, _, domain = hostname.partition(".")
    return endpoint.endswith("-pooler") and domain.endswith(".neon.tech")


def require_session_connection(url: URL) -> None:
    if is_neon_pooler(url):
        raise RuntimeError("Use a direct PostgreSQL endpoint for session locks and migrations.")


def create_application_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        return create_engine(url, pool_pre_ping=True)
    if not is_neon_pooler(url):
        return create_engine(url, pool_pre_ping=True, connect_args={
            "connect_timeout": 10, "options": "-c statement_timeout=30000 -c lock_timeout=10000",
        })

    engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 10})

    @event.listens_for(engine, "begin")
    def set_transaction_limits(connection):
        connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
        connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")

    return engine


def schema_is_current(connection) -> bool:
    """Compare the entire database revision set with the packaged schema head."""
    from pathlib import Path
    from alembic.script import ScriptDirectory

    expected = ScriptDirectory(str(Path(__file__).parent / "migrations")).get_current_head()
    actual = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    return expected is not None and actual == [expected]


def get_engine() -> Engine:
    """Return the process-wide SQLAlchemy engine, creating it on first use."""
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        _engine = create_application_engine(settings.database_url)
        _SessionLocal = sessionmaker(
            bind=_engine, autoflush=False, autocommit=False, future=True
        )
    return _engine


def get_sessionmaker() -> sessionmaker[Session]:
    """Return the configured session factory, initializing the engine if needed."""
    if _SessionLocal is None:
        get_engine()
    assert _SessionLocal is not None  # for type-checkers
    return _SessionLocal


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a database session and closing it afterwards."""
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()
