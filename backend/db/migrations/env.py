"""Alembic migration environment for CodeGuardian AI.

The database URL is resolved at runtime from the application settings
(``DATABASE_URL`` env / ``.env``) rather than being hardcoded in ``alembic.ini``.
An offline SQLite fallback (``ALEMBIC_URL``) can be supplied to generate/render
migrations without a live PostgreSQL server.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

from alembic import context

# Import the application's models so their metadata is available for autogenerate.
from backend.config import get_settings
from backend.db.database import require_session_connection
from backend.db.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_url() -> str:
    """Resolve the database URL.

    Priority: explicit ``ALEMBIC_URL`` override, then the direct endpoint, then
    the ordinary local database URL.
    """
    settings = get_settings()
    return os.getenv("ALEMBIC_URL") or settings.database_url_unpooled or settings.database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL, no DBAPI connection)."""
    context.configure(
        url=_get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (connect via an Engine)."""
    supplied = config.attributes.get("connection")
    if supplied is not None:
        require_session_connection(supplied.engine.url)
        context.configure(connection=supplied, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    url = make_url(_get_url())
    require_session_connection(url)
    connectable = create_engine(url, poolclass=pool.NullPool)
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
