from datetime import datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app import daily_fortune as fortune_module
from app.models import utcnow
from tests.test_personal_settlement import plan

WEATHER = "https://gateway.example.test/weather"
AIR = "https://gateway.example.test/air"


def core(api, **overrides):
    api.app.state.settings.release_stage = "core"
    for name, value in overrides.items():
        setattr(api.app.state.settings, name, value)
    return api.app.state.settings


def get(api, token, **params):
    return api.request("GET", "/me/daily-fortune", token=token, params=params)


class Gateway:
    """Stub transport recording every outbound call."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def handler(self, request):
        self.calls.append(request)
        route = self.routes.get(str(request.url.copy_with(query=None)))
        if route is None:
            return httpx.Response(404, json={"error": "missing"})
        return route(request)

    def install(self, monkeypatch):
        original = httpx.Client

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(self.handler)
            return original(*args, **kwargs)

        monkeypatch.setattr(fortune_module.httpx, "Client", factory)


def feed_body(text="晴，12℃", offset_hours=0):
    now = utcnow()
    observed = now + timedelta(hours=offset_hours)
    return {
        "text": text,
        "source": "中国天气网",
        "observed_at": observed.isoformat(),
        "expires_at": (observed + timedelta(hours=2)).isoformat(),
    }


def test_requires_authentication(api):
    core(api)
    response = api.request("GET", "/me/daily-fortune")
    assert response.status_code == 401


def test_blocked_outside_core(api):
    api.app.state.settings.release_stage = "free_run"
    token = api.user()
    response = get(api, token, venue_id=api.catalog["venue_id"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MODULE_NOT_ENABLED"
    api.app.state.settings.release_stage = "legacy"
    assert get(api, token, venue_id=api.catalog["venue_id"]).status_code == 409


def test_capabilities_flags(api):
    settings = api.app.state.settings
    for stage, expected in (
        ("free_run", False),
        ("core", True),
        ("legacy", False),
    ):
        settings.release_stage = stage
        response = api.request("GET", "/capabilities")
        features = response.json()["features"]
        assert features["daily_fortune"] is expected
        assert features["fortune"] == (stage == "legacy")


def test_unconfigured_sources_never_call_gateway(api, monkeypatch):
    core(api)
    token = api.user()
    gateway = Gateway()
    gateway.install(monkeypatch)
    response = get(api, token, venue_id=api.catalog["venue_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["weather"]["status"] == "unavailable"
    assert body["air_quality"]["status"] == "unavailable"
    assert body["weather"]["text"] is None
    assert gateway.calls == []


def test_unselected_venue_is_not_invented(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER, daily_fortune_air_quality_url=AIR)
    token = api.user()
    gateway = Gateway()
    gateway.install(monkeypatch)
    body = get(api, token).json()
    assert body["venue"]["status"] == "unselected"
    assert body["venue"]["name"] is None
    assert body["weather"]["status"] == "unavailable"
    assert gateway.calls == []


def test_unknown_venue_is_unavailable(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()
    gateway = Gateway()
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=str(uuid4())).json()
    assert body["venue"]["status"] == "unavailable"
    assert gateway.calls == []


def test_successful_independent_feeds(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER, daily_fortune_air_quality_url=AIR)
    token = api.user()
    plan(api, token, utcnow())
    gateway = Gateway(
        {
            WEATHER: lambda request: httpx.Response(200, json=feed_body()),
            AIR: lambda request: httpx.Response(200, json=feed_body("良，AQI 42")),
        }
    )
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "available"
    assert body["weather"]["text"] == "晴，12℃"
    assert body["air_quality"]["status"] == "available"
    assert body["venue"]["status"] == "available"
    assert body["venue"]["name"]
    assert body["goals"]["items"]
    assert body["advice"]["status"] == "available"
    assert body["business_date"]
    assert set(body) == {
        "business_date",
        "as_of",
        "weather",
        "air_quality",
        "goals",
        "venue",
        "advice",
    }
    # Only venue_id is forwarded; no credentials or private identity.
    for call in gateway.calls:
        assert call.url.params["venue_id"] == api.catalog["venue_id"]
        assert set(call.url.params) == {"venue_id"}
        assert "authorization" not in {k.lower() for k in call.headers}


def test_feeds_fail_independently(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER, daily_fortune_air_quality_url=AIR)
    token = api.user()
    gateway = Gateway(
        {
            WEATHER: lambda request: httpx.Response(200, json=feed_body()),
            AIR: lambda request: httpx.Response(500, json={"error": "boom"}),
        }
    )
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "available"
    assert body["air_quality"]["status"] == "unavailable"
    assert "boom" not in str(body)


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "", "source": "s", "observed_at": "x", "expires_at": "y"},
        {"text": "x" * 301, "source": "s", "observed_at": "x", "expires_at": "y"},
        {"text": "ok", "source": "", "observed_at": None, "expires_at": None},
        {
            "text": "ok",
            "source": "s",
            "observed_at": "not-a-date",
            "expires_at": "not-a-date",
        },
    ],
)
def test_malformed_feed_is_unavailable(api, monkeypatch, payload):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()
    gateway = Gateway({WEATHER: lambda request: httpx.Response(200, json=payload)})
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"
    assert body["weather"]["text"] is None


def test_naive_and_future_observations_rejected(api, monkeypatch):
    core(
        api,
        daily_fortune_weather_url=WEATHER,
        daily_fortune_air_quality_url=AIR,
    )
    token = api.user()
    naive = datetime(2024, 1, 1, 8, 0).isoformat()
    gateway = Gateway(
        {
            WEATHER: lambda request: httpx.Response(
                200,
                json={
                    "text": "晴",
                    "source": "中国天气网",
                    "observed_at": naive,
                    "expires_at": datetime(2024, 1, 2, 8, 0).isoformat(),
                },
            ),
            AIR: lambda request: httpx.Response(200, json=feed_body(offset_hours=4)),
        }
    )
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"
    assert body["air_quality"]["status"] == "unavailable"


def test_expired_feed_reports_expired_without_text(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()
    observed = utcnow() - timedelta(hours=5)
    payload = {
        "text": "晴",
        "source": "中国天气网",
        "observed_at": observed.isoformat(),
        "expires_at": (observed + timedelta(hours=1)).isoformat(),
    }
    gateway = Gateway({WEATHER: lambda request: httpx.Response(200, json=payload)})
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "expired"
    assert body["weather"]["text"] is None


def test_expiry_not_after_observation_is_rejected(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()
    observed = utcnow() - timedelta(hours=1)
    payload = {
        "text": "晴",
        "source": "中国天气网",
        "observed_at": observed.isoformat(),
        "expires_at": observed.isoformat(),
    }
    gateway = Gateway({WEATHER: lambda request: httpx.Response(200, json=payload)})
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"


@pytest.mark.parametrize(
    "url",
    [
        "http://gateway.example.test/weather",
        "https://user:pass@gateway.example.test/weather",
        "https://",
        "not-a-url",
    ],
)
def test_bad_gateway_url_is_not_called(api, monkeypatch, url):
    core(api, daily_fortune_weather_url=url)
    token = api.user()
    gateway = Gateway()
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"
    assert gateway.calls == []


def test_timeout_is_unavailable(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()

    def boom(request):
        raise httpx.ConnectTimeout("timeout", request=request)

    gateway = Gateway({WEATHER: boom})
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"


def test_redirect_is_not_followed(api, monkeypatch):
    core(api, daily_fortune_weather_url=WEATHER)
    token = api.user()
    gateway = Gateway(
        {
            WEATHER: lambda request: httpx.Response(
                302, headers={"Location": "https://evil.example.test/x"}
            )
        }
    )
    gateway.install(monkeypatch)
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["weather"]["status"] == "unavailable"
    assert len(gateway.calls) == 1


def test_goals_are_owner_scoped(api):
    core(api)
    owner = api.user("runner_a")
    other = api.user("runner_b")
    plan(api, owner, utcnow())
    mine = get(api, owner, venue_id=api.catalog["venue_id"]).json()
    theirs = get(api, other, venue_id=api.catalog["venue_id"]).json()
    assert mine["goals"]["items"]
    assert theirs["goals"]["items"] == []
    assert theirs["goals"]["status"] == "unavailable"


def test_closed_venue_advice_suggests_change(api):
    core(api)
    token = api.user()
    with Session(api.app.state.engine) as db:
        from app.models import Venue

        venue = db.get(Venue, api.catalog["venue_id"])
        venue.opening_status = "closed"
        db.commit()
    body = get(api, token, venue_id=api.catalog["venue_id"]).json()
    assert body["venue"]["opening_status"] == "closed"
    assert "更换场地" in body["advice"]["text"]
