"""Authenticated profile preferences and administrator controls."""

import asyncio
from time import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import String, case, cast, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_active_user, require_admin
from app.models import Library, MediaItem, User
from app.models.segments import (
    KINDS,
    Analysis,
    AnalysisConfig,
    DetectionSettings,
    SegmentKind,
    SkipPreferences,
    SkipProfile,
)
from app.services.scan_workers import video_budget
from app.services.segments import queue

router = APIRouter(prefix="/api/v1", tags=["segments"])
DB = Annotated[AsyncSession, Depends(get_session)]
Viewer = Annotated[User, Depends(get_current_active_user)]
Admin = Annotated[User, Depends(require_admin)]


@router.get("/profile/skipping")
async def preferences(session: DB, user: Viewer) -> SkipPreferences:
    saved = await session.get(SkipProfile, user.id)
    return SkipPreferences.model_validate(saved.preferences) if saved else SkipPreferences()


@router.put("/profile/skipping")
async def save_preferences(body: SkipPreferences, session: DB, user: Viewer) -> SkipPreferences:
    await session.merge(SkipProfile(user_id=user.id, preferences=body.model_dump()))
    await session.commit()
    return body


class DetectionTask(BaseModel):
    enabled: bool
    paused: bool
    manual_pending: int = 0
    pending: int = 0
    done: int = 0
    errors: int = 0
    found: int = 0
    seconds: float = 0
    devices: list[str]
    last_error: str | None = None


class AnalysisStatus(BaseModel):
    tasks: dict[str, DetectionTask]
    config: AnalysisConfig
    libraries: dict[int, str]
    pending: int
    done: int
    errors: int
    found: dict[str, int]
    devices: list[str]
    playing: bool
    seconds: float
    last_error: str | None
    automatic_kinds: list[str]


@router.get("/dashboard/segments")
async def status(session: DB, _: Admin) -> AnalysisStatus:
    settings = await session.get(DetectionSettings, 1)
    cfg = AnalysisConfig.model_validate(settings.config) if settings else AnalysisConfig()
    libraries = (
        await session.execute(
            select(
                Library.id,
                Library.name,
                queue.library_enabled(cfg, "intro").label("intro"),
                queue.library_enabled(cfg, "credits").label("credits"),
            ).where(Library.enabled)
        )
    ).all()
    tasks: dict[str, DetectionTask] = {
        kind: DetectionTask(
            enabled=any(getattr(row, kind) for row in libraries),
            paused=cfg.paused or kind in cfg.paused_kinds,
            devices=[device for (_, feature), device in queue.active.items() if feature == kind],
        )
        for kind in KINDS
    }
    totals = await session.execute(
        select(
            Analysis.kind,
            Analysis.state,
            func.count(),
            func.sum(Analysis.elapsed),
            func.sum(case((cast(Analysis.segments, String) != "[]", 1), else_=0)),
            func.max(Analysis.error),
            func.sum(case((Analysis.priority == queue.MANUAL, 1), else_=0)),
        )
        .where(queue.eligible(cfg))
        .group_by(Analysis.kind, Analysis.state)
    )
    for kind, state, count, elapsed, found, error, manual in totals:
        task = tasks[kind]
        if state == "done":
            task.done = count
            task.found = found
        elif state == "error":
            task.errors = count
            task.last_error = error
        else:
            task.pending = count
            task.manual_pending = manual
        task.seconds += elapsed
    if tasks["intro"].enabled and queue.audio_unavailable:
        tasks["intro"].last_error = "FFmpeg · Chromaprint"
    return AnalysisStatus(
        tasks=tasks,
        config=cfg,
        libraries={row.id: row.name for row in libraries},
        pending=sum(task.pending for task in tasks.values()),
        done=sum(task.done for task in tasks.values()),
        errors=sum(task.errors for task in tasks.values()),
        found={kind: task.found for kind, task in tasks.items()},
        devices=list(queue.active.values()),
        playing=video_budget.playing,
        seconds=sum(task.seconds for task in tasks.values()),
        last_error=tasks["intro"].last_error or tasks["credits"].last_error,
        automatic_kinds=sorted(queue.AUTOMATIC_KINDS),
    )


# A single worker owns this queue. Serialize concurrent commands from the two task cards.
_controls = asyncio.Lock()


async def _apply(
    session: AsyncSession,
    settings: DetectionSettings,
    cfg: AnalysisConfig,
    action: str,
    kind: SegmentKind | None = None,
) -> AnalysisConfig:
    scope = queue.eligible(cfg)
    if kind:
        scope = scope & (Analysis.kind == kind)
    if action == "missing":
        # A second request before discovery can expand expedited processing to both kinds.
        if not settings.expedite:
            settings.expedite_kind = kind
        elif settings.expedite_kind != kind:
            settings.expedite_kind = None
        settings.expedite = True
    if action == "pause":
        await session.execute(update(Analysis).where(scope, Analysis.priority == queue.MANUAL).values(priority=1))
    if action == "rescan":
        await session.execute(delete(Analysis).where(scope))
    if action in ("retry", "missing"):
        await session.execute(
            update(Analysis).where(scope, Analysis.state == "error").values(state="pending", error=None, priority=1)
        )
    if action == "missing":
        await session.execute(
            update(Analysis)
            .where(scope, Analysis.state == "pending", Analysis.priority != queue.MANUAL)
            .values(priority=1)
        )
    settings.config = cfg.model_dump()
    await session.commit()
    affected = (kind,) if kind else KINDS
    if action in ("pause", "rescan", "save", "settings"):
        queue.notify(*affected)
    else:
        queue.wake.set()
    return cfg


@router.put("/dashboard/segments")
async def configure(
    body: AnalysisConfig,
    session: DB,
    _: Admin,
    action: Literal["save", "missing", "retry", "rescan", "settings"] = "save",
) -> AnalysisConfig:
    async with _controls:
        settings = await queue.ensure_settings(session)
        previous = AnalysisConfig.model_validate(settings.config)
        if action == "settings":
            body.paused = previous.paused
            body.paused_kinds = previous.paused_kinds
        if body.enabled and not previous.enabled:
            settings.activated = time()
        settings.generation += 1
        return await _apply(session, settings, body, action)


@router.post("/dashboard/segments/{action}")
async def control(
    action: Literal["pause", "resume", "missing", "retry", "rescan"],
    session: DB,
    _: Admin,
    kind: SegmentKind | None = None,
) -> AnalysisConfig:
    """Operate on persisted settings without posting a stale form from the jobs page."""
    async with _controls:
        settings = await queue.ensure_settings(session)
        cfg = AnalysisConfig.model_validate(settings.config)
        if action in ("pause", "resume"):
            if kind is None:
                cfg.paused = action == "pause"
                cfg.paused_kinds = []
            else:
                paused = set(KINDS if cfg.paused else cfg.paused_kinds)
                if action == "pause":
                    paused.add(kind)
                else:
                    paused.discard(kind)
                cfg.paused = False
                cfg.paused_kinds = sorted(paused)
        return await _apply(session, settings, cfg, action, kind)


@router.post("/dashboard/segments/items/{item_id}")
async def analyze_item(item_id: int, session: DB, _: Admin) -> dict[str, int]:
    """Schedule enabled detectors on one movie, season or series, even during automatic pause."""
    async with _controls:
        item = await session.get(MediaItem, item_id)
        if not item or item.kind not in ("movie", "series", "season"):
            raise HTTPException(404, "Unknown analysis target")
        settings = await queue.ensure_settings(session)
        counts = await queue.enqueue_item(session, item, AnalysisConfig.model_validate(settings.config))
        if not any(counts.values()):
            raise HTTPException(409, "No eligible files or detection disabled")
        await session.commit()
        queue.wake.set()
        return counts
