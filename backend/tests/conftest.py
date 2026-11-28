import os

os.environ.setdefault('DB_DRIVER', 'mysql+pymysql')
os.environ.setdefault('DB_HOST', '127.0.0.1')
os.environ.setdefault('DB_PORT', '17791')
os.environ.setdefault('DB_NAME', 'workflow')
os.environ.setdefault('DB_USER', 'app')
os.environ.setdefault('DB_PASSWORD', 'local-db-demo')
os.environ.setdefault('AUTH_KEY', 'test-key')
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6379/0')
os.environ.setdefault('ARTIFACTS_DIR', '/workspace/.local/artifacts')
os.environ.setdefault('SEED_DEMO', 'false')

import copy

import pytest

from src.config.settings import cache, engine
from src.constants.workflow import Role
from src.models.tables import schema, users
from src.services import domain
from src.services.security import hash_password
from src.utils.time import utc_time


@pytest.fixture(scope='session', autouse=True)
def database():
    schema.drop_all(engine)
    schema.create_all(engine)
    with engine.begin() as conn:
        for role in Role:
            conn.execute(users.insert().values(
                username=role.value, role=role.value,
                password_hash=hash_password('Demo-Walkthrough-2026')))
    yield
    schema.drop_all(engine)
    schema.create_all(engine)


@pytest.fixture(autouse=True)
def clean_rows():
    yield
    with engine.begin() as conn:
        for table in reversed(schema.sorted_tables):
            if table.name == users.name:
                continue
            conn.execute(table.delete())
    cache.flushdb()


@pytest.fixture
def sample():
    return copy.deepcopy(domain.SPEC['sample'])
