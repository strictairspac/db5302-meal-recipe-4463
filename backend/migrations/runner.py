"""Idempotent upgrade steps for existing demo databases.

``MetaData.create_all`` creates missing tables but never alters an existing
one, so a persistent volume from the previous snapshot needs an explicit,
re-runnable step to gain columns introduced after the first release.
"""

from sqlalchemy import text

from src.config.settings import engine


def _column_exists(conn, table, column):
    database = conn.execute(text("SELECT DATABASE()")).scalar_one()
    return conn.execute(
        text("""
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = :db AND table_name = :table AND column_name = :column
        """),
        {"db": database, "table": table, "column": column},
    ).scalar_one() > 0


def upgrade():
    with engine.begin() as conn:
        if not _column_exists(conn, "business_runs", "expansion_id"):
            conn.execute(text(
                "ALTER TABLE business_runs "
                "ADD COLUMN expansion_id INT NULL, "
                "ADD INDEX ix_business_runs_expansion_id (expansion_id)"
            ))
