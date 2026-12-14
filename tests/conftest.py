import asyncio

import psycopg
import pytest

from app.config import settings
from app.db import repo


def pytest_asyncio_loop_factories(config, item):
    # psycopg's async mode needs a selector loop; the Windows default (Proactor) fails.
    return {"selector": asyncio.SelectorEventLoop}


@pytest.fixture
async def pool():
    """A pool on the dev database (docker compose). Skips the test if it is not running."""
    try:
        await repo.apply_schema(settings.database_url)
    except psycopg.OperationalError:
        pytest.skip("database not reachable (run `docker compose up -d`)")
    db_pool = await repo.open_pool(settings.database_url)
    yield db_pool
    await db_pool.close()
