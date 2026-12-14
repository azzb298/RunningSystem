"""S10 read-only daily fortune summary for the authenticated student.

Environment facts (weather, air quality), the student's own today targets and
the selected venue are assembled independently. A missing or broken source
degrades only that section; it never fabricates data and never writes state.
"""

import json
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Request

from app.auth import DB, Student
from app.calculation import SHANGHAI
from app.catalog import venue_json
from app.config import Settings
from app.errors import ApiError
from app.models import Venue, utcnow

router = APIRouter(prefix="/api/v1")

MAX_TEXT_CHARS = 300
MAX_RESPONSE_BYTES = 16_384
DEFAULT_TIMEOUT_SECONDS = 5.0


def _has_unpaired_surrogate(value: str) -> bool:
    """True when a decoded string carries lone UTF-16 surrogates.

    JSON bodies may legally encode an escaped lone surrogate (``"\\ud800"``);
    such text cannot be serialized back into a UTF-8 response.
    """
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _configured_url(url: str) -> str | None:
    """Return the configured gateway URL only when it is a safe HTTPS target."""
    value = (url or "").strip()
    if not value:
        return None
    try:
        parts = urlsplit(value)
    except (ValueError, RecursionError):
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or port is not None
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or "?" in value
        or "#" in value
        or len(value) > 2048
    ):
        return None
    if _has_unpaired_surrogate(value):
        return None
    if not (parts.path and parts.path != "/"):
        return None
    return value


def _timestamp(value) -> datetime | None:
    """Parse an ISO aware timestamp; future values are not rejected here.

    Window semantics belong to the caller: only the *observed* timestamp is
    compared against the receive time, expiry may legitimately be in the
    future.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _absent() -> dict:
    return {
        "status": "unavailable",
        "source": None,
        "observed_at": None,
        "expires_at": None,
        "text": None,
    }


def _read_feed(config: Settings, url: str, venue_id: str) -> dict:
    """Fetch one gateway feed. Every failure maps to 'unavailable' only."""
    timeout = getattr(config, "daily_fortune_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            with client.stream("GET", url, params={"venue_id": venue_id}) as response:
                if response.status_code != 200:
                    return _absent()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        return _absent()
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        httpx.StreamError,
        OSError,
        ValueError,
        UnicodeError,
        RecursionError,
    ):
        return _absent()
    # Receive time is taken after the body arrives so a slow gateway cannot
    # make a fresh payload look expired.
    now = utcnow()
    try:
        # Bounded parse; the gateway contract is a flat JSON object.
        data = json.loads(bytes(body).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _absent()
    if not isinstance(data, dict):
        return _absent()
    text = data.get("text")
    source = data.get("source")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
        return _absent()
    if not isinstance(source, str) or not source.strip() or len(source) > 200:
        return _absent()
    if _has_unpaired_surrogate(text) or _has_unpaired_surrogate(source):
        return _absent()
    observed = _timestamp(data.get("observed_at"))
    expires = _timestamp(data.get("expires_at"))
    if observed is None or expires is None:
        return _absent()
    if observed > now or expires <= observed:
        return _absent()
    expired = expires <= now
    return {
        "status": "expired" if expired else "available",
        "source": source.strip(),
        "observed_at": observed.isoformat(),
        "expires_at": expires.isoformat(),
        "text": None if expired else text.strip(),
    }


def _goals(db, user) -> dict:
    from app.personal_plans import today_items

    result = today_items(db, user, 100, 0)
    items = [
        {"name": entry["name"], "target": entry["target"]}
        for entry in result.get("items", [])
    ]
    return {
        "status": "available" if items else "unavailable",
        "as_of": utcnow().isoformat(),
        "items": items,
    }


def _venue(db, venue_id: UUID | None) -> dict:
    now = utcnow().isoformat()
    if venue_id is None:
        return {
            "status": "unselected",
            "as_of": now,
            "name": None,
            "opening_status": None,
            "is_demo": None,
        }
    venue = db.get(Venue, venue_id)
    if venue is None:
        return {
            "status": "unavailable",
            "as_of": now,
            "name": None,
            "opening_status": None,
            "is_demo": None,
        }
    info = venue_json(db, venue)
    return {
        "status": "available",
        "as_of": now,
        "name": info.get("name"),
        "opening_status": info.get("opening_status"),
        "is_demo": info.get("is_demo"),
    }


def _advice(venue: dict, goals: dict) -> dict:
    """Deterministic Chinese suggestion from venue state and own goals only."""
    now = utcnow().isoformat()
    parts = []
    venue_status = venue.get("status")
    if venue_status == "available":
        if venue.get("opening_status") == "closed":
            parts.append("所选场地当前关闭，建议更换场地后再安排训练")
        elif venue.get("opening_status") == "open":
            parts.append("所选场地当前开放，可按计划安排训练")
        else:
            parts.append("所选场地开放状态未知，出行前请再次确认")
    elif venue_status == "unselected":
        parts.append("尚未选择场地，请先确认训练场地")
    else:
        parts.append("所选场地暂不可查，请确认场地信息")
    if goals.get("items"):
        count = len(goals["items"])
        parts.append(f"今日有 {count} 项训练目标待完成")
    else:
        parts.append("今日暂无正式训练目标")
    return {
        "status": "available",
        "as_of": now,
        "text": "；".join(parts) + "。",
    }


def daily_fortune(db, user, config: Settings, venue_id: UUID | None) -> dict:
    """Assemble the daily fortune payload without touching any shared state."""
    now = utcnow()
    business_date = now.astimezone(SHANGHAI).date().isoformat()
    venue = _venue(db, venue_id)
    goals = _goals(db, user)
    feeds = {name: _absent() for name in ("weather", "air_quality")}
    if venue["status"] == "available":
        for name, field in (
            ("weather", "daily_fortune_weather_url"),
            ("air_quality", "daily_fortune_air_quality_url"),
        ):
            url = _configured_url(str(getattr(config, field, "") or ""))
            if url:
                feeds[name] = _read_feed(config, url, str(venue_id))
    return {
        "business_date": business_date,
        "as_of": now.isoformat(),
        "weather": feeds["weather"],
        "air_quality": feeds["air_quality"],
        "goals": goals,
        "venue": venue,
        "advice": _advice(venue, goals),
    }


@router.get("/me/daily-fortune")
def read_daily_fortune(
    request: Request,
    db: DB,
    user: Student,
    venue_id: UUID | None = None,
):
    settings = request.app.state.settings
    if settings.release_stage != "core":
        raise ApiError(409, "MODULE_NOT_ENABLED", "每日签尚未开放")
    return daily_fortune(db, user, settings, venue_id)
