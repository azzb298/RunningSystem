#!/usr/bin/env python3
"""Real local HTTP A/B smoke; all created runs are explicitly synthetic replay."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
base = 'http://127.0.0.1:8000/api/v1'
with httpx.Client(base_url=base, timeout=15, trust_env=False) as client:
    def call(method, path, *, expected=200, key=None, **kwargs):
        response = client.request(method, path, headers={'Idempotency-Key': key} if key else None, **kwargs)
        assert response.status_code == expected, f'{method} {path}: HTTP {response.status_code}'
        return response.json() if response.content else None
    assert call('GET', '/health/ready')['database'] == 'connected'
    assert call('GET', '/capabilities')['run_modes'] == ['free']
    identity = call('POST', '/auth/mock', json={'mock_subject': 'ab_smoke_' + uuid4().hex})
    client.headers['Authorization'] = 'Bearer ' + identity['access_token']
    school = call('GET', '/schools')['items'][0]
    call('POST', '/me/profile:update', json={'school_id': school['id']})
    fixture = json.loads((ROOT / 'tests/fixtures/m1-replay.json').read_text())['square']
    start = datetime.now(timezone.utc) - timedelta(seconds=40)
    identifier = str(uuid4())
    run = call('POST', '/runs', expected=201, key='begin:' + identifier, json={
        'client_uuid': identifier, 'mode': 'free', 'recording_source': 'replay', 'started_at': start.isoformat(),
    })
    points = [{k: v for k, v in p.items() if k != 'offset_s'} | {'collected_at': (start + timedelta(seconds=p['offset_s'])).isoformat()} for p in fixture['points']]
    call('POST', f"/runs/{run['id']}/points:batch", json={'points': points[:-1]})
    ending = {'ended_at': (start + timedelta(seconds=40)).isoformat(), 'last_point_seq': len(points), 'last_event_seq': 0}
    path = f"/runs/{run['id']}/finish"
    pending = call('POST', path, key='finish:' + identifier, json=ending)
    assert pending['run']['state'] == 'awaiting_upload'
    call('POST', f"/runs/{run['id']}/points:batch", json={'points': points[-1:]})
    result = call('POST', path, key='finish:' + identifier, json=ending)
    assert result['run']['validity']['status'] == 'valid'
    assert call('POST', path, key='finish:' + identifier, json=ending) == result
    assert abs(result['run']['statistics']['effective_distance_m'] - 200) < 0.1
    month = start.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m')
    history = call('GET', '/me/runs?month=' + month)
    assert len(history['items']) == 1 and history['summary']['replay_count'] == 1
    assert history['summary']['valid_count'] == 0
    assert call('GET', '/me/overview')['week']['record_count'] == 0
    # Zero-point record is saved as invalid, not confused with an upload failure.
    empty_id = str(uuid4())
    empty = call('POST', '/runs', expected=201, key='begin:' + empty_id, json={
        'client_uuid': empty_id, 'mode': 'free', 'recording_source': 'replay', 'started_at': start.isoformat(),
    })
    invalid = call('POST', f"/runs/{empty['id']}/finish", key='finish:' + empty_id, json={**ending, 'last_point_seq': 0})['run']
    assert invalid['validity']['status'] == 'invalid'
    call('POST', '/auth/logout', expected=204)
    assert client.get('/me/runs').status_code == 401
    report = {'transport': 'real HTTP / local PostgreSQL', 'release_stage': 'free_run',
        'tail_upload_recovered': True, 'finish_idempotent': True,
        'effective_distance_m': result['run']['statistics']['effective_distance_m'],
        'invalid_saved_in_history': True, 'replay_excluded_from_statistics': True,
        'monthly_history': True, 'logout_revoked': True,
        'real_wechat_login_tested': False, 'real_device_gps_tested': False}
    (ROOT / 'docs/evidence/ab-http-replay.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print('PASS: real HTTP free-run upload/recovery/finish/monthly history/logout; replay does not inflate statistics.')
