"""Resumable, single-API-worker queue. Only the coordinator writes analysis rows."""

import asyncio
import logging
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, time

from sqlalchemy import and_, case, delete, func, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.database import async_session_maker
from app.models import Library, MediaFile, MediaItem, MediaItemFile
from app.models.segments import KINDS, Analysis, AnalysisConfig, DetectionSettings, MediaSegment, SegmentKind
from app.services import activity
from app.services.catalogue import visible_media_filter
from app.services.jobs import JobExecutionRecord, finish_background_run, start_background_run
from app.services.scan_workers import video_budget
from app.services.transcoder import get_transcoder

from . import engine

# The player still requires explicit opt-in for each kind.
AUTOMATIC_KINDS = frozenset({"intro", "credits"})
MANUAL = 2  # 0 = nightly backlog, 1 = new or expedited, 2 = explicit item request
INTRO_VERSION = "23"
CREDITS_VERSION = "22"
wake = asyncio.Event()
interrupt: set[str] = set()


def notify(*kinds: str) -> None:
    interrupt.update(kinds)
    wake.set()


reserved: set[str] = set()
audio_unavailable = False
active: dict[tuple[int, str], str] = {}
log = logging.getLogger(__name__)


def stamp(file: MediaFile, kind: str) -> str:
    version = INTRO_VERSION if kind == "intro" else CREDITS_VERSION
    return f"{version}:{file.file_identity}:{file.file_size}:{file.file_modified_at}:{float(file.duration or 0)}"


def at_night(config: AnalysisConfig, hour: int) -> bool:
    return (hour - config.start) % 24 < ((config.end - config.start) % 24 or 24)


async def invalidate_scope(db: AsyncSession) -> None:
    await db.execute(update(DetectionSettings).values(generation=DetectionSettings.generation + 1))


async def ensure_settings(db: AsyncSession) -> DetectionSettings:
    settings = await db.get(DetectionSettings, 1)
    if settings is None:
        # Start the catch-up window once. Restarts must not reclassify new arrivals as backlog.
        await db.execute(
            insert(DetectionSettings)
            .values(id=1, config=AnalysisConfig().model_dump(), activated=time())
            .on_conflict_do_nothing()
        )
        await db.commit()
        settings = await db.get_one(DetectionSettings, 1)
    return settings


def library_enabled(cfg: AnalysisConfig, kind: SegmentKind):
    default = cfg.intros if kind == "intro" else cfg.credits
    override = Library.detect_intros if kind == "intro" else Library.detect_credits
    inherited = and_(literal(default), Library.id.in_(cfg.libraries)) if cfg.libraries else default
    applicable = Library.library_type != "movie" if kind == "intro" else literal(True)
    return and_(literal(cfg.enabled), Library.enabled, applicable, func.coalesce(override, inherited))


def eligible(cfg: AnalysisConfig):
    # Use the same rule for dispatch, playback and destructive operations. Cached
    # entries outside this scope remain dormant until their library opts back in.
    return (
        select(1)
        .select_from(MediaItemFile)
        .join(MediaItem, MediaItem.id == MediaItemFile.item_id)
        .join(Library, Library.id == MediaItem.metadata_library_id)
        .where(
            MediaItemFile.media_file_id == Analysis.file_id,
            or_(
                and_(
                    Analysis.kind == "intro",
                    MediaItem.kind == "episode",
                    MediaItem.series_id.is_not(None),
                    MediaItem.season_number.is_not(None),
                    MediaItem.episode_number.is_not(None),
                    library_enabled(cfg, "intro"),
                ),
                and_(
                    Analysis.kind == "credits",
                    MediaItem.kind.in_(("movie", "episode")),
                    library_enabled(cfg, "credits"),
                ),
            ),
        )
        .correlate(Analysis)
        .exists()
    )


async def read_segments(db: AsyncSession, file: MediaFile) -> list[MediaSegment]:
    settings = await db.get(DetectionSettings, 1)
    if not settings:
        return []
    cfg = AnalysisConfig.model_validate(settings.config)
    if not cfg.enabled:
        return []
    rows = await db.execute(
        select(Analysis.kind, Analysis.segments, Analysis.version).where(
            Analysis.file_id == file.id,
            or_(Analysis.state == "done", and_(Analysis.state == "pending", Analysis.priority == MANUAL)),
            eligible(cfg),
        )
    )
    result = {}
    for kind, segments, version in rows:
        if version != stamp(file, kind):
            continue
        for raw in segments:
            segment = MediaSegment.model_validate(raw)
            segment.automatic = segment.automatic and kind in AUTOMATIC_KINDS
            result[segment.start_ms] = segment
    return sorted(result.values(), key=lambda x: x.start_ms)


async def inventory(db: AsyncSession, query):
    last = 0
    while True:
        rows = (await db.execute(query.where(MediaFile.id > last).limit(500))).all()
        if not rows:
            return
        for row in rows:
            if row[0].id > last:
                last = row[0].id
                yield row


def inventory_query(cfg: AnalysisConfig):
    return (
        select(
            MediaFile,
            MediaItem.kind,
            library_enabled(cfg, "intro"),
            library_enabled(cfg, "credits"),
            MediaItem.series_id,
            MediaItem.season_number,
            MediaItem.episode_number,
        )
        .join(MediaItemFile, MediaItemFile.media_file_id == MediaFile.id)
        .join(MediaItem, MediaItem.id == MediaItemFile.item_id)
        .join(Library, Library.id == MediaItem.metadata_library_id)
        .where(
            Library.enabled, visible_media_filter(), MediaItem.kind.in_(["episode", "movie"]), MediaFile.duration > 30
        )
        .options(
            load_only(
                MediaFile.id,
                MediaFile.file_identity,
                MediaFile.file_size,
                MediaFile.duration,
                MediaFile.file_modified_at,
                MediaFile.created_at,
            )
        )
        .order_by(MediaFile.id, MediaItem.id)
    )


async def enqueue_item(db: AsyncSession, item: MediaItem, cfg: AnalysisConfig) -> dict[str, int]:
    """Only queue local files under the requested hierarchy. Never resume the backlog."""
    scope = {
        "movie": MediaItem.id == item.id,
        "series": MediaItem.series_id == item.id,
        "season": MediaItem.parent_id == item.id,
    }[item.kind]
    query = inventory_query(cfg).where(
        scope,
        MediaItem.metadata_library_id == item.metadata_library_id,
        MediaItem.kind == ("movie" if item.kind == "movie" else "episode"),
    )
    counts = {"intro": 0, "credits": 0}
    rows = []
    async for file, kind, intros, credits, series, number, episode in inventory(db, query):
        season = f"{series}/{number}" if series and kind == "episode" and number is not None else ""
        for feature, allowed in (("intro", intros and season and episode is not None), ("credits", credits)):
            if not allowed:
                continue
            rows.append({
                "file_id": file.id,
                "kind": feature,
                "version": stamp(file, feature),
                "season": season,
                "episode": episode or 0,
                "priority": MANUAL,
                "rank": int(episode in (2, 3, 4)),
                "state": "pending",
            })
            counts[feature] += 1
    if rows:
        stmt = insert(Analysis)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[Analysis.file_id, Analysis.kind],
                set_={
                    **{
                        k: getattr(stmt.excluded, k)
                        for k in ("version", "season", "episode", "priority", "rank", "state")
                    },
                    "error": None,
                    "elapsed": 0,
                    "device": "",
                    "fingerprint": None,
                    "segments": case(
                        (Analysis.version == stmt.excluded.version, Analysis.segments), else_=stmt.excluded.segments
                    ),
                },
            ),
            rows,
        )
    return counts


async def discover(db: AsyncSession, settings: DetectionSettings, cfg: AnalysisConfig):
    # No fingerprint or media payloads in the inventory pass.
    existing = {
        (i, k): (v, s, e)
        for i, k, v, s, e in await db.execute(
            select(Analysis.file_id, Analysis.kind, Analysis.version, Analysis.season, Analysis.episode)
        )
    }
    query = inventory_query(cfg)
    async for file, kind, intros, credits, series, season_number, episode in inventory(db, query):
        group = f"{series}/{season_number}" if series and kind == "episode" and season_number is not None else ""
        for feature, allowed in (("intro", intros), ("credits", credits)):
            if not allowed or (feature == "intro" and (not group or season_number is None or episode is None)):
                continue
            key = (file.id, feature)
            version = stamp(file, feature)
            prior = existing.pop(key, None)
            if prior == (version, group, episode or 0):
                continue
            if prior:
                await db.execute(delete(Analysis).where(Analysis.file_id == file.id, Analysis.kind == feature))
            db.add(
                Analysis(
                    file_id=file.id,
                    kind=feature,
                    version=version,
                    season=group,
                    episode=episode or 0,
                    priority=int(
                        (settings.expedite and settings.expedite_kind in (None, feature))
                        or file.created_at.replace(tzinfo=UTC).timestamp() >= settings.activated
                    ),
                    rank=int(episode in (2, 3, 4)),
                    state="pending",
                    fingerprint=None,
                    segments=[],
                    error=None,
                    elapsed=0,
                    device="",
                )
            )
        if len(db.new) >= 500:
            await db.commit()
            if wake.is_set():
                return
    # Disabled features keep their cache. File deletion cascades to analysis rows.
    if settings.expedite and not wake.is_set():
        await db.execute(
            update(DetectionSettings)
            .where(DetectionSettings.id == 1, DetectionSettings.generation == settings.generation)
            .values(expedite=False, expedite_kind=None)
        )
    await db.commit()


def gpu(cfg: AnalysisConfig):
    scheduler = get_transcoder().scheduler
    if cfg.acceleration == "cpu" or scheduler.jobs:
        return None
    hw = scheduler.hardware
    for d in hw.devices:
        rule = scheduler.policy.devices.get(d.physical_id)
        reading = scheduler.readings.get(d.physical_id)
        if d.physical_id in reserved or scheduler.failed.get(d.id, 0) > monotonic():
            continue
        if hw.selected_device not in ("auto", d.id) or (rule and not rule.enabled):
            continue
        if reading and (reading.offline or reading.sessions or (reading.busy or 0) > 65):
            continue
        if d.type in ("vaapi", "nvidia", "qsv", "amf"):
            return d
    return None


async def group(db: AsyncSession, row: Analysis, cfg: AnalysisConfig | None = None):
    # Only intro fingerprints compare neighbouring episodes in manifest order.
    scope = Analysis.season == row.season if row.season and row.kind == "intro" else Analysis.file_id == row.file_id
    query = (
        select(Analysis, MediaFile)
        .join(MediaFile, MediaFile.id == Analysis.file_id)
        .where(Analysis.kind == row.kind, scope, visible_media_filter(), eligible(cfg or AnalysisConfig()))
        .order_by(Analysis.episode, Analysis.file_id)
    )
    if row.priority == MANUAL:
        query = query.where(Analysis.priority == MANUAL)
    return [(job, source) for job, source in await db.execute(query) if job.version == stamp(source, job.kind)]


async def process(row: Analysis, file: MediaFile, cfg: AnalysisConfig, generation: int):
    key = (row.file_id, row.kind)
    async with async_session_maker() as db:
        settings = await db.get(DetectionSettings, 1)
        if not settings or settings.generation != generation or stamp(file, row.kind) != row.version:
            return
        batch_rows = await group(db, row, cfg)
    if not any(j.file_id == row.file_id and j.version == row.version and j.state == "pending" for j, _ in batch_rows):
        return

    def snapshot(rows):
        return [(j.file_id, j.version, j.season, j.episode, j.priority, f.file_path) for j, f in rows]

    device = gpu(cfg) if cfg.acceleration != "cpu" else None
    if device:
        reserved.add(device.physical_id)
    active[key] = device.name if device else "CPU"
    start = monotonic()
    try:
        try:
            available = await asyncio.to_thread(lambda: [f for _, f in batch_rows if Path(f.file_path).is_file()])
            results = (
                await engine.analyze(
                    available, row.kind, row.season, device, {j.file_id: j.episode for j, _ in batch_rows}
                )
                if available
                else {}
            )
            for job, _ in batch_rows:
                if job.file_id not in results:
                    results[job.file_id] = engine.Result([], "Media file unavailable")
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            log.warning("Segment detection failed for %s: %s", key, exc)
            message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            results = {j.file_id: engine.Result([], message[:160]) for j, _ in batch_rows}
        elapsed = (monotonic() - start) / len(batch_rows)
        async with async_session_maker() as db:
            settings = await db.get(DetectionSettings, 1)
            if not settings or settings.generation != generation:
                return
            current = await group(db, row, cfg)
            if snapshot(current) != snapshot(batch_rows):
                return
            for job, _ in current:
                result = results[job.file_id]
                if result.error and job.state == "done":
                    continue
                if job.priority == MANUAL:
                    job.priority = 1
                    if result.error and job.segments:
                        job.state = "done"
                        continue
                job.state = "error" if result.error else "done"
                job.error = result.error
                job.segments = [part.model_dump() for part in result.segments]
                job.fingerprint = None
                job.elapsed = elapsed
                job.device = active[key]
            await db.commit()
            return next((job.error for job, _ in current if job.error), None)
    finally:
        if device:
            reserved.discard(device.physical_id)
        active.pop(key, None)


async def next_jobs(db: AsyncSession, cfg: AnalysisConfig, first: str = "intro", ready: set[str] | None = None):
    if not cfg.enabled:
        return []
    query = (
        select(Analysis, MediaFile)
        .join(MediaFile, MediaFile.id == Analysis.file_id)
        .where(Analysis.state == "pending", visible_media_filter(), eligible(cfg))
    )
    if not at_night(cfg, datetime.now().hour):
        query = query.where(Analysis.priority > 0)
    query = query.order_by(
        Analysis.priority.desc(),
        Analysis.season.desc(),
        Analysis.rank.desc(),
        Analysis.episode.desc(),
        Analysis.file_id.desc(),
    )
    # Alternate at equal priority, but always put new files ahead of the overnight backlog.
    candidates = []
    limit = min(video_budget.limit, cfg.workers)
    for kind in KINDS:
        candidates_query = query.where(Analysis.kind == kind)
        if cfg.paused or kind in cfg.paused_kinds:
            candidates_query = candidates_query.where(Analysis.priority == MANUAL)
        seasons = set()
        count = 0
        for row, file in await db.execute(candidates_query.limit(64)):
            if stamp(file, row.kind) != row.version or row.season in seasons:
                continue
            if row.season and kind == "intro":
                seasons.add(row.season)
            if ready is not None:
                ready.add(kind)
            candidates.append((count, row, file))
            count += 1
            if count >= limit:
                break
    candidates.sort(key=lambda c: (-c[1].priority, c[0], c[1].kind != first))
    return [(row, file) for _, row, file in candidates[:limit]]


async def batch(jobs, cfg, generation):
    tasks = {asyncio.create_task(process(row, file, cfg, generation)): row.kind for row, file in jobs}
    video_budget.active += len(tasks)
    try:
        pending = set(tasks)
        while pending and not (video_budget.playing or get_transcoder().scheduler.jobs):
            for task in pending:
                if tasks[task] in interrupt and not task.cancelling():
                    task.cancel()
            _, pending = await asyncio.wait(pending, timeout=0.5)
    finally:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        video_budget.active -= len(tasks)
        video_budget.changed.set()
    errors = {}
    for kind, result in zip(tasks.values(), results, strict=True):
        if isinstance(result, Exception):
            log.error("Analysis batch failed for %s", kind, exc_info=result)
            errors[kind] = type(result).__name__
            # Back off without dropping successful results or attributing a failure to the other task.
            await asyncio.sleep(1)
        if isinstance(result, str):
            errors[kind] = result
    return errors


async def run_batch(jobs, cfg, generation, runs):
    first = "credits" if jobs[0][0].kind == "intro" else "intro"
    with ExitStack() as stack:
        for kind in {row.kind for row, _ in jobs}:
            key = "segment_intro" if kind == "intro" else "segment_credits"
            if kind not in runs:
                label = "Intro detection" if kind == "intro" else "Credits detection"
                runs[kind] = start_background_run(key, f"activity.{key}", label)
            stack.enter_context(activity.track(key))
        errors = await batch(jobs, cfg, generation)
    for kind, error in errors.items():
        runs[kind].error = error
    return first


async def monitor_segments():
    global audio_unavailable
    revision = -1
    refresh = 0.0
    cfg = AnalysisConfig()
    runs: dict[str, JobExecutionRecord] = {}
    first = "intro"
    while True:
        try:
            if wake.is_set():
                refresh = 0
                for kind in runs.keys() & interrupt:
                    finish_background_run(runs.pop(kind), interrupted=True)
                interrupt.clear()
                wake.clear()
            ready: set[str] = set()
            async with async_session_maker() as db:
                settings = await ensure_settings(db)
                cfg = AnalysisConfig.model_validate(settings.config)
                jobs = []
                if cfg.enabled and not video_budget.playing and not get_transcoder().scheduler.jobs:
                    automatic = not cfg.paused and not set(KINDS).issubset(cfg.paused_kinds)
                    if automatic and (
                        monotonic() >= refresh or (revision != activity.revision and monotonic() >= refresh - 270)
                    ):
                        audio_unavailable = not await engine.chromaprint_available()
                        revision = activity.revision
                        await discover(db, settings, cfg)
                        refresh = monotonic() + 300
                    if video_budget.active == 0 and not wake.is_set():
                        jobs = await next_jobs(db, cfg, first, ready)
            if wake.is_set():
                continue
            for kind in runs.keys() - ready:
                stopped = not cfg.enabled or video_budget.playing or bool(get_transcoder().scheduler.jobs)
                finish_background_run(runs.pop(kind), interrupted=stopped)
            if jobs and not video_budget.active:
                first = await run_batch(jobs, cfg, settings.generation, runs)
                continue
        except asyncio.CancelledError:
            for run in runs.values():
                finish_background_run(run, interrupted=True)
            raise
        except Exception as exc:
            for run in runs.values():
                run.error = type(exc).__name__
                finish_background_run(run)
            runs.clear()
            log.exception("Media segment worker failed")
            refresh = 0
        with suppress(TimeoutError):
            await asyncio.wait_for(wake.wait(), 10 if cfg.enabled else 60)
