import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Make the project importable
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..")))

from reinvention_ai_tools.config import settings
from reinvention_ai_tools.backend.db_operations.database import Base

# Import all models so Base.metadata is populated
from reinvention_ai_tools.backend.data_models import admin  # noqa: F401
from reinvention_ai_tools.backend.data_models import artifact  # noqa: F401
from reinvention_ai_tools.backend.data_models import lineage  # noqa: F401
from reinvention_ai_tools.backend.data_models import tenant  # noqa: F401

config = context.config

# Override sqlalchemy.url from environment / app settings
database_url = settings.DATABASE_URL
# Alembic uses synchronous drivers; replace asyncpg with psycopg2 if needed
if "+asyncpg" in database_url:
    database_url = database_url.replace("+asyncpg", "")
if database_url.startswith("postgresql+asyncpg://"):
    database_url = database_url.replace("postgresql+asyncpg://", "postgresql://")
config.set_main_option("sqlalchemy.url", database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        # First deploy: create missing tables before alter/seed migrations.
        # Idempotent on existing DBs (create_all only adds absent tables).
        # Use an explicit transaction for SQLAlchemy 1.4/2.x portability.
        with connection.begin():
            Base.metadata.create_all(bind=connection)

        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
