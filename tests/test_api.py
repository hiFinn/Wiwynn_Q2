from io import BytesIO
from datetime import datetime, timedelta, timezone

import jwt
from openpyxl import load_workbook

from app.config import settings


PREFIX = "/api/v1"


def record(value=42.5, **changes):
    return {"title": "設備讀值", "value": value, "category": "temperature", "timestamp": "2026-12-01T01:00:00Z", **changes}


async def test_registration_rejects_role_escalation_and_duplicate_names(client, accounts):
    elevated = await client.post(PREFIX + "/auth/register", json={"username": "intruder", "password": "StrongPassword123!", "role": "admin"})
    assert elevated.status_code == 422
    user = await accounts()
    me = await client.get(PREFIX + "/users/me", headers=user["headers"])
    assert me.json()["role"] == "user"
    assert "password_hash" not in me.json()
    duplicate = await client.post(PREFIX + "/auth/register", json={"username": "member", "password": "StrongPassword123!"})
    assert duplicate.status_code == 409


async def test_authentication_and_logout_revoke_tokens(client, accounts):
    assert (await client.get(PREFIX + "/records")).status_code == 401
    user = await accounts()
    invalid = await client.post(PREFIX + "/auth/token", data={"username": "member", "password": "wrong-password"})
    assert invalid.status_code == 401
    token = user["token"]
    header, payload, signature = token.split(".")
    forged = header + "." + payload + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
    assert (await client.get(PREFIX + "/users/me", headers={"Authorization": "Bearer " + forged})).status_code == 401
    assert (await client.post(PREFIX + "/auth/logout", headers=user["headers"])).status_code in (200, 204)
    assert (await client.get(PREFIX + "/users/me", headers=user["headers"])).status_code == 401


async def test_shared_read_and_owner_only_mutations(client, accounts):
    owner = await accounts("owner")
    other = await accounts("other")
    admin = await accounts("administrator", "admin")
    created = await client.post(PREFIX + "/records", json=record(), headers=owner["headers"])
    assert created.status_code == 201, created.text
    location = PREFIX + "/records/" + str(created.json()["id"])
    assert (await client.get(location, headers=other["headers"])).status_code == 200
    assert (await client.patch(location, json={"value": 99}, headers=other["headers"])).status_code == 403
    assert (await client.delete(location, headers=other["headers"])).status_code == 403
    updated = await client.patch(location, json={"value": 55}, headers=owner["headers"])
    assert updated.status_code == 200 and updated.json()["value"] == 55
    assert (await client.delete(location, headers=admin["headers"])).status_code == 204
    assert (await client.get(location, headers=owner["headers"])).status_code == 404


async def test_viewer_cannot_write_or_access_admin(client, accounts):
    viewer = await accounts("observer", "viewer")
    headers = viewer["headers"]
    assert (await client.post(PREFIX + "/records", json=record(), headers=headers)).status_code == 403
    assert (await client.post(PREFIX + "/records/import", files={"file": ("data.csv", b"title,value,category\na,1,b\n", "text/csv")}, headers=headers)).status_code == 403
    for path in ("/users", "/admin/logs", "/admin/database", "/admin/realtime-history"):
        assert (await client.get(PREFIX + path, headers=headers)).status_code == 403, path
    assert (await client.get(PREFIX + "/analytics/summary", headers=headers)).status_code == 200


async def test_role_changes_and_deactivation_apply_to_existing_tokens(client, accounts):
    admin = await accounts("administrator", "admin")
    user = await accounts()
    response = await client.patch(PREFIX + f"/users/{user['id']}", json={"role": "viewer"}, headers=admin["headers"])
    assert response.status_code == 200, response.text
    assert (await client.post(PREFIX + "/records", json=record(), headers=user["headers"])).status_code in (401, 403)
    response = await client.patch(PREFIX + f"/users/{user['id']}", json={"is_active": False}, headers=admin["headers"])
    assert response.status_code == 200
    assert (await client.get(PREFIX + "/users/me", headers=user["headers"])).status_code == 401
    assert (await client.post(PREFIX + "/auth/token", data={"username": "member", "password": "ExamplePassword123!"})).status_code == 401


async def test_admin_cannot_lock_out_self(client, accounts):
    admin = await accounts("administrator", "admin")
    for changes in ({"role": "viewer"}, {"is_active": False}):
        response = await client.patch(PREFIX + f"/users/{admin['id']}", json=changes, headers=admin["headers"])
        assert response.status_code in (400, 409), response.text


async def test_filter_sort_pagination_and_utc_ranges(client, accounts):
    user = await accounts()
    for value, category, timestamp in ((10, "alpha", "2026-12-01T01:00:00Z"), (30, "alpha", "2026-12-01T02:00:00Z"), (20, "beta", "2026-12-02T01:00:00Z")):
        response = await client.post(PREFIX + "/records", json=record(value, category=category, timestamp=timestamp), headers=user["headers"])
        assert response.status_code == 201, response.text
    result = await client.get(PREFIX + "/records", params={"category": "alpha", "sort_by": "value", "order": "desc", "page_size": 1, "page": 1}, headers=user["headers"])
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["total"] == 2 and len(body["items"]) == 1 and body["items"][0]["value"] == 30
    result = await client.get(PREFIX + "/records", params={"start": "2026-12-01T09:30:00+08:00", "end": "2026-12-01T10:30:00+08:00"}, headers=user["headers"])
    assert result.status_code == 200 and result.json()["total"] == 1
    for query in ({"page_size": 100000}, {"sort_by": "password_hash"}, {"start": "2026-12-02T00:00:00Z", "end": "2026-12-01T00:00:00Z"}):
        assert (await client.get(PREFIX + "/records", params=query, headers=user["headers"])).status_code == 422


async def test_validation_rejects_nonfinite_and_privileged_fields(client, accounts):
    user = await accounts()
    for changes in ({"value": "NaN"}, {"value": "Infinity"}, {"owner_id": 999}, {"title": ""}, {"timestamp": "not-a-date"}):
        response = await client.post(PREFIX + "/records", json=record(**changes), headers=user["headers"])
        assert response.status_code == 422, response.text


async def test_csv_and_json_import_are_atomic(client, accounts):
    user = await accounts()
    bad_csv = b"title,value,category,timestamp\nvalid,1,demo,2026-12-01T00:00:00Z\ninvalid,oops,demo,2026-12-01T00:00:00Z\n"
    response = await client.post(PREFIX + "/records/import", files={"file": ("bad.csv", bad_csv, "text/csv")}, headers=user["headers"])
    assert response.status_code == 422, response.text
    assert (await client.get(PREFIX + "/records", headers=user["headers"])).json()["total"] == 0
    good_csv = bad_csv.split(b"invalid,")[0]
    response = await client.post(PREFIX + "/records/import", files={"file": ("good.csv", good_csv, "text/csv")}, headers=user["headers"])
    assert response.status_code == 201 and response.json()["imported"] == 1, response.text
    good_json = b'[{"title":"JSON value","value":2,"category":"demo","timestamp":"2026-12-01T01:00:00Z"}]'
    response = await client.post(PREFIX + "/records/import", files={"file": ("good.json", good_json, "application/json")}, headers=user["headers"])
    assert response.status_code == 201 and response.json()["imported"] == 1, response.text
    assert (await client.get(PREFIX + "/records", headers=user["headers"])).json()["total"] == 2


async def test_statistics_filters_and_excel_formula_safety(client, accounts):
    user = await accounts()
    for value, category, title in ((10, "alpha", "=1+1"), (30, "alpha", "normal"), (90, "beta", "other")):
        response = await client.post(PREFIX + "/records", json=record(value, category=category, title=title), headers=user["headers"])
        assert response.status_code == 201, response.text
    params = {"category": "alpha", "start": "2026-12-01T00:00:00Z", "end": "2026-12-02T00:00:00Z"}
    summary = (await client.get(PREFIX + "/analytics/summary", params=params, headers=user["headers"])).json()
    assert summary == {"count": 2, "total": 40.0, "average": 20.0, "minimum": 10.0, "maximum": 30.0}
    categories = (await client.get(PREFIX + "/analytics/categories", params=params, headers=user["headers"])).json()
    assert len(categories) == 1 and categories[0]["category"] == "alpha" and categories[0]["count"] == 2
    trends = (await client.get(PREFIX + "/analytics/trends", params=params, headers=user["headers"])).json()
    assert len(trends) == 1 and trends[0]["count"] == 2 and trends[0]["average"] == 20
    exported = await client.get(PREFIX + "/analytics/export", params=params, headers=user["headers"])
    assert exported.status_code == 200, exported.text[:200]
    assert "spreadsheetml" in exported.headers["content-type"]
    workbook = load_workbook(BytesIO(exported.content))
    sheet = workbook.active
    assert sheet.max_row == 3
    assert all(cell.data_type != "f" for row in sheet for cell in row)


async def test_empty_statistics_and_audit_records(client, accounts):
    admin = await accounts("administrator", "admin")
    summary = await client.get(PREFIX + "/analytics/summary", headers=admin["headers"])
    assert summary.status_code == 200
    assert summary.json()["count"] == 0 and summary.json()["average"] is None
    await client.post(PREFIX + "/records", json=record(), headers=admin["headers"])
    logs = await client.get(PREFIX + "/admin/logs", headers=admin["headers"])
    assert logs.status_code == 200 and logs.json()["total"] > 0
    # Sensitive credentials must never appear in audit output.
    assert "ExamplePassword123!" not in logs.text
    assert admin["token"] not in logs.text


async def test_expired_or_wrong_scope_jwt_is_rejected(client, accounts):
    user = await accounts()
    now = datetime.now(timezone.utc)
    base = {"sub": str(user["id"]), "ver": 0, "type": "access", "iat": now - timedelta(minutes=2),
            "exp": now + timedelta(minutes=1), "iss": settings.jwt_issuer, "aud": settings.jwt_audience}
    for changes in ({"exp": now - timedelta(seconds=1)}, {"iss": "another-service"}, {"aud": "another-client"}, {"type": "refresh"}):
        token = jwt.encode({**base, **changes}, settings.jwt_secret, algorithm="HS256")
        response = await client.get(PREFIX + "/users/me", headers={"Authorization": "Bearer " + token})
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"


async def test_naive_timestamps_and_empty_updates_are_rejected(client, accounts):
    user = await accounts()
    headers = user["headers"]
    bad_time = await client.post(PREFIX + "/records", json=record(timestamp="2026-12-01T01:00:00"), headers=headers)
    assert bad_time.status_code == 422
    assert (await client.get(PREFIX + "/records", params={"start": "2026-12-01T01:00:00"}, headers=headers)).status_code == 422
    created = await client.post(PREFIX + "/records", json=record(), headers=headers)
    path = PREFIX + "/records/" + str(created.json()["id"])
    for changes in ({}, {"value": None}, {"value": True}, {"timestamp": "2026-12-01T01:00:00"}, {"title": "   "}):
        assert (await client.patch(path, json=changes, headers=headers)).status_code == 422
    unchanged = await client.get(path, headers=headers)
    assert unchanged.json()["value"] == 42.5


async def test_import_size_row_limits_and_export_limit(client, accounts, monkeypatch):
    user = await accounts()
    headers = user["headers"]
    monkeypatch.setattr(settings, "import_max_bytes", 64)
    too_large = await client.post(PREFIX + "/records/import", files={"file": ("data.csv", b"x" * 65, "text/csv")}, headers=headers)
    assert too_large.status_code == 413
    monkeypatch.setattr(settings, "import_max_bytes", 1024)
    monkeypatch.setattr(settings, "import_max_rows", 1)
    rows = b"title,value,category\none,1,demo\ntwo,2,demo\n"
    response = await client.post(PREFIX + "/records/import", files={"file": ("data.csv", rows, "text/csv")}, headers=headers)
    assert response.status_code == 422
    assert (await client.get(PREFIX + "/records", headers=headers)).json()["total"] == 0
    for value in (1, 2):
        assert (await client.post(PREFIX + "/records", json=record(value), headers=headers)).status_code == 201
    monkeypatch.setattr(settings, "export_max_rows", 1)
    assert (await client.get(PREFIX + "/analytics/export", headers=headers)).status_code == 422


async def test_failed_login_rate_limit_is_enforced(client):
    statuses = []
    for _ in range(11):
        response = await client.post(PREFIX + "/auth/token", data={"username": "unknown", "password": "wrong-password"})
        statuses.append(response.status_code)
    assert statuses[:10] == [401] * 10
    assert statuses[-1] == 429
    assert response.headers.get("retry-after") == "60"
