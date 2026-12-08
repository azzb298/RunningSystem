import asyncio

import httpx
import psycopg
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app


def request(settings, path):
    async def get():
        transport = httpx.ASGITransport(app=create_app(settings))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            return await client.get(path)

    return asyncio.run(get())


def test_live_is_independent_of_database_and_ready_is_honest():
    config = Settings(_env_file=None, database_url="")
    assert (
        request(config, "/api/v1/health/live").json()["background_recording"] is False
    )
    response = request(config, "/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "unconfigured"


def test_database_failure_does_not_expose_connection_details(monkeypatch):
    def fail(*args, **kwargs):
        raise psycopg.OperationalError("private diagnostic")

    monkeypatch.setattr(psycopg, "connect", fail)
    response = request(
        Settings(_env_file=None, database_url="private-url"), "/api/v1/health/ready"
    )
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "database": "unavailable"}


@pytest.mark.parametrize(
    "auth,llm", [("mock", "mock"), ("mock", "openai-compatible"), ("wechat", "mock")]
)
def test_production_rejects_mock(auth, llm):
    with pytest.raises(ValidationError, match="mock"):
        Settings(
            _env_file=None,
            app_env="production",
            auth_mode=auth,
            llm_provider=llm,
            release_stage="legacy",
        )
