"""Schema migrations (Alembic), used on start-up, by `crm-admin migrate` and by the tests.

Production: run `crm-admin migrate` as a release step (Cloud Run job) and set CRM_AUTO_MIGRATE=false on the
service. Locally the server migrates on start.
"""

from __future__ import annotations

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect


class LegacySchemaError(RuntimeError):
    pass


def alembic_config(url: str | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", "crm_api:migrations")
    if url:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade(engine, revision: str = "head") -> None:
    tables = set(inspect(engine).get_table_names())
    if "tenants" in tables and "alembic_version" not in tables:
        raise LegacySchemaError(
            "this database was created before migrations existed; for local data run `make reset` "
            "(or `crm-admin migrate --stamp-legacy` after a backup if the tables already match)")
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)


def revision(engine, message: str) -> None:
    """Developer helper: autogenerate a migration from the models (see docs/crm/DEVELOPMENT.md)."""
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.revision(cfg, message=message, autogenerate=True)
