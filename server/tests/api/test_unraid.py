import os
from unittest.mock import AsyncMock

import pytest

from app.routers.v1 import unraid as routes
from app.services import unraid

URL = "/api/v1/unraid"
NAS = "https://nas.example.org:8443"


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("HOST_OS", "Unraid")
    monkeypatch.delenv("FERELIX_UNRAID_URL", raising=False)
    monkeypatch.setattr(unraid, "CONFIG", tmp_path / "key")
    send = AsyncMock()
    monkeypatch.setattr(unraid, "send", send)
    monkeypatch.setattr(routes, "pending", {})
    return send


async def begin(client, headers):
    client.base_url = "https://test"
    result = await client.post(URL + "/start", headers=headers, json={"nas": NAS})
    assert result.status_code == 200
    return result.json()


async def test_connect_and_remove(isolate, client, admin_auth_headers, auth_headers):
    headers = admin_auth_headers
    ticket = await begin(client, headers)
    cookie = client.cookies.get("ferelix_unraid")
    client.cookies.clear()
    await client.get(URL + "/return", params={"state": ticket["state"], "api_key": "wrong-browser"})
    assert routes.pending[ticket["state"]].key is None
    client.cookies.set("ferelix_unraid", cookie)
    callback = await client.get(URL + "/return", params={"state": ticket["state"], "api_key": "private-data"})
    assert callback.status_code == 303
    assert callback.headers["location"] == "/dashboard/settings?unraid=return#unraid"
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert not unraid.CONFIG.exists()
    # Do not let a second callback substitute a different credential.
    await client.get(URL + "/return", params={"state": ticket["state"], "api_key": "other"})
    assert (await client.post(URL + "/finish", headers=auth_headers, json=ticket)).status_code == 403
    bad = dict(ticket, verifier="wrong")
    assert (await client.post(URL + "/finish", headers=headers, json=bad)).status_code == 409
    assert (await client.post(URL + "/finish", headers=headers, json=ticket)).status_code == 204
    isolate.assert_awaited_once_with(NAS + "/graphql", "private-data", test=True)
    assert b"private-data" not in unraid.CONFIG.read_bytes()
    if os.name == "posix":
        assert unraid.CONFIG.stat().st_mode & 0o777 == 0o600
    assert (await client.post(URL + "/finish", headers=headers, json=ticket)).status_code == 409
    status = (await client.get(URL, headers=headers)).json()
    assert status == {"detected": True, "managed": False, "connected": True, "nas": NAS}
    await unraid.notify()
    isolate.assert_awaited_with(NAS + "/graphql", "private-data")
    assert (await client.delete(URL, headers=auth_headers)).status_code == 403
    assert (await client.delete(URL, headers=headers)).status_code == 204
    assert not unraid.CONFIG.exists()


async def test_expiry_denial_and_failed_probe(isolate, client, admin_auth_headers):
    headers = admin_auth_headers
    ticket = await begin(client, headers)
    routes.pending[ticket["state"]].expires = 0
    assert (await client.post(URL + "/finish", headers=headers, json=ticket)).status_code == 409
    ticket = await begin(client, headers)
    await client.get(URL + "/return", params={"state": ticket["state"], "error": "access_denied"})
    assert (await client.post(URL + "/finish", headers=headers, json=ticket)).status_code == 403
    isolate.assert_not_awaited()
    unraid.save(NAS, "old-key")
    ticket = await begin(client, headers)
    await client.get(URL + "/return", params={"state": ticket["state"], "api_key": "new-key"})
    isolate.side_effect = ValueError("new-key")
    result = await client.post(URL + "/finish", headers=headers, json=ticket)
    assert result.status_code == 502 and "new-key" not in result.text
    assert unraid.read() == (NAS, "old-key")


async def test_restrict_start(client, admin_auth_headers, auth_headers, monkeypatch):
    headers = admin_auth_headers
    assert (await client.post(URL + "/start", headers=auth_headers, json={"nas": NAS})).status_code == 403
    for value in ("http://nas", "https://user:pass@nas", "https://nas/path", "https://nas?token=leak"):
        assert (await client.post(URL + "/start", headers=headers, json={"nas": value})).status_code == 422
    monkeypatch.setenv("FERELIX_UNRAID_URL", NAS + "/graphql")
    assert (await client.post(URL + "/start", headers=headers, json={"nas": NAS})).status_code == 409
    assert (await client.get(URL, headers=headers)).json()["managed"]


async def test_localhost_tunnel(client, admin_auth_headers):
    client.base_url = "http://localhost:18659"
    result = await client.post(URL + "/start", headers=admin_auth_headers, json={"nas": NAS})
    ticket = result.json()
    await client.get(URL + "/return", params={"state": ticket["state"], "api_key": "test-key"})
    assert (await client.post(URL + "/finish", headers=admin_auth_headers, json=ticket)).status_code == 204
    assert unraid.read() == (NAS, "test-key")


def test_local_console(isolate, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: NAS)
    monkeypatch.setattr("getpass.getpass", lambda prompt: "console-key")
    unraid.configure_locally()
    isolate.assert_awaited_once_with(NAS + "/graphql", "console-key", test=True)
    assert unraid.read() == (NAS, "console-key")
