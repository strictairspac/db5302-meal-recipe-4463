from sqlalchemy import inspect, text

from src.config.settings import engine
from migrations.runner import upgrade
from src.models.tables import schema


def test_upgrade_is_idempotent_on_current_schema():
    schema.create_all(engine)
    upgrade()
    upgrade()
    inspector = inspect(engine)
    columns = {column['name'] for column in inspector.get_columns('business_runs')}
    assert 'expansion_id' in columns
    assert 'recipe_expansions' in inspector.get_table_names()


def test_upgrade_adds_column_to_legacy_table():
    inspector = inspect(engine)
    fks = [fk for fk in inspector.get_foreign_keys('business_runs')
           if fk['constrained_columns'] == ['expansion_id']]
    with engine.begin() as conn:
        for fk in fks:
            conn.execute(text(
                f"ALTER TABLE business_runs DROP FOREIGN KEY `{fk['name']}`"))
        conn.execute(text("ALTER TABLE business_runs DROP INDEX ix_business_runs_expansion_id"))
        conn.execute(text("ALTER TABLE business_runs DROP COLUMN expansion_id"))
        conn.execute(text("DROP TABLE recipe_expansions"))

    schema.create_all(engine)
    upgrade()
    inspector = inspect(engine)
    columns = {column['name'] for column in inspector.get_columns('business_runs')}
    assert 'expansion_id' in columns
    assert 'recipe_expansions' in inspector.get_table_names()
