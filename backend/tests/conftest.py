import asyncio
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from alembic import command
from app.config import Settings
from app.db import database_engine
from app.main import create_app
from app.seed import seed

ROOT = Path(__file__).resolve().parents[1]


def migrate(engine, revision="head", downgrade=False):
    config = Config(str(ROOT / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        (command.downgrade if downgrade else command.upgrade)(config, revision)


@pytest.fixture
def engine():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for real PostgreSQL integration")
    parsed = make_url(url).set(drivername="postgresql+psycopg")
    assert parsed.database == "running_test", (
        "Refusing any database except running_test"
    )
    schema = "m1t_" + uuid4().hex
    owner = create_engine(parsed, hide_parameters=True)
    with owner.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped = database_engine(
        url,
        connect_args={"options": f"-csearch_path={schema}"},
    )
    migrate(scoped)
    try:
        yield scoped
    finally:
        scoped.dispose()
        with owner.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        owner.dispose()


class Client:
    def __init__(self, app, catalog):
        self.app, self.catalog = app, catalog

    def request(self, method, path, *, token=None, key=None, **kwargs):
        async def send():
            transport = httpx.ASGITransport(app=self.app)
            headers = {}
            if token:
                headers["Authorization"] = "Bearer " + token
            if key:
                headers["Idempotency-Key"] = key
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                return await client.request(
                    method, "/api/v1" + path, headers=headers, **kwargs
                )

        return asyncio.run(send())

    def user(self, name="runner_a"):
        response = self.request("POST", "/auth/mock", json={"mock_subject": name})
        assert response.status_code == 200, response.text
        token = response.json()["access_token"]
        response = self.request(
            "PATCH",
            "/me/profile",
            token=token,
            json={"school_id": self.catalog["school_id"]},
        )
        assert response.status_code == 200, response.text
        return token

    def admin(self):
        response = self.request(
            "POST",
            "/auth/admin",
            json={"username": "demo-school-a", "password": "fixture-password-only"},
        )
        assert response.status_code == 200, response.text
        return response.json()["access_token"]


@pytest.fixture
def api(engine):
    with Session(engine) as db, db.begin():
        catalog = seed(db, "fixture-password-only")
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            auth_mode="mock",
            release_stage="legacy",
            database_url=os.environ["TEST_DATABASE_URL"],
        )
    )
    app.state.engine = engine
    return Client(app, catalog)
