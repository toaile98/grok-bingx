import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from hedge_fund.database.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# DATABASE_URL (SQLite only for the MVP) overrides alembic.ini.
_url = os.environ.get("DATABASE_URL")
if _url:
    config.set_main_option("sqlalchemy.url", _url)
if not str(config.get_main_option("sqlalchemy.url")).startswith("sqlite"):
    raise RuntimeError("MVP supports SQLite only (plan section 9)")

target_metadata = Base.metadata

_CONFIGURE_KWARGS = {
    "target_metadata": target_metadata,
    "user_module_prefix": "hedge_fund.database.types.",
    "render_as_batch": True,  # SQLite-friendly ALTERs
}


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **_CONFIGURE_KWARGS,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, **_CONFIGURE_KWARGS)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
