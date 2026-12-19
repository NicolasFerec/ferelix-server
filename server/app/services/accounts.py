"""Shared account invariants for self-service and administrator mutations."""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import RefreshToken, User


async def ensure_identity_available(
    session: AsyncSession, *, username: str, exclude_user_id: int | None = None
) -> None:
    query = select(User.id).where(User.username_normalized == username.strip().casefold())
    if exclude_user_id is not None:
        query = query.where(User.id != exclude_user_id)
    with session.no_autoflush:
        if await session.scalar(query) is not None:
            raise HTTPException(400, "Username already in use")


def temporary_expiry() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=24)


async def commit_account_changes(session: AsyncSession) -> None:
    """Translate a DB uniqueness race into a usable conflict response."""
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Username already in use") from exc


async def flush_account_changes(session: AsyncSession) -> None:
    """Keep pending identity changes in the password transaction, including conflicts."""
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Username already in use") from exc


async def change_password(
    session: AsyncSession,
    user: User,
    password: str,
    *,
    current_password: str | None = None,
    require_current: bool = False,
    temporary: bool = False,
    recovery_id: str | None = None,
) -> None:
    if require_current:
        if current_password is None:
            raise HTTPException(status_code=400, detail="Current password is required")
        if user.password != current_password:
            raise HTTPException(status_code=400, detail="Current password is incorrect")

    await flush_account_changes(session)

    # Compare-and-swap makes concurrent changes based on an old credential fail.
    # Every existing access/refresh/media token is tied to this version.
    conditions = [User.id == user.id, User.credentials_version == user.credentials_version]
    if recovery_id:
        conditions.append(User.recovery_id == recovery_id)
    version = await session.scalar(
        update(User)
        .where(*conditions)
        .values(
            password=password,
            temporary_until=temporary_expiry() if temporary else None,
            recovery_id=None,
            credentials_version=User.credentials_version + 1,
            updated_at=datetime.now(UTC).replace(tzinfo=None),
        )
        .returning(User.credentials_version)
        .execution_options(synchronize_session=False)
    )
    if version is None:
        raise HTTPException(status_code=409, detail="Credentials changed; sign in again before retrying")
    await session.execute(delete(RefreshToken).where(RefreshToken.user_id == user.id))
    await session.refresh(user)
