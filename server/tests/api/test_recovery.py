from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.services import recovery

FORGOT = "/api/v1/auth/forgot-password"
INBOX = "/api/v1/dashboard/recovery"
LOGIN = "/api/v1/auth/login"


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(recovery, "_recent", recovery.OrderedDict())
    for name in ("FERELIX_UNRAID_URL", "FERELIX_NOTICE_DIR", "FERELIX_WINDOWS_DATA"):
        monkeypatch.delenv(name, raising=False)


async def test_recovery(client, test_user, auth_headers, admin_auth_headers, monkeypatch, tmp_path):
    monkeypatch.setenv("FERELIX_NOTICE_DIR", str(tmp_path))
    monkeypatch.setenv("HOST_OS", "Unraid")
    for username in ("missing", " TestUSER ", "testuser"):
        result = await client.post(FORGOT, json={"username": username})
        assert result.status_code == 202 and result.json() is None
    assert (await client.get(INBOX, headers=auth_headers)).status_code == 403
    response = (await client.get(INBOX, headers=admin_auth_headers)).json()
    assert response["unraid"]
    (notice,) = response["requests"]
    assert notice["username"] == "testuser"
    assert (tmp_path / "admin-notice").read_bytes() == b""
    old = {"username": "testuser", "password": "testpassword123"}
    assert (await client.post(LOGIN, json=old)).status_code == 200
    path = INBOX + "/" + notice["id"]
    password = "temporary-password"
    for headers, status in [(auth_headers, 403), (admin_auth_headers, 204), (admin_auth_headers, 409)]:
        assert (await client.post(path, headers=headers, json={"password": password})).status_code == status
    assert (await client.get("/api/v1/users/me", headers=auth_headers)).status_code == 401
    assert (await client.post(LOGIN, json=old)).status_code == 401
    temporary = dict(old, password=password)
    assert (await client.post(LOGIN, json=temporary)).status_code == 428
    assert (await client.post(LOGIN, json=dict(temporary, new_password=password))).status_code == 400
    assert (await client.post(LOGIN, json=dict(temporary, new_password="replacement"))).status_code == 200
    assert (await client.post(LOGIN, json=temporary)).status_code == 401
    assert (await client.post(LOGIN, json=dict(old, password="replacement"))).status_code == 200
    assert not (await client.get(INBOX, headers=admin_auth_headers)).json()["requests"]


async def test_ignore_and_cooldown(client, test_user, admin_auth_headers):
    async def notices():
        await client.post(FORGOT, json={"username": test_user.username})
        return (await client.get(INBOX, headers=admin_auth_headers)).json()["requests"]

    (notice,) = await notices()
    assert (await client.delete(INBOX + "/" + notice["id"], headers=admin_auth_headers)).status_code == 204
    assert not await notices()
    for _ in range(10):
        assert (await client.post(FORGOT, json={"username": "unknown"})).status_code == 202
    await client.post(FORGOT, json={"username": "admin"})
    assert not (await client.get(INBOX, headers=admin_auth_headers)).json()["requests"]


async def test_expired_password(client, db_session, test_user):
    test_user.temporary_until = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    await db_session.commit()
    data = {"username": test_user.username, "password": "testpassword123", "new_password": "other"}
    assert (await client.post(LOGIN, json=data)).status_code == 401


async def test_unraid(client, test_user, admin_auth_headers, monkeypatch, tmp_path, caplog):
    key = tmp_path / "key"
    key.write_text("test-key\n")
    monkeypatch.setenv("FERELIX_UNRAID_URL", "https://nas.example.org/graphql")
    monkeypatch.setenv("FERELIX_UNRAID_KEY_FILE", str(key))
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"errors": [{"message": "denied"}]})

    factory = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(handler), **kw))
    await client.post(FORGOT, json={"username": test_user.username})
    (req,) = requests
    assert req.headers["x-api-key"] == "test-key"
    assert b"createNotification" in req.content and b"testuser" not in req.content
    assert "Unraid notification failed" in caplog.text and "test-key" not in caplog.text
    assert (await client.get(INBOX, headers=admin_auth_headers)).json()["requests"]


async def test_local_recovery_only_for_active_admins(
    client, db_session, test_user, admin_user, admin_auth_headers, monkeypatch
):
    from app import database, reset_admin

    monkeypatch.setattr(reset_admin, "async_session_maker", database.async_session_maker)
    with pytest.raises(SystemExit):
        await reset_admin.reset(test_user.username, "a-new-password")
    await reset_admin.reset(admin_user.username, "a-new-password")
    # The test client reuses a session across requests.
    await db_session.refresh(admin_user)
    assert (await client.get(INBOX, headers=admin_auth_headers)).status_code == 401
    response = await client.post(LOGIN, json={"username": admin_user.username, "password": "a-new-password"})
    assert response.status_code == 200
