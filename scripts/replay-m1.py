#!/usr/bin/env python3
"""Real loopback HTTP replay; only synthetic demo data, no location permission."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parent.parent


def main():
    fixture = json.loads((ROOT / "tests/fixtures/m1-replay.json").read_text())
    with httpx.Client(base_url="http://127.0.0.1:8000/api/v1", timeout=10) as client:
        def request(method, path, data=None, key=None, status=200):
            response = client.request(method, path, json=data,
                                      headers={"Idempotency-Key": key} if key else {})
            if response.status_code != status:
                code = response.json().get("error", {}).get("code", "unexpected_status")
                raise RuntimeError(f"{method} {path}: {response.status_code} {code}")
            return response.json() if response.content else None

        assert request("GET", "/health/live")["auth_mode"] == "mock"
        login = request("POST", "/auth/mock", {"mock_subject": "m1_cli_" + uuid4().hex})
        client.headers["Authorization"] = "Bearer " + login["access_token"]
        school = next(s for s in request("GET", "/schools")["items"] if s["name"] == "DEMO 虚构校园 A" and s["is_demo"])
        request("POST", "/me/profile:update", {"school_id": school["id"]})
        venue = next(v for v in request("GET", f"/venues?school_id={school['id']}")["items"] if v["is_demo"])
        version = request("GET", "/campus-plans")["items"][0]["latest_version"]
        start = datetime.now(timezone.utc) - timedelta(seconds=40)
        end = start + timedelta(seconds=40)
        run = request("POST", "/runs", {"client_uuid": str(uuid4()), "mode": "campus",
                      "started_at": start.isoformat(), "venue_id": venue["id"],
                      "plan_version_id": version["id"]}, "begin:" + uuid4().hex, 201)
        path = f"/runs/{run['id']}"
        points = [{k: v for k, v in p.items() if k != "offset_s"} | {
                  "collected_at": (start + timedelta(seconds=p["offset_s"])).isoformat()}
                  for p in fixture["square"]["points"]]
        request("POST", path + "/points:batch", {"points": [points[2], points[0], points[1], points[0]]})
        before = request("GET", f"/venues/{venue['id']}/heat")
        finish = {"ended_at": end.isoformat(), "last_point_seq": 5, "last_event_seq": 0}
        key = "finish:" + uuid4().hex
        pending = request("POST", path + "/finish", finish, key)
        assert pending["run"]["state"] == "awaiting_upload"
        assert pending["missing_points"]["ranges"] == [[4, 5]]
        request("POST", path + "/points:batch", {"points": [points[4], points[3]]})
        completed = request("POST", path + "/finish", finish, key)
        repeated = request("POST", path + "/finish", finish, key)
        assert repeated == completed
        stats, decision = completed["run"]["statistics"], completed["run"]["decision"]
        assert abs(stats["effective_distance_m"] - 200) <= 0.1
        assert stats["lap_count"] == 1 and decision["credited"]
        request("POST", path + "/points:batch", {"points": points[:1]}, status=409)
        progress = request("GET", "/me/task-progress")
        assert progress["items"][0]["credited_runs"] == 1
        after = request("GET", f"/venues/{venue['id']}/heat")
        result = {"tested_at": datetime.now(timezone.utc).isoformat(), "transport": "real_loopback_http",
                  "database": "PostgreSQL 17 development", "identity": "mock", "is_demo": True,
                  "session_id": run["id"], "pending_state": pending["run"]["state"],
                  "missing_ranges": pending["missing_points"]["ranges"],
                  "final_state": completed["run"]["state"],
                  "effective_distance_m": stats["effective_distance_m"], "lap_count": stats["lap_count"],
                  "elapsed_s": stats["elapsed_s"], "moving_s": stats["moving_s"],
                  "decision": decision, "duplicate_finish_equal": True, "credited_runs": 1,
                  "heat_before": before["active_sample_count"], "heat_after": after["active_sample_count"],
                  "relative_level": after["relative_level"], "true_device_verified": False}
        (ROOT / "docs/evidence/m1-http-replay.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        request("POST", "/auth/logout", status=204)
    print("PASS: real HTTP M1 replay, ~200m / 1 lap, missing-tail recovery, single credit, terminal rejection.")
    print("Evidence: docs/evidence/m1-http-replay.json; no tokens or precise points exported.")


if __name__ == "__main__":
    main()
