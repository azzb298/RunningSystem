"""DEV-C01: a school task draft is saved and replayed without publishing."""

from datetime import date, timedelta
from uuid import uuid4

from tests.test_campus_publish import payload, publish


def versions(api, token):
    response = api.request("GET", "/admin/catalog", token=token)
    assert response.status_code == 200, response.text
    plans = response.json()["plans"]
    plan = next(p for p in plans if p["id"] == api.catalog["plan_id"])
    assert isinstance(plan["versions"], list)
    return list(plan["versions"])


def test_draft_save_replay_conflict_then_publish(api, engine):
    token = api.admin()
    today = date.today()
    scope = {
        "audience": "school",
        "course_ids": [],
        "starts_on": today.isoformat(),
        "ends_on": (today + timedelta(days=7)).isoformat(),
    }
    body = {**payload(api, engine), "scope": scope}
    url = f"/admin/campus-plans/{api.catalog['plan_id']}/drafts"
    before = versions(api, token)

    first = api.request("POST", url, token=token, json=body)
    assert first.status_code == 201, first.text
    repeated = api.request("POST", url, token=token, json=body)
    assert repeated.status_code == 201, repeated.text
    assert repeated.json() == first.json()

    changed = {**body, "rules": {**body["rules"], "min_distance_m": 3000}}
    conflict = api.request("POST", url, token=token, json=changed)
    assert conflict.status_code == 409, conflict.text

    assert versions(api, token) == before

    published = publish(api, token, body)
    assert published.status_code == 201, published.text
    result = published.json()
    assert result["version"] == max(entry["version"] for entry in before) + 1
    assert result["scope"] == scope
    after = versions(api, token)
    assert len(after) == len(before) + 1
    assert after[0]["version"] == result["version"]

    invalid = {
        **body,
        "request_key": str(uuid4()),
        "scope": {**scope, "ends_on": (today - timedelta(days=1)).isoformat()},
    }
    rejected = api.request("POST", url, token=token, json=invalid)
    assert rejected.status_code == 422, rejected.text
    assert versions(api, token) == after
