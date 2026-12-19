"""User profile endpoints (authenticated users)."""

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_active_user
from app.models import User, UserSchema, UserUpdate
from app.services.accounts import change_password, commit_account_changes, ensure_identity_available
from app.services.profile_images import delete_profile_image, save_profile_image

router = APIRouter(prefix="/api/v1/users", tags=["users"])


class ViewerIdentity(BaseModel):
    username: str
    profile_image_url: str | None


@router.get("/me/identity")
async def get_viewer_identity(current_user: Annotated[User, Depends(get_current_active_user)]) -> ViewerIdentity:
    """Return only the name and avatar displayed in the viewer menu."""
    return ViewerIdentity(username=current_user.username, profile_image_url=current_user.profile_image_url)


@router.get("/me", response_model=UserSchema)
async def get_current_user_info(
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> User:
    """Get current user's information.

    Args:
        current_user: The authenticated user

    Returns:
        Current user's profile
    """
    return current_user


@router.get("/{user_id}/profile-image")
async def get_profile_image(
    user_id: int,
    _current_user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> FileResponse:
    """Serve a user profile image to authenticated users."""
    user = await session.get(User, user_id)
    if not user or not user.profile_image_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile image not found")
    if not (await asyncio.to_thread(Path(user.profile_image_path).exists)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile image not found")

    return FileResponse(
        user.profile_image_path,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.put("/me/profile-image", response_model=UserSchema)
async def upload_current_user_profile_image(
    current_user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    image: Annotated[UploadFile, File()],
) -> User:
    """Upload or replace the current user's profile image."""
    previous_image_path = current_user.profile_image_path
    current_user.profile_image_path = await save_profile_image(current_user.id, image)
    await session.commit()
    await session.refresh(current_user)
    delete_profile_image(previous_image_path)
    return current_user


@router.delete("/me/profile-image", response_model=UserSchema)
async def delete_current_user_profile_image(
    current_user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Remove the current user's profile image."""
    previous_image_path = current_user.profile_image_path
    current_user.profile_image_path = None
    await session.commit()
    await session.refresh(current_user)
    delete_profile_image(previous_image_path)
    return current_user


@router.patch("/me", response_model=UserSchema)
async def update_current_user(
    user_update: UserUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Update current user's information.

    Args:
        user_update: User update data
        current_user: The authenticated user
        session: Database session

    Returns:
        Updated user profile
    """
    if user_update.username is not None:
        await ensure_identity_available(session, username=user_update.username, exclude_user_id=current_user.id)
        current_user.username = user_update.username

    if user_update.password is not None:
        await change_password(
            session,
            current_user,
            user_update.password,
            current_password=user_update.current_password,
            require_current=True,
        )

    if user_update.language is not None:
        current_user.language = user_update.language

    for field in ("preferred_audio_language", "preferred_subtitle_language"):
        if field in user_update.model_fields_set:
            setattr(current_user, field, getattr(user_update, field))
    if user_update.prefer_sdh is not None:
        current_user.prefer_sdh = user_update.prefer_sdh
    if user_update.subtitle_mode is not None:
        current_user.subtitle_mode = user_update.subtitle_mode
    if user_update.autoplay_next_episode is not None:
        current_user.autoplay_next_episode = user_update.autoplay_next_episode

    await commit_account_changes(session)
    await session.refresh(current_user)

    return current_user
