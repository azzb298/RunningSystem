"""M2 HTTP replay: fictional demo data only; no publishing or grade review."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8000/api/v1"


def main():
    with httpx.Client(base_url=BASE, timeout=25) as client:

        def api(method, path, data=None, token=None, key=None):
            headers = {}
            if token:
                headers["Authorization"] = "Bearer " + token
            if key:
                headers["Idempotency-Key"] = key
            response = client.request(method, path, json=data, headers=headers)
            response.raise_for_status()
            return response.json()

        health = api("GET", "/health/live")
        assert health["environment"] == "development"
        assert health["auth_mode"] == "mock" and health["llm_provider"] == "mock"
        catalog = json.loads((ROOT / ".local/demo-catalog.json").read_text())
        identity = api(
            "POST", "/auth/mock", {"mock_subject": "m2_http_" + uuid4().hex[:16]}
        )
        token = identity["access_token"]
        api("POST", "/me/profile:update", {"school_id": catalog["school_id"]}, token)
        before = api("POST", "/assistant/pre-run", {"mode": "free"}, token)
        repeated = api("POST", "/assistant/pre-run", {"mode": "free"}, token)
        assert before["id"] == repeated["id"]
        fortune = api("POST", "/fortune/draw", {}, token)
        assert fortune == api("POST", "/fortune/draw", {}, token)
        venue = api("GET", "/venues/" + catalog["venue_id"])
        assert venue["is_demo"]
        start = datetime.now(UTC) - timedelta(seconds=40)
        client_id = str(uuid4())
        body = {
            "client_uuid": client_id,
            "mode": "free",
            "started_at": start.isoformat(),
            "recording_source": "replay",
        }
        if venue["opening_status"] == "open":
            body["venue_id"] = venue["id"]
        run = api("POST", "/runs", body, token, "begin:" + client_id)
        sample = json.loads((ROOT / "tests/fixtures/m1-replay.json").read_text())[
            "square"
        ]
        points = [
            {k: v for k, v in point.items() if k != "offset_s"}
            | {
                "collected_at": (
                    start + timedelta(seconds=point["offset_s"])
                ).isoformat()
            }
            for point in sample["points"]
        ]
        path = "/runs/" + run["id"]
        api("POST", path + "/points:batch", {"points": points[:4]}, token)
        ending = {
            "ended_at": (start + timedelta(seconds=40)).isoformat(),
            "last_point_seq": 5,
            "last_event_seq": 0,
        }
        pending = api("POST", path + "/finish", ending, token, "finish:" + client_id)
        assert pending["run"]["state"] == "awaiting_upload"
        api("POST", path + "/points:batch", {"points": points[4:]}, token)
        saved = api("POST", path + "/finish", ending, token, "finish:" + client_id)
        assert saved["run"]["state"] == "completed"
        assert (
            api("POST", path + "/finish", ending, token, "finish:" + client_id) == saved
        )
        stats = saved["run"]["statistics"]
        assert (
            abs(stats["effective_distance_m"] - 200) < 0.1 and stats["moving_s"] == 40
        )
        assert stats["calories_kcal"] is None and not stats["quality_flags"]
        assert len(api("GET", "/me/runs", token=token)["items"]) == 1
        api("POST", path + "/feedback", {"feeling": "moderate"}, token)
        job = api("POST", path + "/analysis", {}, token)
        assert api("POST", path + "/analysis", {}, token)["job_id"] == job["job_id"]
        result = None
        for _ in range(40):
            result = api("GET", path + "/analysis", token=token)
            if result["state"] == "ready":
                break
            time.sleep(0.5)
        assert result["state"] == "ready", "Worker did not finish the persisted job"
        usage = api("GET", "/assistant/usage", token=token)
        overview = api("GET", "/me/overview", token=token)
        assert overview["week"]["record_count"] == 1
        admin = api(
            "POST",
            "/auth/admin",
            {
                "username": "demo-school-a",
                "password": (ROOT / ".local/demo-admin-password").read_text().strip(),
            },
        )["access_token"]
        management = api("GET", "/admin/catalog", token=admin)
        versions = management["plans"][0]["versions"]
        evidence = {
            "verified_at_utc": datetime.now(UTC).isoformat(),
            "is_demo": True,
            "recording_source": "replay",
            "live_provider_called": False,
            "health": health,
            "run_id": run["id"],
            "pre_run": {
                "source": before["source"],
                "status": before["status"],
                "cache_reused": True,
            },
            "fortune": {
                "business_date": fortune["business_date"],
                "same_day_reused": True,
                "training_advice_separate": fortune["training_advice_separate"],
            },
            "missing_tail_state": pending["run"]["state"],
            "missing_tail": pending["missing_points"],
            "statistics": stats,
            "finish_repeated_without_duplicate": True,
            "analysis": {
                "state": result["state"],
                "job_reused": True,
                "result": result["result"],
            },
            "usage": usage,
            "week": overview["week"],
            "admin_readonly": {
                "school_count": len(management["schools"]),
                "plan_versions": [v["version"] for v in versions],
                "latest_two_rules_equal": len(versions) > 1
                and versions[0]["rules"] == versions[1]["rules"],
            },
            "not_verified": [
                "真实微信登录",
                "真实模型计费",
                "手机定位与前台连续试跑",
                "真机语音和屏幕恢复",
            ],
        }
        output = ROOT / "docs/evidence/m2-http-replay.json"
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        print(
            "PASS M2 HTTP replay: 200 m / 40 s; tail reconciliation; cache; worker; scoped admin read. No credentials exported."
        )


if __name__ == "__main__":
    main()
