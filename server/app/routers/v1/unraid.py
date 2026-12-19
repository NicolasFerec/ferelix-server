"""The browser returns from Unraid without a bearer token. Only the initiating admin can finish."""

import asyncio
import os
import secrets
import time
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import require_admin
from app.models import User
from app.services import unraid

router = APIRouter(prefix="/api/v1/unraid", tags=["Unraid"])
Admin = Annotated[User, Depends(require_admin)]
Session = Annotated[AsyncSession, Depends(get_session)]


class Status(BaseModel):
    detected: bool
    managed: bool
    connected: bool
    nas: str


class Start(BaseModel):
    nas: str = Field(max_length=512)


class Ticket(BaseModel):
    state: str
    verifier: str


@dataclass
class Pending:
    owner: tuple[int, int, str | None]
    nas: str
    verifier: str
    expires: float
    browser: str
    key: str | None = None


# Ferelix runs one API worker. Never persist an unverified key.
pending: dict[str, Pending] = {}
lock = asyncio.Lock()


def owner(admin: User, session: AsyncSession) -> tuple[int, int, str | None]:
    return admin.id, admin.credentials_version, session.info.get("sid")


def require_available() -> None:
    if not unraid.detected() or os.getenv("FERELIX_UNRAID_URL"):
        raise HTTPException(409, "Unraid authorization unavailable")


@router.get("")
async def status(admin: Admin) -> Status:
    detected = unraid.detected()
    managed = bool(os.getenv("FERELIX_UNRAID_URL"))
    try:
        saved = await asyncio.to_thread(unraid.read) if detected and not managed else None
    except unraid.DELIVERY_ERRORS:
        saved = None
    return Status(detected=detected, managed=managed, connected=bool(saved), nas=saved[0] if saved else "")


@router.post("/start")
async def start(data: Start, admin: Admin, session: Session, response: Response, request: Request) -> Ticket:
    require_available()
    try:
        nas = unraid.origin(data.nas)
    except ValueError:
        raise HTTPException(422, "Expected HTTPS origin") from None
    user = owner(admin, session)
    for state, entry in list(pending.items()):
        if entry.owner == user or entry.expires <= time.monotonic():
            pending.pop(state)
    if len(pending) >= 64:
        raise HTTPException(429, "Too many pending requests")
    ticket = Ticket(state=secrets.token_urlsafe(32), verifier=secrets.token_urlsafe(32))
    # A forwarded authorization URL must not let a different browser supply the key.
    browser = secrets.token_urlsafe(32)
    response.set_cookie(
        "ferelix_unraid",
        browser,
        max_age=600,
        path="/api/v1/unraid/return",
        httponly=True,
        samesite="lax",
        secure=request.url.hostname != "localhost",
    )
    response.headers["Cache-Control"] = "no-store"
    pending[ticket.state] = Pending(user, nas, ticket.verifier, time.monotonic() + 600, browser)
    asyncio.get_running_loop().call_later(600, pending.pop, ticket.state, None)
    return ticket


@router.get("/return", include_in_schema=False)
async def callback(request: Request) -> RedirectResponse:
    # Do not render HTML, load assets or forward the query to the SPA.
    params = request.query_params
    entry = pending.get(params.get("state", ""))
    key = params.get("api_key", "")
    browser = request.cookies.get("ferelix_unraid", "")
    if (
        entry
        and entry.key is None
        and entry.expires > time.monotonic()
        and secrets.compare_digest(entry.browser.encode(), browser.encode())
    ):
        entry.key = (
            key if not params.get("error") and 0 < len(key) <= 4096 and key.isascii() and key.isprintable() else ""
        )
    return RedirectResponse(
        "/dashboard/settings?unraid=return#unraid",
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/finish", status_code=204)
async def finish(ticket: Ticket, admin: Admin, session: Session) -> None:
    require_available()
    async with lock:
        entry = pending.get(ticket.state)
        if (
            not entry
            or entry.expires <= time.monotonic()
            or entry.owner != owner(admin, session)
            or not secrets.compare_digest(entry.verifier.encode(), ticket.verifier.encode())
        ):
            raise HTTPException(409, "Unknown or expired authorization")
        pending.pop(ticket.state)
        if entry.key is None:
            raise HTTPException(409, "Incomplete authorization")
        if not entry.key:
            raise HTTPException(403, "Authorization cancelled")
        try:
            await unraid.send(entry.nas + "/graphql", entry.key, test=True)
            await asyncio.to_thread(unraid.save, entry.nas, entry.key)
        except unraid.DELIVERY_ERRORS:
            raise HTTPException(502, "Unraid notification test or storage failed") from None


@router.delete("", status_code=204)
async def disconnect(admin: Admin) -> None:
    require_available()
    async with lock:
        pending.clear()
        await asyncio.to_thread(unraid.CONFIG.unlink, missing_ok=True)
