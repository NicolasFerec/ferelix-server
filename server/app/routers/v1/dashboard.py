"""Dashboard API endpoints for admin management (v1 with router-level authentication)."""

import asyncio
import os
import shlex
from datetime import UTC, datetime
from typing import Annotated

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.database import get_session
from app.dependencies import get_scheduler, require_admin
from app.models import (
    Artwork,
    Library,
    LibraryCreate,
    LibrarySchema,
    LibraryUpdate,
    MediaFile,
    MediaItem,
    MediaItemFile,
    PlaybackSession,
    PlaybackSessionStatus,
    RecommendationRow,
    RecommendationRowCreate,
    RecommendationRowSchema,
    RecommendationRowUpdate,
    RefreshToken,
    Settings,
    SettingsSchema,
    SettingsUpdate,
    TranscodingJob,
    User,
    UserCreate,
    UserRole,
    UserSchema,
    UserUpdate,
)
from app.models.library import LibraryFolder
from app.models.metadata import ItemCardSchema
from app.routers.v1 import recovery
from app.services import windows_native
from app.services.accounts import change_password, commit_account_changes, ensure_identity_available, temporary_expiry
from app.services.activity import playback_changed
from app.services.catalogue import recommendation_cards
from app.services.catalogue_filters import CatalogueRow
from app.services.directory_browser import DirectoryItem, browse_directory_items
from app.services.item_catalogue import artwork_url
from app.services.jobs import (
    JobExecutionRecord,
    JobState,
    get_job_history,
    get_job_state,
    get_job_states,
)
from app.services.library_paths import library_roots, normalized_paths, paths_conflict
from app.services.library_storage import ImageUsage, image_usage
from app.services.library_watch import libraries_changed
from app.services.log_window import LogWindow, LogWindowQuery, read_window
from app.services.logging_config import LogsConfigResponse, LogsResponse, logs_config, read_logs, tail_logs
from app.services.metadata_jobs import misplaced_episode
from app.services.profile_images import delete_profile_image, save_profile_image
from app.services.recommendation_row import validate_filter_criteria
from app.services.scanner import schedule_library_scan
from app.services.storage_health import StorageVolume, storage_health
from app.services.transcoder import get_transcoder
from app.services.transcoding.hardware import HardwareAccelerationStatus
from app.services.transcoding.scheduling import GpuSnapshot

# Router with admin-only security at the router level
router = APIRouter(
    prefix="/api/v1/dashboard",
    tags=["dashboard"],
    dependencies=[Depends(require_admin)],
)
router.include_router(windows_native.router)
router.include_router(recovery.router)


# ============================================================================
# Library Management Endpoints
# ============================================================================


class ScanIssue(BaseModel):
    path: str
    error: str


class DashboardLibrary(LibrarySchema):
    scan_error_count: int = 0
    scan_issues: list[ScanIssue] = Field(default_factory=list)
    suspected_episodes: int = 0
    title_count: int = 0


@router.get("/libraries", response_model=list[DashboardLibrary])
async def get_libraries(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[DashboardLibrary]:
    """Get all libraries (admin only - includes disabled libraries).

    Args:
        session: Database session

    Returns:
        List of all libraries (including disabled)
    """
    roots = library_roots()
    prefix = func.rtrim(roots.c.path, os.sep).concat(os.sep)
    in_library = (
        select(roots.c.id)
        .where(
            roots.c.id == MediaItem.metadata_library_id,
            func.substr(MediaFile.file_path, 1, func.length(prefix)) == prefix,
        )
        .exists()
    )
    titles = dict(
        (
            await session.execute(
                select(
                    MediaItem.metadata_library_id,
                    func.count(func.distinct(func.coalesce(MediaItem.series_id, MediaItem.id))),
                )
                .join(MediaItemFile, MediaItemFile.item_id == MediaItem.id)
                .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
                .where(
                    in_library,
                    MediaItem.kind.in_(("movie", "episode")),
                    MediaFile.deleted_at.is_(None),
                    MediaFile.trailer_for.is_(None),
                )
                .group_by(MediaItem.metadata_library_id)
            )
        )
        .tuples()
        .all()
    )
    counts = dict(
        (
            await session.execute(
                select(Library.id, func.count(MediaItem.id.distinct()))
                .join(MediaItem, MediaItem.metadata_library_id == Library.id)
                .join(MediaItemFile, MediaItemFile.item_id == MediaItem.id)
                .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
                .where(in_library, misplaced_episode(), MediaFile.deleted_at.is_(None), MediaFile.trailer_for.is_(None))
                .group_by(Library.id)
            )
        )
        .tuples()
        .all()
    )
    # Failed files may not yet be linked to a catalogue item.
    failures = (
        select(
            roots.c.id.label("library_id"),
            MediaFile.file_path,
            MediaFile.scan_error,
            func.count().over(partition_by=roots.c.id).label("total"),
            func
            .row_number()
            .over(partition_by=roots.c.id, order_by=MediaFile.last_scan_attempt_at.desc())
            .label("rank"),
        )
        .select_from(roots)
        .join(MediaFile, func.substr(MediaFile.file_path, 1, func.length(prefix)) == prefix)
        .where(MediaFile.scan_error.is_not(None), MediaFile.deleted_at.is_(None))
        .subquery()
    )
    issues: dict[int, list[ScanIssue]] = {}
    totals = {}
    for failure in await session.execute(select(failures).where(failures.c.rank <= 10).order_by(failures.c.rank)):
        totals[failure.library_id] = failure.total
        issues.setdefault(failure.library_id, []).append(ScanIssue(path=failure.file_path, error=failure.scan_error))
    return [
        DashboardLibrary.model_validate(row).model_copy(
            update={
                "scan_error_count": totals.get(row.id, 0),
                "scan_issues": issues.get(row.id, []),
                "title_count": titles.get(row.id, 0),
                "suspected_episodes": counts.get(row.id, 0),
            }
        )
        for row in await session.scalars(select(Library).order_by(Library.position.asc().nulls_last(), Library.id))
    ]


async def _library_paths(session: AsyncSession, values: list[str], library_id: int | None = None) -> list[str]:
    try:
        paths = await asyncio.to_thread(normalized_paths, values)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "Invalid or overlapping library folders") from exc
    roots = library_roots()
    query = select(roots.c.path)
    if library_id is not None:
        query = query.where(roots.c.id != library_id)
    existing = list(await session.scalars(query))
    if await asyncio.to_thread(paths_conflict, paths, existing):
        raise HTTPException(409, "Library path already exists")
    return paths


def _folders(paths: list[str]) -> list[LibraryFolder]:
    return [LibraryFolder(path=path, position=index) for index, path in enumerate(paths[1:])]


@router.post(
    "/libraries",
    response_model=LibrarySchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_library(
    library_data: LibraryCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> Library:
    """Add a new library path to scan (admin only).

    Args:
        library_data: Library path creation data
        session: Database session
        scheduler: APScheduler instance

    Returns:
        Created library path

    Raises:
        HTTPException: If path already exists
    """
    paths = await _library_paths(session, library_data.paths or [library_data.path or ""])
    library_path = Library(
        name=library_data.name,
        path=paths[0],
        folders=_folders(paths),
        library_type=library_data.library_type,
        enabled=library_data.enabled,
        watch_enabled=library_data.watch_enabled,
        metadata_locale=library_data.metadata_locale,
        metadata_refresh_days=library_data.metadata_refresh_days,
        metadata_export_nfo=library_data.metadata_export_nfo,
    )
    session.add(library_path)
    await session.commit()
    await session.refresh(library_path)

    # Automatically create "Recently Added" recommendation row for the new library
    recently_added_row = RecommendationRow(
        library_id=library_path.id,
        name="Recently Added in %LIBRARY_NAME%",
        filter_criteria={
            "catalogue": {"available_titles": True},
            "sort": "added",
            "limit": 20,
        },
        visible_on_homepage=True,
        visible_on_recommend=True,
        is_special=True,
    )
    session.add(recently_added_row)
    await session.commit()

    # Trigger scan for the newly created library
    schedule_library_scan(scheduler, library_path.id, library_path.name)

    libraries_changed()
    return library_path


@router.delete("/libraries/{library_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_library(
    library_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Remove a library (admin only).

    Args:
        library_id: Library ID
        session: Database session

    Raises:
        HTTPException: If library not found
    """
    library_path = await session.scalar(select(Library).where(Library.id == library_id))
    if not library_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    await session.delete(library_path)
    await session.commit()
    libraries_changed()


@router.patch("/libraries/{library_id}", response_model=LibrarySchema)
async def update_library(
    library_id: int,
    update_data: LibraryUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> Library:
    """Update a library (admin only).

    Args:
        library_id: Library ID
        update_data: Library update data
        session: Database session
        scheduler: APScheduler instance

    Returns:
        Updated library

    Raises:
        HTTPException: If library not found or library already exists
    """
    library_path = await session.scalar(select(Library).where(Library.id == library_id))
    if not library_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    if update_data.name is not None:
        library_path.name = update_data.name

    path_changed = False
    if update_data.paths is not None or update_data.path is not None:
        requested = update_data.paths or [update_data.path or "", *library_path.paths[1:]]
        paths = await _library_paths(session, requested, library_id)
        if paths != library_path.paths:
            library_path.path = paths[0]
            library_path.folders = _folders(paths)
            path_changed = True

    if update_data.library_type is not None:
        library_path.library_type = update_data.library_type

    if update_data.enabled is not None:
        library_path.enabled = update_data.enabled
    if update_data.watch_enabled is not None:
        library_path.watch_enabled = update_data.watch_enabled

    if update_data.metadata_refresh_days is not None:
        library_path.metadata_refresh_days = update_data.metadata_refresh_days

    metadata_changed = False
    for field in ("metadata_locale", "metadata_export_nfo"):
        value = getattr(update_data, field)
        if value is not None and value != getattr(library_path, field):
            setattr(library_path, field, value)
            metadata_changed = True

    session.add(library_path)
    await session.commit()
    await session.refresh(library_path)

    if metadata_changed:
        from app.services.item_catalogue import refresh_library_metadata

        await refresh_library_metadata(session, library_path)
        await session.commit()

    # Trigger scan if path was changed
    if path_changed:
        schedule_library_scan(scheduler, library_path.id, library_path.name)

    libraries_changed()
    return library_path


# ============================================================================
# Directory Browsing Endpoints
# ============================================================================


@router.get("/browse", response_model=list[DirectoryItem])
async def browse_directory(
    path: Annotated[str, Query(description="Directory path to browse")],
) -> list[DirectoryItem]:
    """Browse directories and files at a given path (admin only).

    Args:
        path: Directory path to browse

    Returns:
        List of directory items (directories first, then files)

    Raises:
        HTTPException: If path doesn't exist or is not accessible
    """
    return await asyncio.to_thread(browse_directory_items, path)


# ============================================================================
# Job Management Endpoints
# ============================================================================


class JobSchema(BaseModel):
    """Schema for job API responses."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    name_key: str
    last_run_time: datetime | None
    next_run_time: datetime | None
    interval_seconds: int | None = None
    daily_run_time: datetime | None = None
    running_since: datetime | None
    status: str
    error: str | None = None

    @classmethod
    def from_state(cls, state: JobState) -> JobSchema:
        return cls(
            id=state.id,
            name=state.fallback_name,
            name_key=state.name_key,
            last_run_time=state.last_run_time,
            next_run_time=state.next_run_time,
            interval_seconds=state.interval_seconds,
            daily_run_time=state.daily_run_time,
            running_since=state.running_since,
            status=state.status,
            error=state.error,
        )


class JobTriggerResponse(BaseModel):
    """Response schema for job trigger."""

    success: bool
    message: str


@router.post("/libraries/{library_id}/scan", response_model=JobTriggerResponse)
async def scan_library(
    library_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> JobTriggerResponse:
    """Trigger a scan for a specific library (returns immediately).

    Args:
        library_id: Library ID to scan
        session: Database session
        scheduler: APScheduler instance

    Returns:
        Job trigger response with job_id

    Raises:
        HTTPException: If library not found
    """
    # Verify library exists
    library_path = await session.get(Library, library_id)
    if not library_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    # Create one-off scan job with library name for display
    job_id = schedule_library_scan(scheduler, library_id, library_path.name)

    return JobTriggerResponse(
        success=True,
        message=f"Scan started for library {library_id}. Job ID: {job_id}",
    )


class JobExecutionSchema(BaseModel):
    """Schema for job execution history."""

    model_config = ConfigDict(from_attributes=True)

    execution_id: int
    job_id: str
    job_name: str
    name_key: str | None = None
    job_type: str
    started_at: datetime
    completed_at: datetime | None = None
    duration_seconds: float | None = None
    status: str
    error: str | None = None
    files_total: int | None = None
    files_processed: int | None = None

    @classmethod
    def from_record(cls, record: JobExecutionRecord) -> JobExecutionSchema:
        return cls(
            execution_id=record.execution_id,
            job_id=record.job_id,
            job_name=record.job_name,
            name_key=record.name_key,
            job_type=record.job_type,
            started_at=record.started_at,
            completed_at=record.completed_at,
            duration_seconds=record.duration_seconds,
            status=record.status,
            error=record.error,
            files_total=record.files_total,
            files_processed=record.files_processed,
        )


class StreamAccelerationSchema(BaseModel):
    """Detailed transcoding acceleration data for admins."""

    is_hardware: bool
    summary: str
    video_decode: str
    video_encode: str
    audio_encode: str | None = None
    device: str | None = None
    hw_output_format: str | None = None
    video_filters: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    ffmpeg_command: str | None = None


class StreamMediaTrackSchema(BaseModel):
    """Admin-friendly stream track detail."""

    label: str
    source_label: str
    target_label: str | None = None
    decision: str
    is_hardware: bool = False


class ActiveStreamSchema(BaseModel):
    """Admin view of an active playback/transcoding stream."""

    id: str
    user_id: int
    username: str
    media_file_id: int
    media_file_name: str | None = None
    media_file_path: str | None = None
    thumbnail_url: str | None = None
    duration: float | None = None
    play_method: str
    transcoding_type: str | None = None
    status: str
    is_buffering: bool = False
    title: str | None = None
    series_title: str | None = None
    year: int | None = None
    season_number: int | None = None
    episode_number: int | None = None
    poster_url: str | None = None
    is_paused: bool
    position_seconds: float
    progress_percent: float | None = None
    transcoding_job_id: str | None = None
    job_type: str | None = None
    job_status: str | None = None
    transcoded_duration: float | None = None
    current_fps: float | None = None
    current_bitrate: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    video: StreamMediaTrackSchema | None = None
    audio: StreamMediaTrackSchema | None = None
    subtitle: StreamMediaTrackSchema | None = None
    max_width: int | None = None
    max_height: int | None = None
    start_time: float | None = None
    started_at: datetime | None = None
    last_accessed_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    client_ip: str | None = None
    user_agent: str | None = None
    acceleration: StreamAccelerationSchema | None = None


@router.get("/jobs", response_model=list[JobSchema])
async def list_jobs(
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> list[JobSchema]:
    """List all scheduled jobs (admin only)."""

    return [JobSchema.from_state(state) for state in get_job_states(scheduler)]


@router.post("/jobs/{job_id}/trigger", response_model=JobTriggerResponse)
async def trigger_job(
    job_id: str,
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> JobTriggerResponse:
    """Manually trigger a scheduled job (admin only)."""

    job = scheduler.get_job(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found",
        )

    state = get_job_state(job_id)
    if state and state.status == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' is already running",
        )

    try:
        # Set next_run_time to now to trigger the job immediately
        # With event listeners set up, this will properly track job execution
        scheduler.modify_job(job_id, next_run_time=datetime.now(UTC))
        return JobTriggerResponse(
            success=True,
            message=f"Job '{job_id}' triggered successfully",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to trigger job: {e!s}",
        ) from e


@router.post("/jobs/{job_id}/cancel", response_model=JobTriggerResponse)
async def cancel_job(
    job_id: str,
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> JobTriggerResponse:
    """Cancel a running job (admin only).

    Args:
        job_id: Job ID to cancel
        scheduler: APScheduler instance

    Returns:
        Job trigger response

    Raises:
        HTTPException: If job not found or not running
    """
    from app.services.jobs import request_job_cancellation

    # Check if job exists in scheduler or has state
    state = get_job_state(job_id)
    if not state:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found",
        )

    if state.status != "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' is not running (status: {state.status})",
        )

    # Request cancellation
    success = request_job_cancellation(job_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to request cancellation for job '{job_id}'",
        )

    return JobTriggerResponse(
        success=True,
        message=f"Cancellation requested for job '{job_id}'",
    )


@router.get("/jobs/history", response_model=list[JobExecutionSchema])
async def get_job_history_endpoint(
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[JobExecutionSchema]:
    """Get recent executions newest first, optionally before an exclusive execution ID."""
    history = get_job_history(before=before, limit=limit)
    return [JobExecutionSchema.from_record(record) for record in history]


@router.get("/streams", response_model=list[ActiveStreamSchema])
async def list_active_streams(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ActiveStreamSchema]:
    """List active playback sessions across all users, including direct play."""
    series = aliased(MediaItem)
    result = await session.execute(
        select(
            PlaybackSession,
            MediaFile,
            User,
            TranscodingJob,
            MediaItem.title,
            MediaItem.release_date,
            MediaItem.season_number,
            MediaItem.episode_number,
            series.title,
            Artwork,
        )
        .outerjoin(MediaItem, MediaItem.id == PlaybackSession.item_id)
        .outerjoin(series, series.id == MediaItem.series_id)
        .outerjoin(Artwork, (Artwork.item_id == func.coalesce(series.id, MediaItem.id)) & (Artwork.role == "poster"))
        .join(MediaFile, MediaFile.id == PlaybackSession.media_file_id)
        .join(User, User.id == PlaybackSession.user_id)
        .join(TranscodingJob, TranscodingJob.id == PlaybackSession.transcoding_job_id, isouter=True)
        .options(
            selectinload(MediaFile.video_tracks),
            selectinload(MediaFile.audio_tracks),
            selectinload(MediaFile.subtitle_tracks),
        )
        .where(
            PlaybackSession.active_filter(),
        )
        .order_by(PlaybackSession.started_at.desc(), PlaybackSession.id)
    )

    streams = []
    for playback_session, media_file, user, job, title, released, season, episode, show, poster in result.all():
        duration = playback_session.duration_seconds or media_file.duration
        streams.append(
            ActiveStreamSchema(
                id=playback_session.id,
                user_id=user.id,
                username=user.username,
                media_file_id=playback_session.media_file_id,
                media_file_name=media_file.file_name if media_file else None,
                media_file_path=media_file.file_path if media_file else None,
                thumbnail_url=media_file.thumbnail_url if media_file else None,
                duration=duration,
                play_method=playback_session.play_method,
                transcoding_type=playback_session.transcoding_type,
                status=playback_session.status,
                is_paused=playback_session.is_paused,
                is_buffering=playback_session.is_buffering,
                title=title,
                series_title=show,
                year=released.year if released else None,
                season_number=season,
                episode_number=episode,
                poster_url=artwork_url(poster) if poster else None,
                position_seconds=playback_session.position_seconds,
                progress_percent=_playback_progress(playback_session.position_seconds, duration),
                transcoding_job_id=job.id if job else None,
                job_type=job.type if job else None,
                job_status=job.status if job else None,
                transcoded_duration=job.transcoded_duration if job else None,
                current_fps=job.current_fps if job else None,
                current_bitrate=job.current_bitrate if job else media_file.bitrate,
                video_codec=job.video_codec if job else media_file.codec,
                audio_codec=job.audio_codec if job else None,
                video=_video_track_detail(media_file, playback_session, job),
                audio=_audio_track_detail(media_file, playback_session, job),
                subtitle=_subtitle_track_detail(media_file, playback_session),
                max_width=job.max_width if job else media_file.width,
                max_height=job.max_height if job else media_file.height,
                start_time=job.start_time if job else None,
                started_at=playback_session.started_at,
                last_accessed_at=job.last_accessed_at if job else None,
                last_heartbeat_at=playback_session.last_heartbeat_at,
                client_ip=playback_session.client_ip,
                user_agent=playback_session.user_agent,
                acceleration=analyze_stream_acceleration(job) if job else None,
            )
        )

    return streams


@router.delete("/streams/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def stop_active_stream(
    session_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Kick a playback session and stop its transcoder if one is attached."""
    playback_session = await session.get(PlaybackSession, session_id)
    if not playback_session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playback session not found")

    playback_session.status = PlaybackSessionStatus.STOPPED_BY_ADMIN
    playback_session.stopped_reason = "admin"
    playback_session.ended_at = datetime.now(UTC).replace(tzinfo=None)

    if playback_session.transcoding_job_id:
        await get_transcoder().stop_job(playback_session.transcoding_job_id)

    await session.commit()
    playback_changed()


@router.post("/logs/window")
def get_log_window(query: LogWindowQuery) -> LogWindow:
    """Search retained logs without exposing search terms in access log URLs."""
    try:
        return read_window(query)
    except FileNotFoundError:
        # A rotation can rename an archive between discovery and open.
        return read_window(query)


@router.get("/logs", response_model=LogsResponse)
def get_server_logs(
    max_lines: Annotated[int, Query(ge=1, le=50000)] = 1000,
    all_lines: bool = False,
    levels: Annotated[list[str] | None, Query()] = None,
    channels: Annotated[list[str] | None, Query()] = None,
) -> LogsResponse:
    """Read server logs from persistent log files."""
    return read_logs(
        None if all_lines else max_lines,
        levels=_normalize_log_filter(levels),
        channels=_normalize_log_filter(channels, uppercase=False),
    )


@router.get("/logs/config", response_model=LogsConfigResponse)
async def get_server_logs_config() -> LogsConfigResponse:
    """Return server log viewer configuration."""
    return logs_config()


@router.get("/logs/tail", response_model=LogsResponse)
def tail_server_logs(
    offset: Annotated[int, Query(ge=0)] = 0,
    levels: Annotated[list[str] | None, Query()] = None,
    channels: Annotated[list[str] | None, Query()] = None,
) -> LogsResponse:
    """Read new server log entries from the active log file."""
    return tail_logs(
        offset,
        levels=_normalize_log_filter(levels),
        channels=_normalize_log_filter(channels, uppercase=False),
    )


def _normalize_log_filter(values: list[str] | None, *, uppercase: bool = True) -> set[str] | None:
    if not values:
        return None

    normalized = {item.strip().upper() if uppercase else item.strip().lower() for item in values if item.strip()}
    return normalized or None


def _playback_progress(position: float, duration: float | None) -> float | None:
    if not duration or duration <= 0:
        return None
    return min(max((position / duration) * 100, 0.0), 100.0)


def _video_track_detail(
    media_file: MediaFile,
    playback_session: PlaybackSession,
    job: TranscodingJob | None,
) -> StreamMediaTrackSchema | None:
    track = media_file.video_tracks[0] if media_file.video_tracks else None
    if not track and not media_file.codec:
        return None

    resolution = _resolution_label(
        track.width if track else media_file.width, track.height if track else media_file.height
    )
    codec = (track.codec if track else media_file.codec) or "Unknown"
    profile = f" {track.profile}" if track and track.profile else ""
    bit_depth = f" {track.bit_depth}-bit" if track and track.bit_depth and track.bit_depth > 8 else ""
    source_label = " ".join(part for part in [resolution, f"({_codec_label(codec)}{profile}{bit_depth})"] if part)
    target_label = (
        None if _is_direct_video(playback_session.play_method, job) else _codec_label(job.video_codec if job else None)
    )
    acceleration = analyze_stream_acceleration(job) if job and target_label else None
    is_hardware = bool(acceleration and acceleration.is_hardware)
    return StreamMediaTrackSchema(
        label=source_label,
        source_label=source_label,
        target_label=target_label,
        decision=_stream_decision(playback_session.play_method, job, "video"),
        is_hardware=is_hardware,
    )


def _audio_track_detail(
    media_file: MediaFile,
    playback_session: PlaybackSession,
    job: TranscodingJob | None,
) -> StreamMediaTrackSchema | None:
    track = next(
        (item for item in media_file.audio_tracks if item.stream_index == playback_session.audio_stream_index),
        media_file.audio_tracks[0] if media_file.audio_tracks else None,
    )
    if not track:
        return None

    language = track.effective_language or track.language or "Unknown"
    channels = f" {track.channels}.0" if track.channels else ""
    source_label = f"{language} ({_codec_label(track.codec)}{channels})"
    target_label = (
        None if _is_direct_audio(playback_session.play_method, job) else _codec_label(job.audio_codec if job else None)
    )
    return StreamMediaTrackSchema(
        label=source_label,
        source_label=source_label,
        target_label=target_label,
        decision=_stream_decision(playback_session.play_method, job, "audio"),
    )


def _subtitle_track_detail(media_file: MediaFile, playback_session: PlaybackSession) -> StreamMediaTrackSchema | None:
    if playback_session.subtitle_stream_index is None:
        return None

    track = next(
        (item for item in media_file.subtitle_tracks if item.stream_index == playback_session.subtitle_stream_index),
        None,
    )
    if not track:
        return None

    language = track.presentation.language or track.language or "Unknown"
    source_label = f"{language} ({_codec_label(track.codec)})"
    decision = "Burned in" if playback_session.play_method == "Transcode" else "Direct Stream"
    target_label = "Video burn-in" if decision == "Burned in" else "WEBVTT"
    return StreamMediaTrackSchema(
        label=source_label,
        source_label=source_label,
        target_label=target_label if decision == "Burned in" else None,
        decision=decision,
    )


def _resolution_label(width: int | None, height: int | None) -> str:
    if height and height >= 2160:
        return "4K"
    if height:
        return f"{height}p"
    if width:
        return f"{width}px"
    return ""


def _stream_decision(play_method: str, job: TranscodingJob | None, track_type: str) -> str:
    if play_method == "DirectPlay":
        return "Direct Play"
    if play_method == "DirectStream":
        return "Direct Stream"
    if not job:
        return play_method
    if track_type == "video" and job.video_codec == "copy":
        return "Direct Stream"
    if track_type == "audio" and job.audio_codec == "copy":
        return "Direct Stream"
    return "Transcode"


def _is_direct_video(play_method: str, job: TranscodingJob | None) -> bool:
    return play_method in {"DirectPlay", "DirectStream"} or not job or job.video_codec == "copy"


def _is_direct_audio(play_method: str, job: TranscodingJob | None) -> bool:
    return play_method in {"DirectPlay", "DirectStream"} or not job or job.audio_codec == "copy"


def _codec_label(codec: str | None) -> str:
    if not codec:
        return "Unknown"
    normalized = codec.lower().replace("_vaapi", "").replace("_nvenc", "").replace("_qsv", "").replace("_amf", "")
    labels = {
        "aac": "AAC",
        "ac3": "AC3",
        "eac3": "EAC3",
        "h264": "H264",
        "hevc": "HEVC",
        "h265": "HEVC",
        "libx264": "H264",
        "libx265": "HEVC",
        "opus": "OPUS",
        "srt": "SRT",
        "webvtt": "WEBVTT",
    }
    return labels.get(normalized, normalized.upper())


def analyze_stream_acceleration(job: TranscodingJob) -> StreamAccelerationSchema | None:
    """Parse the persisted FFmpeg command into an admin-friendly acceleration summary."""
    command = job.ffmpeg_command
    if not command:
        return None

    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()

    video_encoder = _value_after(tokens, "-c:v") or job.video_codec or "unknown"
    audio_encoder = _value_after(tokens, "-c:a") or job.audio_codec
    hwaccel = _value_after(tokens, "-hwaccel")
    hw_output_format = _value_after(tokens, "-hwaccel_output_format")
    vaapi_device = _value_after(tokens, "-vaapi_device")
    hw_device = _value_after(tokens, "-hwaccel_device")
    nvidia_gpu = _value_after(tokens, "-gpu")
    video_filters = [
        *_split_filters(_value_after(tokens, "-vf")),
        *_split_filters(_value_after(tokens, "-filter_complex")),
    ]

    is_video_copy = video_encoder == "copy" or job.video_codec == "copy"
    is_hardware_decode = hwaccel is not None
    is_hardware_encode = _is_hardware_video_encoder(video_encoder)
    notes: list[str] = []

    if is_video_copy:
        notes.append("Video stream is copied; no video decode or encode is needed.")
    elif is_hardware_decode and is_hardware_encode:
        notes.append("Video decode and encode are both running through hardware acceleration.")
    elif is_hardware_encode:
        notes.append("Video encode is hardware accelerated; source video decode is still on CPU.")
    else:
        notes.append("Video encode is using a software encoder.")

    if any("scale_vaapi" in item for item in video_filters):
        notes.append("Scaling is performed on the VAAPI device.")
    elif any(item.startswith("scale=") for item in video_filters):
        notes.append("Scaling is performed by a software filter.")
    if "hwupload" in video_filters:
        notes.append("Frames are uploaded from CPU memory to the hardware encoder.")
    if any("subtitles=" in item or "overlay" in item for item in video_filters):
        notes.append("Subtitle burn-in requires software filtering, so hardware decode may be disabled.")
    if audio_encoder == "copy":
        notes.append("Audio stream is copied.")
    elif audio_encoder:
        notes.append(f"Audio is encoded with {audio_encoder}.")

    return StreamAccelerationSchema(
        is_hardware=is_hardware_decode or is_hardware_encode,
        summary=_acceleration_summary(is_hardware_decode, is_hardware_encode, is_video_copy),
        video_decode="Not needed (copy)" if is_video_copy else _hwaccel_label(hwaccel),
        video_encode="Not needed (copy)" if is_video_copy else f"{_encoder_label(video_encoder)} ({video_encoder})",
        audio_encode=audio_encoder,
        device=vaapi_device
        or (f"GPU {hw_device}" if hw_device else None)
        or (f"NVIDIA GPU {nvidia_gpu}" if nvidia_gpu else None),
        hw_output_format=hw_output_format,
        video_filters=video_filters,
        notes=notes,
        ffmpeg_command=command,
    )


def _value_after(tokens: list[str], flag: str) -> str | None:
    try:
        index = tokens.index(flag)
    except ValueError:
        return None
    return tokens[index + 1] if index + 1 < len(tokens) else None


def _split_filters(filters: str | None) -> list[str]:
    if not filters:
        return []
    return [item.strip() for item in filters.replace(";", ",").split(",") if item.strip()]


def _is_hardware_video_encoder(encoder: str) -> bool:
    return encoder.endswith(("_vaapi", "_nvenc", "_qsv", "_amf", "_videotoolbox"))


def _acceleration_summary(hardware_decode: bool, hardware_encode: bool, video_copy: bool) -> str:
    if video_copy:
        return "Video copy"
    if hardware_decode and hardware_encode:
        return "Full hardware video path"
    if hardware_encode:
        return "Hardware video encode"
    return "Software video transcode"


def _encoder_label(encoder: str) -> str:
    if encoder.endswith("_vaapi"):
        return "VAAPI hardware encode"
    if encoder.endswith("_nvenc"):
        return "NVIDIA NVENC hardware encode"
    if encoder.endswith("_qsv"):
        return "Intel QSV hardware encode"
    if encoder.endswith("_amf"):
        return "AMD AMF hardware encode"
    if encoder.endswith("_videotoolbox"):
        return "VideoToolbox hardware encode"
    if encoder.startswith("lib"):
        return "Software encode"
    return "Encoder"


def _hwaccel_label(hwaccel: str | None) -> str:
    if hwaccel == "vaapi":
        return "VAAPI hardware decode"
    if hwaccel == "cuda":
        return "NVIDIA CUDA/NVDEC hardware decode"
    if hwaccel == "qsv":
        return "Intel QSV hardware decode"
    if hwaccel == "videotoolbox":
        return "VideoToolbox hardware decode"
    if hwaccel:
        return f"{hwaccel.upper()} hardware decode"
    return "Software CPU decode"


# ============================================================================
# User Management Endpoints (Admin Only)
# ============================================================================


@router.get("/users", response_model=list[UserSchema])
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    skip: int = 0,
    limit: int = 100,
) -> list[User]:
    """List all users (admin only).

    Args:
        session: Database session
        skip: Number of records to skip
        limit: Maximum number of records to return

    Returns:
        List of users
    """
    result = await session.execute(select(User).offset(skip).limit(limit))
    users = result.scalars().all()
    return list(users)


@router.post("/users", response_model=UserSchema, status_code=status.HTTP_201_CREATED)
async def create_user(
    user_data: UserCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Create a user account from the admin dashboard."""
    await ensure_identity_available(session, username=user_data.username)

    user = User(
        username=user_data.username,
        temporary_until=temporary_expiry() if user_data.temporary_password else None,
        password=user_data.password,
        is_admin=_is_admin_payload(user_data.role, user_data.is_admin),
        is_active=True,
        language=user_data.language,
    )
    session.add(user)
    await commit_account_changes(session)
    await session.refresh(user)
    return user


@router.get("/users/{user_id}", response_model=UserSchema)
async def get_user(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Get user by ID (admin only).

    Args:
        user_id: User ID
        session: Database session

    Returns:
        User profile

    Raises:
        HTTPException: If user not found
    """
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return user


@router.patch("/users/{user_id}", response_model=UserSchema)
async def update_user(
    user_id: int,
    user_update: UserUpdate,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Update user by ID (admin only).

    Args:
        user_id: User ID
        user_update: User update data
        session: Database session

    Returns:
        Updated user profile

    Raises:
        HTTPException: If user not found
    """
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    was_active_admin = user.is_admin and user.is_active

    if user_update.username is not None:
        await ensure_identity_available(session, username=user_update.username, exclude_user_id=user_id)
        user.username = user_update.username

    if user_update.password is not None:
        await change_password(
            session,
            user,
            user_update.password,
            current_password=user_update.current_password,
            require_current=user_id == admin.id,
            temporary=bool(user_update.temporary_password) and user_id != admin.id,
        )

    if user_update.language is not None:
        user.language = user_update.language

    requested_admin = _requested_admin_flag(user_update.role, user_update.is_admin)
    if requested_admin is not None:
        if user_id == admin.id and not requested_admin:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove your own admin role",
            )
        user.is_admin = requested_admin

    if user_update.is_active is not None:
        if user_id == admin.id and not user_update.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate your own account",
            )
        if user.is_active and not user_update.is_active:
            user.recovery_id = None
            user.credentials_version += 1
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id == user.id))
        user.is_active = user_update.is_active

    await ensure_active_admin_remains(session, user, was_active_admin=was_active_admin)

    user.updated_at = datetime.now(UTC).replace(tzinfo=None)
    await commit_account_changes(session)
    await session.refresh(user)

    return user


@router.put("/users/{user_id}/profile-image", response_model=UserSchema)
async def upload_user_profile_image(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    image: Annotated[UploadFile, File()],
) -> User:
    """Upload or replace a user's profile image."""
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    previous_image_path = user.profile_image_path
    user.profile_image_path = await save_profile_image(user.id, image)
    user.updated_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    await session.refresh(user)
    delete_profile_image(previous_image_path)
    return user


@router.delete("/users/{user_id}/profile-image", response_model=UserSchema)
async def delete_user_profile_image(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Remove a user's profile image."""
    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    previous_image_path = user.profile_image_path
    user.profile_image_path = None
    user.updated_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    await session.refresh(user)
    delete_profile_image(previous_image_path)
    return user


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete user by ID (admin only).

    Args:
        user_id: User ID
        admin: Admin user (dependency - needed to check if deleting self)
        session: Database session

    Raises:
        HTTPException: If user not found or trying to delete self
    """
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account",
        )

    user = await session.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    await ensure_active_admin_remains(session, user, was_active_admin=user.is_admin and user.is_active)

    previous_image_path = user.profile_image_path
    await session.delete(user)
    await session.commit()
    delete_profile_image(previous_image_path)


def _is_admin_payload(role: UserRole, legacy_is_admin: bool) -> bool:
    return role == UserRole.ADMIN or legacy_is_admin


def _requested_admin_flag(role: UserRole | None, legacy_is_admin: bool | None) -> bool | None:
    if role is not None:
        return role == UserRole.ADMIN
    return legacy_is_admin


async def ensure_active_admin_remains(
    session: AsyncSession,
    user: User,
    *,
    was_active_admin: bool,
) -> None:
    """Prevent user mutations that would leave the server without an active admin."""
    if not was_active_admin or (user.is_admin and user.is_active):
        return

    remaining_admin_count = await session.scalar(
        select(func.count(User.id)).where(
            User.id != user.id,
            User.is_admin == True,
            User.is_active == True,
        )
    )
    if not remaining_admin_count:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one active admin is required",
        )


# ============================================================================
# Recommendation Row Management Endpoints (Admin Only)
# ============================================================================


@router.get("/recommendation-rows", response_model=list[RecommendationRowSchema])
async def get_recommendation_rows(
    session: Annotated[AsyncSession, Depends(get_session)],
    skip: int = 0,
    limit: int = 100,
) -> list[RecommendationRow]:
    """List all recommendation rows (admin only).

    Args:
        session: Database session
        skip: Number of records to skip
        limit: Maximum number of records to return

    Returns:
        List of recommendation rows
    """
    result = await session.execute(select(RecommendationRow).offset(skip).limit(limit))
    return list(result.scalars().all())


@router.post(
    "/recommendation-rows",
    response_model=RecommendationRowSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_recommendation_row(
    row_data: RecommendationRowCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecommendationRow:
    """Create a new recommendation row (admin only).

    Args:
        row_data: Recommendation row creation data
        session: Database session

    Returns:
        Created recommendation row

    Raises:
        HTTPException: If library not found or filter criteria is invalid
    """
    # Validate library exists
    library = await session.get(Library, row_data.library_id)
    if not library:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    # Validate filter criteria
    try:
        validate_filter_criteria(row_data.filter_criteria)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid filter criteria: {e}",
        )

    recommendation_row = RecommendationRow(
        library_id=row_data.library_id,
        name=row_data.name,
        filter_criteria=row_data.filter_criteria,
        visible_on_homepage=row_data.visible_on_homepage,
        visible_on_recommend=row_data.visible_on_recommend,
        is_special=False,
    )
    session.add(recommendation_row)
    await session.commit()
    await session.refresh(recommendation_row)

    return recommendation_row


@router.get("/recommendation-rows/{row_id}", response_model=RecommendationRowSchema)
async def get_recommendation_row(
    row_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecommendationRow:
    """Get recommendation row by ID (admin only).

    Args:
        row_id: Recommendation row ID
        session: Database session

    Returns:
        Recommendation row details

    Raises:
        HTTPException: If recommendation row not found
    """
    recommendation_row = await session.get(RecommendationRow, row_id)
    if not recommendation_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation row not found",
        )
    return recommendation_row


@router.patch("/recommendation-rows/{row_id}", response_model=RecommendationRowSchema)
async def update_recommendation_row(
    row_id: int,
    update_data: RecommendationRowUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecommendationRow:
    """Update a recommendation row (admin only).

    Args:
        row_id: Recommendation row ID
        update_data: Recommendation row update data
        session: Database session

    Returns:
        Updated recommendation row

    Raises:
        HTTPException: If recommendation row not found or filter criteria is invalid
    """
    recommendation_row = await session.get(RecommendationRow, row_id)
    if not recommendation_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation row not found",
        )

    # Update fields if provided
    if update_data.name is not None:
        recommendation_row.name = update_data.name

    if update_data.filter_criteria is not None:
        # Validate filter criteria
        try:
            validate_filter_criteria(update_data.filter_criteria)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid filter criteria: {e}",
            )
        recommendation_row.filter_criteria = update_data.filter_criteria

    if update_data.visible_on_homepage is not None:
        recommendation_row.visible_on_homepage = update_data.visible_on_homepage

    if update_data.visible_on_recommend is not None:
        recommendation_row.visible_on_recommend = update_data.visible_on_recommend

    session.add(recommendation_row)
    await session.commit()
    await session.refresh(recommendation_row)

    return recommendation_row


@router.delete("/recommendation-rows/{row_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recommendation_row(
    row_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete a recommendation row (admin only).

    Args:
        row_id: Recommendation row ID
        session: Database session

    Raises:
        HTTPException: If recommendation row not found or is special (cannot be deleted)
    """
    recommendation_row = await session.get(RecommendationRow, row_id)
    if not recommendation_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation row not found",
        )

    if recommendation_row.is_special:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete special recommendation rows",
        )

    await session.delete(recommendation_row)
    await session.commit()


# ============================================================================
# Library-specific Recommendation Row Management Endpoints
# ============================================================================


@router.put("/libraries/{library_id}/row-order", status_code=204)
async def order_rows(
    library_id: int, row_ids: list[int], session: Annotated[AsyncSession, Depends(get_session)]
) -> None:
    rows = {
        r.id: r
        for r in await session.scalars(select(RecommendationRow).where(RecommendationRow.library_id == library_id))
    }
    if len(rows) != len(row_ids) or set(row_ids) != rows.keys():
        raise HTTPException(409, "Reload the library before reordering rows")
    for position, row_id in enumerate(row_ids):
        rows[row_id].position = position
    await session.commit()


@router.post("/libraries/{library_id}/row-preview")
async def preview_row(
    library_id: int,
    criteria: CatalogueRow,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ItemCardSchema]:
    library = await session.get(Library, library_id)
    if library is None:
        raise HTTPException(404, "Library not found")
    criteria.limit = min(criteria.limit, 5)
    draft = RecommendationRow(id=0, library_id=library_id, filter_criteria=criteria.model_dump(mode="json"))
    cards = await recommendation_cards(session, admin.id, [(draft, library)], {})
    return [card for card in cards[0] if isinstance(card, ItemCardSchema)]


@router.get(
    "/libraries/{library_id}/recommendation-rows",
    response_model=list[RecommendationRowSchema],
)
async def get_library_recommendation_rows(
    library_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[RecommendationRow]:
    """Get recommendation rows for a specific library (admin only).

    Args:
        library_id: Library ID
        session: Database session

    Returns:
        List of recommendation rows for the library

    Raises:
        HTTPException: If library not found
    """
    # Validate library exists
    library = await session.get(Library, library_id)
    if not library:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    result = await session.execute(
        select(RecommendationRow)
        .where(RecommendationRow.library_id == library_id)
        .order_by(RecommendationRow.position.asc().nulls_last(), RecommendationRow.name, RecommendationRow.id)
    )
    return list(result.scalars().all())


@router.post(
    "/libraries/{library_id}/recommendation-rows",
    response_model=RecommendationRowSchema,
    status_code=status.HTTP_201_CREATED,
)
async def add_library_recommendation_row(
    library_id: int,
    row_data: RecommendationRowCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecommendationRow:
    """Add a recommendation row to a library (admin only).

    Creates a new recommendation row or associates an existing one.

    Args:
        library_id: Library ID
        row_data: Recommendation row data (library_id in body must match path param)
        session: Database session

    Returns:
        Created or updated recommendation row

    Raises:
        HTTPException: If library not found or library_id mismatch
    """
    # Validate library exists
    library = await session.get(Library, library_id)
    if not library:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    # Ensure library_id matches
    if row_data.library_id != library_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Library ID in body must match path parameter",
        )

    # Validate filter criteria
    try:
        validate_filter_criteria(row_data.filter_criteria)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid filter criteria: {e}",
        )

    recommendation_row = RecommendationRow(
        library_id=row_data.library_id,
        name=row_data.name,
        filter_criteria=row_data.filter_criteria,
        visible_on_homepage=row_data.visible_on_homepage,
        visible_on_recommend=row_data.visible_on_recommend,
        is_special=False,
    )
    session.add(recommendation_row)
    await session.commit()
    await session.refresh(recommendation_row)

    return recommendation_row


@router.patch(
    "/libraries/{library_id}/recommendation-rows/{row_id}",
    response_model=RecommendationRowSchema,
)
async def update_library_recommendation_row(
    library_id: int,
    row_id: int,
    update_data: RecommendationRowUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecommendationRow:
    """Update a recommendation row's visibility for a library (admin only).

    Args:
        library_id: Library ID
        row_id: Recommendation row ID
        update_data: Update data (typically visibility flags)
        session: Database session

    Returns:
        Updated recommendation row

    Raises:
        HTTPException: If library or row not found, or row doesn't belong to library
    """
    # Validate library exists
    library = await session.get(Library, library_id)
    if not library:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    recommendation_row = await session.get(RecommendationRow, row_id)
    if not recommendation_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation row not found",
        )

    if recommendation_row.library_id != library_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Recommendation row does not belong to this library",
        )

    # Update fields if provided
    if update_data.name is not None:
        recommendation_row.name = update_data.name

    if update_data.filter_criteria is not None:
        if recommendation_row.is_special:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot modify filter criteria for special recommendation rows",
            )
        # Validate filter criteria
        try:
            validate_filter_criteria(update_data.filter_criteria)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid filter criteria: {e}",
            )
        recommendation_row.filter_criteria = update_data.filter_criteria

    if update_data.visible_on_homepage is not None:
        recommendation_row.visible_on_homepage = update_data.visible_on_homepage

    if update_data.visible_on_recommend is not None:
        recommendation_row.visible_on_recommend = update_data.visible_on_recommend

    session.add(recommendation_row)
    await session.commit()
    await session.refresh(recommendation_row)

    return recommendation_row


@router.delete(
    "/libraries/{library_id}/recommendation-rows/{row_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_library_recommendation_row(
    library_id: int,
    row_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Remove a recommendation row from a library (admin only).

    Args:
        library_id: Library ID
        row_id: Recommendation row ID
        session: Database session

    Raises:
        HTTPException: If library or row not found, or row is special
    """
    # Validate library exists
    library = await session.get(Library, library_id)
    if not library:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library not found",
        )

    recommendation_row = await session.get(RecommendationRow, row_id)
    if not recommendation_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation row not found",
        )

    if recommendation_row.library_id != library_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Recommendation row does not belong to this library",
        )

    if recommendation_row.is_special:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete special recommendation rows",
        )

    await session.delete(recommendation_row)
    await session.commit()


# ============================================================================
# Settings Management Endpoints (Admin Only)
# ============================================================================


@router.get("/storage")
async def get_storage() -> list[StorageVolume]:
    """Read capacity and any recent measurements without writing to disk."""
    return await asyncio.to_thread(storage_health, get_transcoder().temp_dir)


@router.post("/storage/measure")
async def measure_storage() -> list[StorageVolume]:
    """Sample each distinct server volume once per cache period."""
    return await asyncio.to_thread(storage_health, get_transcoder().temp_dir, run=True)


@router.get("/hardware-transcoding", response_model=HardwareAccelerationStatus)
async def get_hardware_transcoding_status(
    session: Annotated[AsyncSession, Depends(get_session)],
    refresh: Annotated[bool, Query(description="Force hardware capability detection to run again")] = False,
) -> HardwareAccelerationStatus:
    """Get detected hardware transcoding devices and capabilities."""
    settings = await session.get(Settings, 1)
    transcoder = get_transcoder()
    transcoder.set_hardware_device(settings.hardware_transcoding_device if settings else "auto")
    await session.commit()
    return await transcoder.hardware_status(refresh=refresh)


@router.get("/hardware-transcoding/live")
async def gpu_activity() -> GpuSnapshot:
    scheduler = get_transcoder().scheduler
    await scheduler.sample()
    return scheduler.snapshot()


@router.get("/image-storage")
async def get_image_usage() -> ImageUsage:
    return await asyncio.to_thread(image_usage)


@router.get("/settings", response_model=SettingsSchema)
async def get_settings(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Settings:
    """Get application settings (admin only).

    Returns:
        Current application settings
    """
    settings = await session.get(Settings, 1)
    if not settings:
        # Create default settings if they don't exist
        settings = Settings()
        session.add(settings)
        await session.commit()
        await session.refresh(settings)
    return settings


def _apply_gpu_settings(settings: Settings, update_data: SettingsUpdate) -> None:
    if update_data.gpu_policy is not None:
        settings.gpu_policy = update_data.gpu_policy.model_dump()
    if update_data.hardware_transcoding_device is not None:
        if not update_data.hardware_transcoding_device.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Hardware transcoding device cannot be empty",
            )
        settings.hardware_transcoding_device = update_data.hardware_transcoding_device.strip()


@router.patch("/settings", response_model=SettingsSchema)
async def update_settings(
    update_data: SettingsUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    scheduler: Annotated[AsyncIOScheduler, Depends(get_scheduler)],
) -> Settings:
    """Update application settings (admin only).

    Args:
        update_data: Settings update data
        session: Database session
        scheduler: APScheduler instance

    Returns:
        Updated settings

    Raises:
        HTTPException: If validation fails
    """
    from app.services.settings import get_or_create_settings, update_scheduler_jobs

    settings = await get_or_create_settings(session)

    for field in ("library_watch_enabled", "scan_workers", "watched_threshold_percent", "next_up_retention_days"):
        if (value := getattr(update_data, field)) is not None:
            setattr(settings, field, value)
    if update_data.library_scan_interval_minutes is not None:
        if update_data.library_scan_interval_minutes < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Library scan interval must be at least 1 minute",
            )
        settings.library_scan_interval_minutes = update_data.library_scan_interval_minutes

    if update_data.cleanup_schedule_hour is not None:
        if not 0 <= update_data.cleanup_schedule_hour <= 23:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cleanup schedule hour must be between 0 and 23",
            )
        settings.cleanup_schedule_hour = update_data.cleanup_schedule_hour

    if update_data.cleanup_schedule_minute is not None:
        if not 0 <= update_data.cleanup_schedule_minute <= 59:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cleanup schedule minute must be between 0 and 59",
            )
        settings.cleanup_schedule_minute = update_data.cleanup_schedule_minute

    if update_data.cleanup_grace_period_days is not None:
        if update_data.cleanup_grace_period_days < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cleanup grace period must be at least 1 day",
            )
        settings.cleanup_grace_period_days = update_data.cleanup_grace_period_days

    _apply_gpu_settings(settings, update_data)
    session.add(settings)
    await session.commit()
    await session.refresh(settings)

    if update_data.library_watch_enabled is not None:
        libraries_changed()
    # Toggling monitoring alone must not reset the next periodic scan.
    if update_data.model_fields_set - {"library_watch_enabled"}:
        update_scheduler_jobs(scheduler, settings)
    get_transcoder().set_hardware_device(settings.hardware_transcoding_device)
    if update_data.gpu_policy is not None:
        get_transcoder().set_policy(settings.gpu_policy)

    return settings


@router.put("/library-order", status_code=204)
async def order_libraries(library_ids: list[int], session: Annotated[AsyncSession, Depends(get_session)]) -> None:
    """Save the complete navigation order, including disabled libraries."""
    libraries = {library.id: library for library in await session.scalars(select(Library))}
    if len(libraries) != len(library_ids) or set(library_ids) != libraries.keys():
        raise HTTPException(409, "Reload the library list before reordering")
    for position, library_id in enumerate(library_ids):
        libraries[library_id].position = position
    await session.commit()
