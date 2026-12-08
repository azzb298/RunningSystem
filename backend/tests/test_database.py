import os
from urllib.parse import urlparse

import psycopg
import pytest

from app.config import Settings
from tests.test_health import request


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="isolated PostgreSQL required"
)
def test_real_postgres_isolation_and_version():
    test_url = os.environ["TEST_DATABASE_URL"]
    dev_url = os.environ["DATABASE_URL"]
    assert urlparse(test_url).path == "/running_test"
    assert urlparse(dev_url).path == "/running_dev"
    with psycopg.connect(test_url) as test, psycopg.connect(dev_url) as dev:
        assert int(test.execute("SHOW server_version_num").fetchone()[0]) // 10000 == 17
        assert test.execute("SELECT current_database()").fetchone()[0] == "running_test"
        assert dev.execute("SELECT current_database()").fetchone()[0] == "running_dev"
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(test_url.rsplit("/", 1)[0] + "/running_dev")
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(dev_url.rsplit("/", 1)[0] + "/running_test")
    response = request(
        Settings(_env_file=None, database_url=dev_url), "/api/v1/health/ready"
    )
    assert response.status_code == 200
    assert response.json()["database"] == "connected"
