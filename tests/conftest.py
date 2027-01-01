import os

import pytest

os.environ.setdefault("EMBEDDING_MODEL", "hash")
os.environ.setdefault("RUN_WORKER", "0")
os.environ.setdefault("ADMIN_TOKEN", "test-token")
URL = os.environ.get("TEST_DATABASE_URL")
if URL:
    os.environ["DATABASE_URL"] = URL

from wonderfacts.catalogue import Catalogue  # noqa: E402


@pytest.fixture
async def cat():
    if not URL:
        pytest.skip("set TEST_DATABASE_URL to run catalogue tests")
    if "test" not in URL.rsplit("/", 1)[-1]:
        pytest.exit("TEST_DATABASE_URL must name a test database: its tables are emptied")
    c = await Catalogue.open(URL, 10)
    await c.migrate()
    await c.pool.execute("TRUNCATE topics, aliases, alias_typos, facts, fact_audit, fact_vectors, shelf, seen, "
                         "fact_events, runs RESTART IDENTITY CASCADE")
    yield c
    await c.close()
