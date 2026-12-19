"""Authentication endpoints for user registration, login, and token refresh."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_active_user, get_current_user, require_admin
from app.models import RefreshToken, User, UserCreate, UserSchema
from app.models.refresh_token import DeviceSession
from app.services.accounts import change_password, commit_account_changes, ensure_identity_available, temporary_expiry
from app.services.auth import (
    hash_token,
    verify_token,
)
from app.services.devices import Installation, TokenResponse, issue_tokens, revoke_device
from app.services.recovery import allow_request, request_recovery

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])


class LoginRequest(Installation):
    """Request schema for user login."""

    username: str
    password: str
    new_password: str | None = Field(default=None, min_length=1, max_length=1024)
    device_info: str | None = Field(default=None, max_length=128)


class RefreshRequest(BaseModel):
    """Request schema for token refresh."""

    refresh_token: str


@router.post(
    "/register",
    response_model=UserSchema,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def register(
    user_data: UserCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Register a new user account.

    Args:
        user_data: User registration data
        session: Database session

    Returns:
        The created user (without password)

    Raises:
        HTTPException: If username already exists
    """
    await ensure_identity_available(session, username=user_data.username)

    # Create new user
    new_user = User(
        username=user_data.username,
        temporary_until=temporary_expiry() if user_data.temporary_password else None,
        password=user_data.password,
        is_admin=False,
        is_active=True,
        language=user_data.language,
    )

    session.add(new_user)
    await commit_account_changes(session)
    await session.refresh(new_user)

    return new_user


@router.post("/login", response_model=TokenResponse)
async def login(
    login_data: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Authenticate user and return access + refresh tokens.

    Args:
        login_data: Login credentials
        session: Database session

    Returns:
        Access token, refresh token, and user info

    Raises:
        HTTPException: If credentials are invalid
    """
    # Get user by username (case-insensitive)
    user = await session.scalar(select(User).where(User.username_normalized == login_data.username.strip().casefold()))

    if not user or user.password != login_data.password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user account",
        )

    if login_data.device_info and login_data.device_info.startswith("tv:"):
        raise HTTPException(422, "Reserved device identifier")
    if user.temporary_until is not None:
        if user.temporary_until <= datetime.now(UTC).replace(tzinfo=None):
            raise HTTPException(401, "Incorrect username or password")
        if not login_data.new_password:
            raise HTTPException(428, "Password change required")
        if login_data.new_password == login_data.password:
            raise HTTPException(400, "Choose a different password")
        await change_password(session, user, login_data.new_password)
    elif login_data.new_password is not None:
        raise HTTPException(409, "Sign in again")
    return await issue_tokens(user, session, login_data.device_info, login_data)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    refresh_data: RefreshRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Refresh access token using refresh token.

    Args:
        refresh_data: Refresh token
        session: Database session

    Returns:
        New access token, new refresh token, and user info

    Raises:
        HTTPException: If refresh token is invalid or expired
    """
    # Verify refresh token
    payload = verify_token(refresh_data.refresh_token, token_type="refresh")
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id_str = payload.get("sub")
    if user_id_str is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )
    user_id = int(user_id_str)

    # Get user
    user = await session.get(User, user_id)
    if not user or not user.is_active or payload.get("cv", 0) != user.credentials_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    # Verify refresh token exists in database
    hashed = hash_token(refresh_data.refresh_token)
    stored_token = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.user_id == user_id,
            RefreshToken.token == hashed,
            RefreshToken.expires_at > datetime.now(UTC),
        )
    )

    if not stored_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token not found or expired",
        )

    # Claim the old token atomically; concurrent refreshes must not both succeed.
    consumed = await session.execute(
        delete(RefreshToken)
        .where(RefreshToken.id == stored_token.id, RefreshToken.token == hashed)
        .returning(RefreshToken.id)
    )
    if consumed.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token already used")

    device = (
        await session.get(DeviceSession, stored_token.device_session_id, populate_existing=True)
        if stored_token.device_session_id
        else None
    )
    if not device or device.revoked_at or device.user_id != user_id:
        raise HTTPException(401, "Session revoked")
    return await issue_tokens(user, session, None, Installation(), device=device)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    refresh_data: RefreshRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Logout user by revoking refresh token.

    Args:
        refresh_data: Refresh token to revoke
        current_user: Currently authenticated user
        session: Database session
    """
    # Delete refresh token from database
    hashed = hash_token(refresh_data.refresh_token)
    result = await session.execute(
        select(RefreshToken).where(
            RefreshToken.user_id == current_user.id,
            RefreshToken.token == hashed,
        )
    )
    token = result.scalar_one_or_none()
    # Revoke the authenticated session even if another tab just rotated its refresh token.
    if sid := session.info.get("sid"):
        if token and token.device_session_id != sid:
            raise HTTPException(403, "Different device")
        await revoke_device(session, current_user.id, sid)
    elif token and token.device_session_id:
        await revoke_device(session, current_user.id, token.device_session_id)


class ConnectedDevice(BaseModel):
    id: str
    name: str
    device_type: str
    last_seen_at: datetime
    current: bool


class Confirmation(BaseModel):
    password: str


@router.get("/devices")
async def devices(
    user: Annotated[User, Depends(get_current_active_user)], session: Annotated[AsyncSession, Depends(get_session)]
) -> list[ConnectedDevice]:
    rows = await session.scalars(
        select(DeviceSession)
        .join(RefreshToken, RefreshToken.device_session_id == DeviceSession.id)
        .where(
            DeviceSession.user_id == user.id,
            DeviceSession.revoked_at.is_(None),
            RefreshToken.expires_at > datetime.now(UTC),
        )
        .order_by(DeviceSession.last_seen_at.desc())
    )
    return [
        ConnectedDevice(
            id=d.id,
            name=d.device_name,
            device_type=d.device_type,
            last_seen_at=d.last_seen_at.replace(tzinfo=UTC),
            current=d.id == session.info.get("sid"),
        )
        for d in rows
    ]


@router.delete("/devices/{device_id}", status_code=204)
async def remove_device(
    device_id: str,
    user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    confirmation: Confirmation | None = None,
) -> None:
    if (
        session.info.get("viewer")
        and device_id != session.info.get("sid")
        and (not confirmation or user.password != confirmation.password)
    ):
        raise HTTPException(403, "Password required")
    await revoke_device(session, user.id, device_id)


class ForgotPassword(BaseModel):
    username: str = Field(min_length=1, max_length=255)


@router.post("/forgot-password", status_code=202)
async def forgot_password(data: ForgotPassword, request: Request, background: BackgroundTasks) -> None:
    """Respond before the lookup, including for missing, inactive and rate-limited accounts."""
    if allow_request(request.client.host if request.client else "unknown"):
        background.add_task(request_recovery, data.username)
