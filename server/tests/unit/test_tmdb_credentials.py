"""Distributed installations resolve TMDB authentication without local configuration."""

from unittest.mock import AsyncMock

import pytest

from app.routers.v1.metadata import providers
from app.services.metadata.credentials import DEFAULT_TMDB_TOKEN, tmdb_token
from app.services.metadata.providers import TMDB


@pytest.mark.parametrize("override", [None, "", "   "])
async def test_fresh_install_uses_bundled_read_token(monkeypatch, override):
    monkeypatch.delenv("FERELIX_TMDB_TOKEN", raising=False)
    if override is not None:
        monkeypatch.setenv("FERELIX_TMDB_TOKEN", override)
    http = AsyncMock()
    http.json.return_value = {"id": 603}
    await TMDB(http).get("movie/603", language="fr-FR")
    assert http.json.call_args.kwargs["headers"] == {"Authorization": f"Bearer {DEFAULT_TMDB_TOKEN}"}
    assert "api_key=" not in http.json.call_args.args[0]
    status = await providers()
    assert status.tmdb_configured
    assert DEFAULT_TMDB_TOKEN not in status.model_dump_json()


@pytest.mark.parametrize("override", ["custom-read-token", "a" * 32])
async def test_admin_override_takes_precedence(monkeypatch, override):
    monkeypatch.setenv("FERELIX_TMDB_TOKEN", f" {override} ")
    assert tmdb_token() == override
    http = AsyncMock()
    http.json.return_value = {"id": 603}
    await TMDB(http).get("movie/603")
    url = http.json.call_args.args[0]
    if len(override) == 32:
        assert f"api_key={override}" in url
        assert http.json.call_args.kwargs["headers"] is None
    else:
        assert http.json.call_args.kwargs["headers"] == {"Authorization": f"Bearer {override}"}
