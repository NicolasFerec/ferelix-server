"""Mounted behind the dashboard admin dependency."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import require_admin
from app.models import User
from app.services import unraid
from app.services.accounts import change_password

router = APIRouter(prefix="/recovery")
Session = Annotated[AsyncSession, Depends(get_session)]


class Notice(BaseModel):
    id: str
    username: str
    requested_at: datetime
    own_account: bool


class Inbox(BaseModel):
    requests: list[Notice]
    unraid: bool


class Reset(BaseModel):
    password: str = Field(min_length=16, max_length=1024)


def cutoff() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)


@router.get("")
async def inbox(session: Session, admin: Annotated[User, Depends(require_admin)]) -> Inbox:
    rows = await session.execute(
        select(User.id, User.username, User.recovery_id, User.recovery_at)
        .where(User.recovery_id.is_not(None), User.recovery_at > cutoff(), User.is_active)
        .order_by(User.recovery_at.desc())
    )
    return Inbox(
        unraid=unraid.detected(),
        requests=[
            Notice(id=key, username=name, requested_at=at.replace(tzinfo=UTC), own_account=uid == admin.id)
            for uid, name, key, at in rows
            if key is not None and at is not None
        ],
    )


@router.delete("/{key}", status_code=204)
async def ignore(key: str, session: Session) -> None:
    await session.execute(update(User).where(User.recovery_id == key).values(recovery_id=None))
    await session.commit()


@router.post("/{key}", status_code=204)
async def resolve(key: str, data: Reset, session: Session, admin: Annotated[User, Depends(require_admin)]) -> None:
    user = await session.scalar(
        select(User).where(User.recovery_id == key, User.recovery_at > cutoff(), User.is_active, User.id != admin.id)
    )
    if user is None:
        raise HTTPException(409, "Request no longer available")
    await change_password(session, user, data.password, temporary=True, recovery_id=key)
    await session.commit()
