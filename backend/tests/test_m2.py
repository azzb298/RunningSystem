import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app import assistant, assistant_service
from app.assistant_service import call_provider
from app.config import Settings
from app.models import (
    AnalysisJob,
    AssistantAdvice,
    FortuneDraw,
    ModelUsage,
    RunReview,
    RunSession,
    TaskCredit,
    Venue,
    utcnow,
)
from app.worker import process_one
from tests.test_m1_api import begin, finish, points_body, upload

CTX = {
    "choices": [{"id": "safe", "headline": "固定事实"}],
    "facts": {"known": "来自数据库"},
}


def provider_settings(**kw):
    return Settings(
        _env_file=None,
        release_stage="legacy",
        llm_provider="openai-compatible",
        llm_api_base="https://provider.test/v1",
        llm_api_key="fixture-only",
        llm_model="fixture-model",
        **kw,
    )


def reply(value, **kw):
    return httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(value)}}], **kw}
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        {"choice_id": "unknown", "reason_codes": []},
        {"choice_id": "safe", "reason_codes": ["invented"]},
        {"choice_id": "safe", "reason_codes": [], "grade": "passed"},
    ],
)
def test_provider_rejects_hallucinated_ids_evidence_and_extra_fields(value):
    result = call_provider(
        provider_settings(), CTX, httpx.MockTransport(lambda _: reply(value))
    )
    assert result[0] is None and result[1] == "invalid_output" and result[2] == 1


def test_provider_accepts_only_grounded_choice_and_caps_output():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply(
            {"choice_id": "safe", "reason_codes": ["known"]}, usage={"total_tokens": 27}
        )

    result = call_provider(provider_settings(), CTX, httpx.MockTransport(handler))
    assert result[1:] == ("ok", 1, 27)
    assert (
        seen[0]["max_tokens"] == 256
        and seen[0]["response_format"]["type"] == "json_object"
    )
    assert (
        call_provider(
            provider_settings(),
            CTX,
            httpx.MockTransport(lambda _: httpx.Response(200, content=b"x" * 70000)),
        )[1]
        == "invalid_output"
    )


def test_provider_retries_connection_only_and_has_whole_deadline():
    attempts = []

    def handler(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("connection not sent", request=request)
        return reply({"choice_id": "safe", "reason_codes": []})

    assert call_provider(provider_settings(), CTX, httpx.MockTransport(handler))[2] == 2
    attempts.clear()

    def timeout(request):
        attempts.append(1)
        raise httpx.ReadTimeout("ambiguous delivery", request=request)

    assert call_provider(provider_settings(), CTX, httpx.MockTransport(timeout))[
        1:
    ] == ("timeout", 1, 0)
    assert len(attempts) == 1

    async def slow(_):
        await asyncio.sleep(0.1)
        return reply({"choice_id": "safe", "reason_codes": []})

    assert (
        call_provider(
            provider_settings(llm_timeout_seconds=0.01), CTX, httpx.MockTransport(slow)
        )[1]
        == "timeout"
    )


def test_prerun_cache_budget_filter_and_profile_invalidation(api, engine, monkeypatch):
    token = api.user()
    now = datetime(2026, 11, 26, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(assistant, "utcnow", lambda: now)
    monkeypatch.setattr(assistant_service, "utcnow", lambda: now)
    body = {"mode": "free", "venue_id": api.catalog["venue_id"]}
    a = api.request("POST", "/assistant/pre-run", token=token, json=body)
    assert a.status_code == 200, a.text
    a = a.json()
    assert a["is_mock"] and a["recommendation"]["venue_id"] == api.catalog["venue_id"]
    assert any("暂无已保存历史" in r for r in a["reasons"])
    assert api.request("POST", "/assistant/pre-run", token=token, json=body).json() == a
    assert api.request("GET", "/assistant/usage", token=token).json()["calls"] == 1
    api.request(
        "POST", "/me/profile:update", token=token, json={"experience": "beginner"}
    )
    b = api.request("POST", "/assistant/pre-run", token=token, json=body).json()
    assert b["input_hash"] != a["input_hash"]
    with Session(engine) as db, db.begin():
        db.get(Venue, UUID(api.catalog["venue_id"])).opening_status = "closed"
    c = api.request("POST", "/assistant/pre-run", token=token, json=body).json()
    assert c["recommendation"]["venue_id"] is None
    assert c["input_hash"] != b["input_hash"]
    api.app.state.settings.llm_daily_calls = 0
    d = api.request(
        "POST",
        "/assistant/pre-run",
        token=token,
        json={**body, "self_assessment": "unwell"},
    ).json()
    assert d["status"] == "budget_exhausted" and d["source"] == "template"
    assert d["recommendation"]["id"] == "rest"
    now += timedelta(seconds=31)
    e = api.request("POST", "/assistant/pre-run", token=token, json=body).json()
    assert e["input_hash"] != c["input_hash"]


def completed(api, token, campus=False):
    start = utcnow() - timedelta(seconds=40)
    extra = (
        {
            "venue_id": api.catalog["venue_id"],
            "plan_version_id": api.catalog["plan_version_id"],
        }
        if campus
        else {}
    )
    run, _ = begin(
        api, token, mode="campus" if campus else "free", start=start, **extra
    )
    upload(api, token, run, points_body(start))
    result = finish(api, token, run, start + timedelta(seconds=40))
    assert result.status_code == 200, result.text
    return result.json()["run"]


def test_postrun_worker_cache_feedback_version_and_ownership(api, engine):
    token, other = api.user(), api.user("other")
    run = completed(api, token)
    path = "/runs/" + run["id"] + "/analysis"
    a = api.request("POST", path, token=token)
    assert a.status_code == 202, a.text
    assert a.json()["state"] == "pending"
    assert api.request("POST", path, token=token).json()["job_id"] == a.json()["job_id"]
    assert api.request("GET", path, token=other).status_code == 404
    assert process_one(engine, api.app.state.settings)
    b = api.request("GET", path, token=token).json()
    assert b["state"] == "ready" and b["result"]["source"] == "mock"
    assert "心率" in b["result"]["evidence"]["missing_data"]
    assert not process_one(engine, api.app.state.settings)
    assert api.request("POST", path, token=token).json()["job_id"] == a.json()["job_id"]
    feedback = "/runs/" + run["id"] + "/feedback"
    api.request("POST", feedback, token=token, json={"feeling": "hard"})
    assert api.request("GET", path, token=token).json()["state"] == "not_requested"
    c = api.request("POST", path, token=token).json()
    assert c["input_hash"] != a.json()["input_hash"]
    api.request("POST", feedback, token=token, json={"feeling": "hard"})
    assert api.request("POST", path, token=token).json()["job_id"] == c["job_id"]
    assert process_one(engine, api.app.state.settings)
    assert api.request("GET", "/assistant/usage", token=token).json()["calls"] == 2


def test_worker_restart_recovers_pending_and_does_not_rebill_uncertain_call(
    api, engine, monkeypatch
):
    token = api.user()
    run = completed(api, token)
    path = "/runs/" + run["id"] + "/analysis"
    job = api.request("POST", path, token=token).json()
    # Simulate a crash after reservation commit, before settling an upstream request.
    with Session(engine) as db, db.begin():
        j = db.get(AnalysisJob, UUID(job["job_id"]))
        advice = db.get(AssistantAdvice, j.advice_id)
        advice.state, advice.lease_until = "processing", utcnow() - timedelta(seconds=1)
        j.state, j.lease_until = "processing", utcnow() - timedelta(seconds=1)
        db.add(
            ModelUsage(
                advice_id=advice.id,
                user_id=advice.user_id,
                business_date=utcnow().astimezone(assistant.SHANGHAI).date(),
                provider="openai-compatible",
                reserved_tokens=1000,
            )
        )
    monkeypatch.setattr(
        assistant_service, "call_provider", lambda *_: pytest.fail("must not re-bill")
    )
    assert process_one(engine, provider_settings())
    result = api.request("GET", path, token=token).json()
    assert result["state"] == "ready" and result["result"]["status"] == "interrupted"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ModelUsage)) == 1


def test_fortune_concurrent_single_draw_and_shanghai_day_boundary(
    api, engine, monkeypatch
):
    token = api.user()
    now = datetime(2026, 11, 26, 15, 59, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(assistant, "utcnow", lambda: now)
    monkeypatch.setattr(assistant_service, "utcnow", lambda: now)

    def draw(_):
        r = api.request("POST", "/fortune/draw", token=token)
        assert r.status_code == 200, r.text
        return r.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(draw, range(4)))
    a = draw(0)
    assert all(r["result"]["id"] == a["result"]["id"] for r in results)
    assert a["training_advice_separate"] and a["business_date"] == "2026-11-26"
    assert a["result"]["recommendation"].get("target") is None
    assert api.request("GET", "/assistant/usage", token=token).json()["calls"] == 1
    now += timedelta(seconds=2)
    b = draw(0)
    assert b["business_date"] == "2026-11-27" and b["result"]["id"] != a["result"]["id"]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(FortuneDraw)) == 2
        assert db.scalar(select(func.count()).select_from(ModelUsage)) == 2


def test_retired_review_preserves_original_credit_and_audit(api, engine):
    token, admin = api.user(), api.admin()
    run = completed(api, token, True)
    original = run["decision"]
    path = "/admin/runs/" + run["id"] + "/reviews"
    body = {
        "review_key": str(uuid4()),
        "action": "reject",
        "reason": "旧客户端尝试改分",
    }
    for action in ("reject", "approve"):
        assert (
            api.request(
                "POST", path, token=admin, json={**body, "action": action}
            ).status_code
            == 410
        )
    assert api.request("POST", path, token=token, json=body).status_code == 403
    assert (
        api.request("GET", "/runs/" + run["id"], token=token).json()["decision"]
        == original
    )
    assert api.request("GET", path, token=admin).json()["original_decision"] == original
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(TaskCredit)) == 1
        assert db.scalar(select(func.count()).select_from(RunReview)) == 0
        row = db.get(RunSession, UUID(run["id"]))
        row.original_decision = {"status": "forged"}
        with pytest.raises(DBAPIError):
            db.flush()
    other = api.user("campus_b")
    api.request(
        "PATCH",
        "/me/profile",
        token=other,
        json={"school_id": api.catalog["other_school_id"]},
    )
    other_run = completed(api, other)
    assert (
        api.request(
            "GET", "/admin/runs/" + other_run["id"] + "/points", token=admin
        ).status_code
        == 404
    )
    ids = [
        r["id"] for r in api.request("GET", "/admin/runs", token=admin).json()["items"]
    ]
    assert other_run["id"] not in ids


def test_review_cannot_bypass_daily_limit_and_overview_is_owner_scoped(api):
    token, admin = api.user(), api.admin()
    _a, b = completed(api, token, True), completed(api, token, True)
    assert not b["decision"]["credited"]
    r = api.request(
        "POST",
        "/admin/runs/" + b["id"] + "/reviews",
        token=admin,
        json={
            "review_key": str(uuid4()),
            "action": "approve",
            "reason": "不能绕过上限",
        },
    )
    assert r.status_code == 410
    overview = api.request("GET", "/me/overview", token=token).json()
    assert overview["week"]["record_count"] == 2
    assert overview["week"]["distance_m"] == pytest.approx(400, abs=0.1)
    other = api.user("empty")
    assert (
        api.request("GET", "/me/overview", token=other).json()["week"]["record_count"]
        == 0
    )
    assert "有效前台记录" in overview["scope"]
    assert len(overview["trend"]) == 28


def test_preferences_and_replay_source_enforced(api):
    token = api.user()
    assert api.request("GET", "/me/settings", token=token).json()["voice_enabled"]
    assert (
        api.request(
            "POST", "/me/settings", token=token, json={"voice_volume": 2}
        ).status_code
        == 422
    )
    assert (
        api.request(
            "POST", "/me/settings", token=token, json={"voice_enabled": False}
        ).status_code
        == 200
    )
    assert not api.request("GET", "/me/settings", token=token).json()["voice_enabled"]
    run, _ = begin(api, token, recording_source="replay")
    assert run["snapshot"]["recording_source"] == "replay"


def test_cancel_offline_start_tombstone_blocks_late_retry_and_other_owner(api):
    token, other = api.user(), api.user("other")
    body = {
        "client_uuid": str(uuid4()),
        "mode": "free",
        "started_at": utcnow().isoformat(),
        "recording_source": "replay",
    }
    a = api.request("POST", "/runs:cancel-start", token=token, json=body)
    assert a.status_code == 200, a.text
    assert a.json()["state"] == "abandoned"
    b = api.request("POST", "/runs", token=token, key="late-start-retry", json=body)
    assert b.status_code == 201 and b.json()["id"] == a.json()["id"]
    assert b.json()["state"] == "abandoned"
    assert (
        api.request("POST", "/runs:cancel-start", token=other, json=body).status_code
        == 409
    )
    # The abandoned tombstone does not block a genuinely new run.
    run, _ = begin(api, token)
    assert run["state"] == "running"
    assert (
        api.request("POST", "/runs:cancel-start", token=token, json=body).status_code
        == 200
    )
    assert (
        api.request("GET", "/runs/active", token=token).json()["run"]["id"] == run["id"]
    )


def test_provider_timeout_is_cached_and_parallel_budget_is_reserved_once(
    api, engine, monkeypatch
):
    token = api.user()
    settings = api.app.state.settings
    settings.llm_provider, settings.llm_daily_calls = "openai-compatible", 1
    calls = []

    def timeout(_settings, context):
        calls.append(context)
        assert "latitude" not in json.dumps(context) and "openid" not in json.dumps(
            context
        )
        return None, "timeout", 1, 0

    monkeypatch.setattr(assistant_service, "call_provider", timeout)

    def call(feeling):
        r = api.request(
            "POST", "/assistant/pre-run", token=token, json={"self_assessment": feeling}
        )
        assert r.status_code == 200, r.text
        return r.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(call, ["normal", "tired"]))
    assert sorted(r["status"] for r in results) == ["budget_exhausted", "timeout"]
    assert len(calls) == 1
    for feeling in ["normal", "tired"]:
        call(feeling)
    assert len(calls) == 1
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ModelUsage)) == 1
