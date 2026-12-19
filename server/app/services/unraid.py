"""Unraid notification delivery and local, server-owned credentials."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import tempfile
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.services.auth import SECRET_KEY

logger = logging.getLogger(__name__)
CONFIG = Path("/config/.unraid-notifications")
CIPHER = Fernet(base64.urlsafe_b64encode(hmac.digest(SECRET_KEY.encode(), b"ferelix/unraid/v1", hashlib.sha256)))


def detected() -> bool:
    return os.getenv("HOST_OS", "").casefold() == "unraid" or bool(os.getenv("FERELIX_UNRAID_URL"))


def origin(value: str) -> str:
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise ValueError from exc
    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.path != "/"
        or url.query
        or url.fragment
        or any(c in value for c in ("\\", "@", "%", " ", "?", "#"))
    ):
        raise ValueError
    return str(url).rstrip("/")


def save(nas: str, key: str) -> None:
    data = CIPHER.encrypt(json.dumps([origin(nas), key]).encode())
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False) as file:
        try:
            file.write(data)
            file.close()
            os.replace(file.name, CONFIG)
        finally:
            Path(file.name).unlink(missing_ok=True)


def read() -> tuple[str, str] | None:
    try:
        nas, key = json.loads(CIPHER.decrypt(CONFIG.read_bytes()))
        return origin(nas), key
    except FileNotFoundError:
        return None


async def send(endpoint: str, key: str, *, test: bool = False) -> None:
    url = httpx.URL(endpoint)
    if url.scheme != "https" or not url.host or url.userinfo or not key:
        raise ValueError
    message = {
        "title": "Ferelix",
        "subject": "Ferelix · Notifications" if test else "Ferelix · Account recovery",
        "description": "Unraid notifications connected."
        if test
        else "Open Ferelix as an administrator to review a password reset request.",
        "importance": "INFO",
    }
    async with asyncio.timeout(10), httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
        response = await client.post(
            url,
            headers={"x-api-key": key},
            json={
                "query": "mutation($input: NotificationData!) { createNotification(input: $input) { id } }",
                "variables": {"input": message},
            },
        )
        response.raise_for_status()
        body = response.json()
        if body.get("errors") or not body["data"]["createNotification"]["id"]:
            raise ValueError


DELIVERY_ERRORS = (
    OSError,
    ValueError,
    httpx.HTTPError,
    httpx.InvalidURL,
    KeyError,
    TypeError,
    AttributeError,
    InvalidToken,
)


async def notify() -> None:
    if not detected():
        return
    try:
        if url := os.getenv("FERELIX_UNRAID_URL"):
            key_path = Path(os.getenv("FERELIX_UNRAID_KEY_FILE", "/run/secrets/unraid_api_key"))
            key = (await asyncio.to_thread(key_path.read_text)).strip()
            await send(url, key)
        elif saved := await asyncio.to_thread(read):
            nas, key = saved
            await send(nas + "/graphql", key)
    except DELIVERY_ERRORS:
        logger.warning("Unraid notification failed. Check HTTPS endpoint and notification key permissions.")


def configure_locally() -> None:
    """Optional fallback when neither a secure browser callback nor SSH is available."""
    import sys
    from getpass import getpass

    if not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal.")

    if not detected() or os.getenv("FERELIX_UNRAID_URL"):
        raise SystemExit("Check HOST_OS=Unraid and remove any FERELIX_UNRAID_URL override first.")
    try:
        nas = origin(input("Unraid HTTPS origin: ").strip())
        key = getpass("Notification-only API key: ").strip()
        asyncio.run(send(nas + "/graphql", key, test=True))
        save(nas, key)
    except DELIVERY_ERRORS:
        raise SystemExit(
            "Check the Unraid HTTPS address, notification permission and configuration directory."
        ) from None
    print("Test notification sent. Ferelix is connected.")


if __name__ == "__main__":
    configure_locally()
