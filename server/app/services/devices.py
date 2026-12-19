"""One revocable grant per connected account and installation."""

import asyncio
import secrets
from datetime import UTC, datetime
from typing import Literal
from weakref import WeakValueDictionary

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import PlaybackSession, PlaybackSessionStatus, RefreshToken, TranscodingJob, User, UserSchema
from app.models.refresh_token import DeviceSession
from app.models.user import UserRole
from app.services.activity import playback_changed
from app.services.auth import create_access_token, create_refresh_token, hash_token
from app.services.transcoder import get_transcoder

# DirectPlay may hold a single HTTP range open for the entire film.
# The single API worker shares one signal across live ranges of each device.
_streams: WeakValueDictionary[str, asyncio.Event] = WeakValueDictionary()


def stream_signal(sid: str) -> asyncio.Event:
    return _streams.setdefault(sid, asyncio.Event())


class Installation(BaseModel):
    device_id: str | None = Field(default=None, min_length=1, max_length=128)
    device_type: Literal["web", "android_tv"] = "web"


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserSchema
    session_id: str
    scope: str


async def issue_tokens(
    user: User,
    session: AsyncSession,
    name: str | None,
    installation: Installation,
    *,
    paired: bool = False,
    device: DeviceSession | None = None,
) -> TokenResponse:
    if user.temporary_until is not None:
        raise HTTPException(403, "Password change required")
    if device is None:
        sid = secrets.token_hex(16)
        viewer = paired or installation.device_type == "android_tv"
        device = DeviceSession(
            id=sid,
            user_id=user.id,
            device_id=installation.device_id or secrets.token_hex(16),
            device_name=name or ("Android TV" if installation.device_type == "android_tv" else "Web"),
            device_type=installation.device_type,
            auth_method="qr" if paired else "password",
            scope="viewer" if viewer else "full",
        )
        session.add(device)
        await session.flush()
    claims = {"sub": str(user.id), "cv": user.credentials_version, "sid": device.id}
    info = device.device_name
    if device.scope == "viewer":
        claims["viewer"] = True
        if device.device_type == "android_tv":
            info = f"tv:{device.id}:{info}"
    refresh = create_refresh_token(claims)
    session.add(
        RefreshToken(
            user_id=user.id,
            token=hash_token(refresh),
            expires_at=datetime.max,
            device_info=info,
            device_session_id=device.id,
        )
    )
    await session.commit()
    profile = UserSchema.model_validate(user)
    if device.scope == "viewer":
        profile.is_admin = False
        profile.role = UserRole.READER
    return TokenResponse(
        access_token=create_access_token(claims),
        refresh_token=refresh,
        user=profile,
        session_id=device.id,
        scope=device.scope,
    )


async def revoke_device(session: AsyncSession, user_id: int, sid: str) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    owned_id = await session.scalar(
        update(DeviceSession)
        .where(DeviceSession.id == sid, DeviceSession.user_id == user_id)
        .values(revoked_at=now)
        .returning(DeviceSession.id)
    )
    if not owned_id:
        return
    await session.execute(
        delete(RefreshToken).where(RefreshToken.device_session_id == sid, RefreshToken.user_id == user_id)
    )
    owned = (PlaybackSession.device_session_id == sid, PlaybackSession.user_id == user_id)
    await session.execute(
        update(PlaybackSession)
        .where(*owned, PlaybackSession.status == PlaybackSessionStatus.ACTIVE)
        .values(status=PlaybackSessionStatus.ENDED, ended_at=now)
    )
    jobs = list(
        await session.scalars(
            select(TranscodingJob.id).where(
                TranscodingJob.session_id.in_(select(PlaybackSession.id).where(*owned)),
                TranscodingJob.status.in_(["pending", "running", "stopping"]),
            )
        )
    )
    await session.commit()
    if signal := _streams.get(sid):
        signal.set()
    playback_changed()
    failed = [job for job in jobs if not await get_transcoder().stop_job(job)]
    if failed:
        raise HTTPException(503, "Session revoked but encoder cleanup pending")
