import pytest

from app.routers.v1.pairing import limits, pending


@pytest.mark.asyncio
async def test_tv_pairing(client, admin_auth_headers, monkeypatch):
    limits.clear()
    url = "/api/v1/auth/tv"
    ticket = (await client.post(url + "/start", json={"name": "Living room"})).json()
    code = {"code": ticket["code"]}
    assert (await client.post(url + "/approve", json=code)).status_code == 401
    assert (await client.post(url + "/preview", json=code, headers=admin_auth_headers)).json() == {
        "name": "Living room"
    }
    assert (await client.post(url + "/approve", json=code, headers=admin_auth_headers)).status_code == 204
    assert (await client.post(url + "/approve", json=code, headers=admin_auth_headers)).status_code == 404
    assert (await client.post(url + "/poll", json={**ticket, "secret": "a" * 43})).status_code == 410
    tokens = (await client.post(url + "/poll", json=ticket)).json()
    assert (await client.post(url + "/poll", json=ticket)).status_code == 410
    refreshed = (await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).json()
    tv = {"Authorization": "Bearer " + refreshed["access_token"]}
    profile = (await client.get("/api/v1/users/me", headers=admin_auth_headers)).json()
    assert (await client.post("/api/v1/dashboard/segments/items/1", headers=tv)).status_code == 403
    identity = await client.get("/api/v1/users/me/identity", headers=tv)
    assert identity.status_code == 200
    assert identity.json() == {key: profile[key] for key in ("username", "profile_image_url")}
    assert (await client.get("/api/v1/users/me", headers=tv)).status_code == 403
    avatar = f"/api/v1/users/{profile['id']}/profile-image"
    assert (await client.get(avatar, headers=tv)).status_code == 404  # No image uploaded.
    assert (await client.get("/api/v1/users/999999/profile-image", headers=tv)).status_code == 403
    assert (await client.get("/api/v1/libraries", headers=tv)).status_code == 200
    assert (await client.get(url + "/devices", headers=tv)).status_code == 403
    assert (await client.get("/api/v1/dashboard/libraries", headers=tv)).status_code == 403
    for path in ("issues", "announcements", "community/accounts"):
        assert (await client.get(f"/api/v1/dashboard/{path}", headers=tv)).status_code == 403
    for path in ("announcements", "users/me/issues"):
        assert (await client.get(f"/api/v1/{path}", headers=tv)).status_code == 200
    assert (await client.get("/api/v1/users/me/watchlist-page", headers=tv)).status_code == 200
    assert (await client.put("/api/v1/users/me/watchlist/999999", headers=tv)).status_code == 404
    assert (await client.put("/api/v1/profile/ratings/999999", headers=tv, json={"stars": 3})).status_code == 404
    from unittest.mock import AsyncMock

    from app.services.metadata.providers import TMDB

    monkeypatch.setattr(TMDB, "get", AsyncMock(return_value={"results": []}))
    for endpoint in ("profile/activity", "profile/search?q=test", "discovery/search?q=test"):
        assert (await client.get("/api/v1/" + endpoint, headers=tv)).status_code == 200
    skip = "/api/v1/profile/skipping"
    assert (await client.get(skip, headers=tv)).json()["intro"] == "ask"
    assert (await client.put(skip, headers=tv, json={"intro": "off"})).status_code == 200
    assert (await client.get("/api/v1/dashboard/segments", headers=tv)).status_code == 403
    tastes = await client.get("/api/v1/profile/tastes", headers=tv)
    assert tastes.status_code == 200
    assert (await client.put("/api/v1/profile/tastes", headers=tv, json=tastes.json())).status_code == 200
    for endpoint in ("people/0", "discovery/movie/0", "discovery/series/0"):
        assert (await client.get("/api/v1/" + endpoint, headers=tv)).status_code == 404
    assert (await client.patch("/api/v1/users/me", headers=tv, json={"username": "denied"})).status_code == 403
    assert (await client.get("/api/v1/users/me/followed", headers=tv)).status_code == 403
    devices = (await client.get(url + "/devices", headers=admin_auth_headers)).json()
    assert devices[0]["name"] == "Living room"
    assert (await client.delete(url + "/devices/" + devices[0]["id"], headers=admin_auth_headers)).status_code == 204
    assert (await client.get("/api/v1/libraries", headers=tv)).status_code == 401
    expired = (await client.post(url + "/start", json={"name": "Expired"})).json()
    pending[expired["code"]].expires = 0
    assert (await client.post(url + "/poll", json=expired)).status_code == 410


async def test_poll_waits_for_explicit_approval_and_throttles(client):
    limits.clear()
    url = "/api/v1/auth/tv"
    ticket = (await client.post(url + "/start", json={"name": "Test TV"})).json()
    try:
        assert (await client.post(url + "/poll", json=ticket)).json() is None
        assert (await client.post(url + "/poll", json=ticket)).status_code == 429
    finally:
        pending.pop(ticket["code"], None)


async def test_tv_logout_revokes_rotated_token(client, admin_auth_headers):
    limits.clear()
    url = "/api/v1/auth/tv"
    ticket = (await client.post(url + "/start", json={"name": "Bedroom"})).json()
    await client.post(url + "/approve", json={"code": ticket["code"]}, headers=admin_auth_headers)
    tokens = (await client.post(url + "/poll", json=ticket)).json()
    rotated = (await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).json()
    tv = {"Authorization": "Bearer " + rotated["access_token"]}
    body = {"refresh_token": rotated["refresh_token"]}
    assert (await client.post("/api/v1/auth/logout", json=body)).status_code == 401
    assert (await client.get(url + "/devices", headers=tv)).status_code == 403
    assert (await client.post("/api/v1/auth/logout", json=body, headers=tv)).status_code == 204
    assert (await client.get("/api/v1/libraries", headers=tv)).status_code == 401
    assert (await client.post("/api/v1/auth/refresh", json=body)).status_code == 401
    assert (await client.get(url + "/devices", headers=admin_auth_headers)).json() == []


@pytest.mark.asyncio
async def test_switching_login_method_retires_only_the_devices_own_ticket(client, admin_auth_headers):
    limits.clear()
    url = "/api/v1/auth/pairing"
    ticket = (await client.post(url + "/start", json={"name": "TV"})).json()
    code = {"code": ticket["code"]}
    await client.post(url + "/cancel", json={**code, "secret": "a" * 43})
    assert (await client.post(url + "/preview", json=code, headers=admin_auth_headers)).status_code == 200
    assert (await client.post(url + "/cancel", json=ticket)).status_code == 204
    assert (await client.post(url + "/approve", json=code, headers=admin_auth_headers)).status_code == 404
    assert (await client.post(url + "/poll", json=ticket)).status_code == 410
