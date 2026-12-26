"""Choose the logical successor before looking for playable files."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.models import MediaFile, MediaView, Settings
from app.models.metadata import CollectionMember, ItemCardSchema, MediaItem, MediaItemFile, UserItemState
from app.services.catalogue import visible_media_filter
from app.services.collections import member_filter
from app.services.item_catalogue import require_item, visible_item_filter
from app.services.remote_members import OrderEntry, missing_slots
from app.services.titles import sort_title_sql

ContinuationStatus = Literal["ready", "missing", "upcoming", "unknown_order", "complete"]
_ORDER_FIELDS = tuple(getattr(MediaItem, field) for field in OrderEntry._fields)


@dataclass(slots=True)
class ContinuationChoice:
    status: ContinuationStatus
    item_id: int | None = None
    media_file_id: int | None = None
    position_seconds: float = 0
    remote: ItemCardSchema | None = None


def _contiguous_numbers(numbers: list[int]) -> bool:
    return bool(numbers) and sorted(numbers) == list(range(1, len(numbers) + 1))


type SequenceMember = MediaItem | OrderEntry | ItemCardSchema


def _absolute_order(root: MediaItem, items: list[SequenceMember]) -> list[SequenceMember] | None:
    # Old scans may have created empty TMDB seasons before file numbering was detected.
    episodes = [item for item in items if not isinstance(item, ItemCardSchema) and item.kind == "episode"]
    if any(
        item.parent_id != root.id
        or item.series_id != root.id
        or item.season_number is not None
        or not item.order_confirmed
        or (item.episode_number or 0) < 1
        for item in episodes
    ):
        return None
    if len({item.episode_number for item in episodes}) != len(episodes):
        return None
    return sorted(episodes, key=lambda item: item.episode_number or 0)


def ordered_leaves(root: MediaItem, items: list[SequenceMember]) -> list[SequenceMember] | None:
    """Do not use filenames, available files, IDs or scan order to invent an order."""
    if root.kind == "movie":
        return [root]
    if root.kind == "series" and any(item.kind == "episode" and item.parent_id == root.id for item in items):
        return _absolute_order(root, items)
    if not root.hierarchy_complete or not root.order_confirmed:
        return None
    if root.kind == "collection":
        leaves = [item for item in items if item.kind == "movie" and item.collection_id == root.id]
        dates = [item.release_date for item in leaves]
        if None in dates or len(set(dates)) != len(dates):
            return None
        return sorted(leaves, key=lambda item: item.release_date or date.min)
    if root.kind not in {"series", "season"} or (root.kind == "season" and root.season_number == 0):
        return None
    seasons = {item.id: item for item in items if not isinstance(item, ItemCardSchema) and item.kind == "season"}
    if root.kind == "season":
        seasons[root.id] = root
    # Specials are isolated from the main sequence until an explicit supported
    # ordering is supplied; an autoplay request originating from one is refused.
    main_seasons = [season for season in seasons.values() if season.season_number != 0]
    numbers = [season.season_number for season in main_seasons]
    if None in numbers or len(set(numbers)) != len(numbers):
        return None
    ordered_numbers = sorted(number for number in numbers if number is not None)
    if root.kind == "series" and ordered_numbers != list(range(1, len(ordered_numbers) + 1)):
        return None
    if any(not season.hierarchy_complete or not season.order_confirmed for season in main_seasons):
        return None
    leaves = [item for item in items if item.kind == "episode" and item.season_number != 0]
    keys = []
    by_season: dict[int, list[int]] = {number: [] for number in ordered_numbers}
    for item in leaves:
        parent = seasons.get(item.parent_id) if item.parent_id is not None else None
        if (
            item.season_number is None
            or item.season_number < 1
            or item.episode_number is None
            or item.episode_number < 1
            or parent is None
            or parent.season_number != item.season_number
            or (root.kind == "series" and (item.series_id != root.id or parent.parent_id != root.id))
        ):
            return None
        keys.append((item.season_number, item.episode_number))
        by_season[item.season_number].append(item.episode_number)
    if not all(_contiguous_numbers(numbers) for numbers in by_season.values()):
        return None
    return [item for _key, item in sorted(zip(keys, leaves, strict=True), key=lambda pair: pair[0])]


async def _hierarchy(session: AsyncSession, source: MediaItem) -> tuple[MediaItem, list[SequenceMember]]:
    root = source
    if source.kind == "episode" and source.series_id is not None:
        root = await require_item(session, source.series_id)
    elif source.kind == "movie" and source.collection_id is not None:
        root = await require_item(session, source.collection_id)
    if root.kind == "series":
        condition = or_(MediaItem.series_id == root.id, MediaItem.parent_id == root.id)
    elif root.kind == "season":
        condition = MediaItem.parent_id == root.id
    elif root.kind == "collection":
        condition = MediaItem.collection_id == root.id
    else:
        return root, [root]
    items = list(
        await session.scalars(
            select(MediaItem)
            .options(load_only(*_ORDER_FIELDS))
            .where(
                condition,
                MediaItem.metadata_library_id == root.metadata_library_id,
            )
        )
    )
    return root, [*items, *await missing_slots(session, [root], items)]


def choose_logical_target(
    root: MediaItem,
    items: list[SequenceMember],
    watched: set[int],
    source: MediaItem,
    mode: Literal["next", "continue"],
) -> ContinuationChoice:
    if source.kind == "episode" and source.season_number == 0:
        return ContinuationChoice("unknown_order")
    leaves = ordered_leaves(root, items)
    if leaves is None:
        return ContinuationChoice("unknown_order")
    if mode == "next":
        index = next((index for index, item in enumerate(leaves) if item.id == source.id), None)
        if index is None:
            return ContinuationChoice("unknown_order")
        target = leaves[index + 1] if index + 1 < len(leaves) else None
    else:
        target = next((item for item in leaves if item.id not in watched), None)
        if root.kind == "movie":
            target = root  # Explicitly continuing a standalone movie also supports rewatching.
    return _target_choice(leaves, target)


def _target_choice(leaves: list[SequenceMember], target: SequenceMember | None) -> ContinuationChoice:
    if target and target.kind == "episode" and target.season_number is None:
        index = leaves.index(target)
        if index and target.episode_number != (leaves[index - 1].episode_number or 0) + 1:
            return ContinuationChoice("missing")
    if isinstance(target, ItemCardSchema):
        return _unavailable(target)
    return ContinuationChoice("missing", target.id) if target is not None else ContinuationChoice("complete")


def _unavailable(target: ItemCardSchema) -> ContinuationChoice:
    return ContinuationChoice("upcoming" if target.availability == "upcoming" else "missing", remote=target)


async def _resolve_files(
    session: AsyncSession,
    user_id: int,
    choices: list[ContinuationChoice],
    *,
    resume: bool,
    check_files: bool = False,
    now: datetime | None = None,
) -> None:
    now = now or datetime.now(UTC).replace(tzinfo=None)
    ids = [choice.item_id for choice in choices if choice.item_id is not None]
    if not ids:
        return
    items = {
        item.id: item
        for item in await session.scalars(
            select(MediaItem).options(load_only(MediaItem.id, MediaItem.release_date)).where(MediaItem.id.in_(ids))
        )
    }
    rows = list(
        (
            await session.execute(
                select(MediaItemFile, MediaFile, MediaView)
                .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
                .outerjoin(MediaView, and_(MediaView.media_file_id == MediaFile.id, MediaView.user_id == user_id))
                .where(MediaItemFile.item_id.in_(ids), visible_media_filter())
                .order_by(
                    MediaView.resume_active.desc().nullslast(),
                    MediaView.last_viewed_at.desc().nullslast(),
                    MediaItemFile.position,
                    MediaFile.id,
                )
            )
        ).all()
    )
    counts = dict(
        (
            await session.execute(
                select(MediaItemFile.media_file_id, func.count())
                .where(MediaItemFile.media_file_id.in_([row[1].id for row in rows]))
                .group_by(MediaItemFile.media_file_id)
            )
        ).all()
    )
    by_item = {}
    for row in rows:
        by_item.setdefault(row[0].item_id, []).append(row)
    for choice in choices:
        item = items.get(choice.item_id) if choice.item_id is not None else None
        if item is None:
            continue
        if item.release_date and item.release_date > now.date():
            choice.status = "upcoming"
            continue
        ambiguous = False
        for link, file, view in by_item.get(item.id, []):
            bounded = (
                link.start_seconds is not None
                and link.end_seconds is not None
                and 0 <= link.start_seconds < link.end_seconds
            )
            if counts.get(file.id, 0) > 1 and not bounded:
                ambiguous = True
                continue
            if check_files and not await asyncio.to_thread(Path(file.file_path).is_file):
                continue
            position = link.start_seconds or 0
            if (
                resume
                and view is not None
                and view.resume_active
                and (
                    not bounded
                    or (
                        link.start_seconds is not None
                        and link.end_seconds is not None
                        and link.start_seconds <= view.position_seconds < link.end_seconds
                    )
                )
            ):
                position = view.position_seconds
            choice.status, choice.media_file_id, choice.position_seconds = "ready", file.id, position
            break
        else:
            choice.status = "unknown_order" if ambiguous else "missing"


async def _collection_series(
    session: AsyncSession, user_id: int, members: list[SequenceMember]
) -> dict[int, ContinuationChoice]:
    """Resolve grouped titles in batches, without checking files for every completed series."""
    parents = {
        member.id: member for member in members if isinstance(member, MediaItem) and member.kind in ("series", "season")
    }
    if not parents:
        return {}
    rows = await session.execute(
        select(MediaItem, UserItemState.watched)
        .options(load_only(*_ORDER_FIELDS))
        .outerjoin(UserItemState, and_(UserItemState.item_id == MediaItem.id, UserItemState.user_id == user_id))
        .where(or_(MediaItem.series_id.in_(parents), MediaItem.parent_id.in_(parents)), visible_item_filter())
    )
    items = []
    watched = set()
    for item, seen in rows:
        items.append(item)
        if seen:
            watched.add(item.id)
    children: dict[int, list[SequenceMember]] = {key: [] for key in parents}
    slots = await missing_slots(session, list(parents.values()), items)
    for child in (*items, *slots):
        for key in {child.series_id, child.parent_id}:
            if (
                key is not None
                and key in parents
                and (isinstance(child, ItemCardSchema) or child.metadata_library_id == parents[key].metadata_library_id)
            ):
                children[key].append(child)
    return {
        key: choose_logical_target(parent, children[key], watched, parent, "continue")
        for key, parent in parents.items()
    }


async def _collection_start(
    session: AsyncSession, user_id: int, root: MediaItem, *, check_files: bool
) -> ContinuationChoice | None:
    """Manual members participate in explicit play only, in the order shown on the collection page."""
    manual = await session.scalar(
        select(CollectionMember.item_id).where(CollectionMember.collection_id == root.id).limit(1)
    )
    if manual is None:
        return None
    if root.provider_ids.get("tmdb") and not (root.order_confirmed and root.hierarchy_complete):
        return ContinuationChoice("unknown_order")
    rows = await session.execute(
        select(MediaItem, UserItemState.watched)
        .options(load_only(*_ORDER_FIELDS))
        .outerjoin(UserItemState, and_(UserItemState.item_id == MediaItem.id, UserItemState.user_id == user_id))
        .where(member_filter(root.id), visible_item_filter())
        .order_by(
            MediaItem.release_date.asc().nullslast(),
            MediaItem.season_number.asc().nullslast(),
            MediaItem.episode_number.asc().nullslast(),
            sort_title_sql,
            MediaItem.id,
        )
    )
    members: list[SequenceMember] = [item for item, watched in rows if not watched]
    members.extend(await missing_slots(session, [root], []))
    members.sort(key=lambda member: (member.release_date is None, member.release_date))
    grouped = await _collection_series(session, user_id, members)
    for member in members:
        if isinstance(member, ItemCardSchema):
            return _unavailable(member)
        choice = grouped.get(member.id) or ContinuationChoice("missing", member.id)
        if choice.status == "complete":
            continue
        await _resolve_files(session, user_id, [choice], resume=True, check_files=check_files)
        return choice
    return ContinuationChoice("complete")


async def resolve_continuation(
    session: AsyncSession,
    user_id: int,
    item_id: int,
    mode: Literal["next", "continue"] = "continue",
    *,
    check_files: bool = False,
) -> ContinuationChoice:
    source = await require_item(session, item_id)
    if source.kind == "collection" and mode == "continue":
        manual = await _collection_start(session, user_id, source, check_files=check_files)
        if manual is not None:
            return manual
    if mode == "next":
        shared_files = (
            select(MediaItemFile.media_file_id).group_by(MediaItemFile.media_file_id).having(func.count() > 1)
        )
        if (
            await session.scalar(
                select(MediaItemFile.media_file_id)
                .where(
                    MediaItemFile.item_id == source.id,
                    MediaItemFile.media_file_id.in_(shared_files),
                )
                .limit(1)
            )
            is not None
        ):
            # The player currently emits ended for the physical file, not for an
            # episode segment. Advancing from E1 after E1+E2 ended would replay E2.
            return ContinuationChoice("unknown_order")
    root, items = await _hierarchy(session, source)
    watched = set(
        await session.scalars(
            select(UserItemState.item_id).where(
                UserItemState.user_id == user_id,
                UserItemState.item_id.in_([item.id for item in items if isinstance(item, MediaItem)]),
                UserItemState.watched.is_(True),
            )
        )
    )
    choice = choose_logical_target(root, items, watched, source, mode)
    await _resolve_files(session, user_id, [choice], resume=mode == "continue", check_files=check_files)
    return choice


def _resume_query(user_id: int):
    # Resolve ambiguous files in SQL, before pagination. A file may also
    # link to hidden titles, so count siblings independently of visibility.
    other = aliased(MediaItemFile)
    sibling = (
        select(other.item_id)
        .where(
            other.media_file_id == MediaItemFile.media_file_id,
            other.item_id != MediaItemFile.item_id,
        )
        .exists()
    )
    start, end = MediaItemFile.start_seconds, MediaItemFile.end_seconds
    bounded = and_(start.is_not(None), end.is_not(None), start >= 0, end > start)
    position = MediaView.position_seconds
    return (
        select(MediaItemFile.item_id, MediaFile.id, position)
        .select_from(MediaView)
        .join(MediaFile, MediaFile.id == MediaView.media_file_id)
        .join(MediaItemFile, MediaItemFile.media_file_id == MediaFile.id)
        .join(MediaItem, MediaItem.id == MediaItemFile.item_id)
        .where(
            MediaView.user_id == user_id,
            MediaView.resume_active.is_(True),
            # A visible direct link already satisfies the physical branch of visible_item_filter.
            visible_media_filter(),
            or_(and_(bounded, position - start > 10, position < end), and_(~bounded, ~sibling, position > 10)),
        )
    )


async def resume_choices(session: AsyncSession, user_id: int, limit: int | None = 24) -> list[ContinuationChoice]:
    query = _resume_query(user_id).order_by(MediaView.last_viewed_at.desc(), MediaItem.id, MediaFile.id)
    choices: dict[int, ContinuationChoice] = {}
    result = await session.stream(query.execution_options(yield_per=128))
    try:
        async for item_id, file_id, seconds in result:
            choices.setdefault(item_id, ContinuationChoice("ready", item_id, file_id, seconds))
            if limit is not None and len(choices) >= limit:
                break
    finally:
        await result.close()
    return list(choices.values())


async def next_up_choices(
    session: AsyncSession, user_id: int, limit: int = 24, now: datetime | None = None
) -> list[ContinuationChoice]:
    """Batch hierarchies/states/files; expiry never depends on polling or a later candidate's availability."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    root_id = case(
        (MediaItem.kind == "episode", MediaItem.series_id), (MediaItem.kind == "movie", MediaItem.collection_id)
    )
    activity_rows = await session.execute(
        select(root_id, func.max(UserItemState.last_activity_at))
        .join(UserItemState, UserItemState.item_id == MediaItem.id)
        .where(
            UserItemState.user_id == user_id,
            UserItemState.watched.is_(True),
            UserItemState.last_activity_at.is_not(None),
            root_id.is_not(None),
            visible_item_filter(),
        )
        .group_by(root_id)
    )
    activity = {id_: timestamp for id_, timestamp in activity_rows if id_ is not None and timestamp is not None}
    if not activity:
        return []
    settings = await session.get(Settings, 1)
    days = settings.next_up_retention_days if settings else 90
    cutoff = now - timedelta(days=days) if days else None
    if cutoff:
        # A newly available successor can revive an old series. Exclude only
        # roots for which no possible successor could meet the cutoff.
        recent = {key for key, stamp in activity.items() if stamp >= cutoff}
        if len(recent) < len(activity):
            for series, collection in await session.execute(
                select(MediaItem.series_id, MediaItem.collection_id)
                .where(MediaItem.id.in_(select(MediaItem.id).where(MediaItem.first_available_at >= cutoff)))
                .distinct()
            ):
                recent.update(key for key in (series, collection) if key is not None)
        activity = {key: stamp for key, stamp in activity.items() if key in recent}
    if not activity:
        return []
    # Exclude active roots before loading their hierarchies. Reuse the exact
    # resume predicate, including bounded multi-episode files and visibility.
    active = await session.execute(
        _resume_query(user_id)
        .with_only_columns(MediaItem.series_id, MediaItem.collection_id)
        .where(or_(MediaItem.series_id.is_not(None), MediaItem.collection_id.is_not(None)))
        .distinct()
    )
    for row in active:
        for id_ in row:
            if id_ is not None:
                activity.pop(id_, None)
    # Resolve the recent prefix first. Every unseen root is bounded by
    # its activity and the latest first availability anywhere in the catalogue.
    # A strict inequality preserves the item-id tie break.
    ordered = sorted(activity, key=activity.__getitem__, reverse=True)
    prefix = max(96, limit * 2)
    ready, candidates = [], []
    if len(ordered) > prefix:
        newest = await session.scalar(select(func.max(MediaItem.first_available_at)))
        bound = max(activity[ordered[prefix]], newest or datetime.min)
        if activity[ordered[limit - 1]] > bound:
            first = await _next_batch(session, user_id, tuple(ordered[:prefix]), activity, cutoff)
            certain = [row for row in first if row[0] > bound]
            ready = await _ready_choices(session, user_id, certain, limit, now)
            if len(ready) == limit:
                return ready
            candidates = [row for row in first if row[0] <= bound]
            ordered = ordered[prefix:]
    for batch in batched(ordered, 256):
        candidates.extend(await _next_batch(session, user_id, batch, activity, cutoff))
    return ready + await _ready_choices(session, user_id, candidates, limit - len(ready), now)


async def _ready_choices(
    session: AsyncSession,
    user_id: int,
    candidates: list[tuple[datetime, ContinuationChoice]],
    limit: int,
    now: datetime,
) -> list[ContinuationChoice]:
    candidates.sort(key=lambda row: (row[0], row[1].item_id), reverse=True)
    ready = []
    for group in batched(candidates, max(64, limit)):
        choices = [choice for _, choice in group]
        await _resolve_files(session, user_id, choices, resume=True, now=now)
        ready.extend(choice for choice in choices if choice.status == "ready")
        if len(ready) >= limit:
            break
    return ready[:limit]


def _next_unseen(root: MediaItem, items: list[SequenceMember], watched: dict[int, datetime]) -> ContinuationChoice:
    leaves = ordered_leaves(root, items)
    if not leaves:
        return ContinuationChoice("unknown_order")
    # Bulk changes share a timestamp. Break ties in episode or release order.
    anchor = max(
        ((watched[item.id], i) for i, item in enumerate(leaves) if item.id in watched),
        default=None,
    )
    if anchor is None:
        return ContinuationChoice("complete")
    target = next((item for item in leaves[anchor[1] + 1 :] if item.id not in watched), None)
    return _target_choice(leaves, target)


async def _next_batch(
    session: AsyncSession,
    user_id: int,
    batch: tuple[int, ...],
    activity: dict[int, datetime],
    cutoff: datetime | None,
) -> list[tuple[datetime, ContinuationChoice]]:
    roots = list(
        await session.scalars(
            select(MediaItem)
            .options(load_only(*_ORDER_FIELDS))
            .where(MediaItem.id.in_(batch), MediaItem.kind.in_(["series", "collection"]), visible_item_filter())
        )
    )
    items = []
    watched = {}
    for row in await session.execute(
        select(*_ORDER_FIELDS, UserItemState.watched, UserItemState.last_activity_at)
        .outerjoin(UserItemState, and_(UserItemState.item_id == MediaItem.id, UserItemState.user_id == user_id))
        .where(
            or_(MediaItem.series_id.in_(batch), MediaItem.collection_id.in_(batch), MediaItem.parent_id.in_(batch)),
            visible_item_filter(),
        )
    ):
        item = OrderEntry(*row[:-2])
        items.append(item)
        if row[-2]:
            watched[item.id] = row[-1] or datetime.min
    candidates = []
    by_id = {item.id: item for item in items}
    roots_by_id = {root.id: root for root in roots}
    children_by_root: dict[int, list[SequenceMember]] = {root.id: [] for root in roots}
    # Group once instead of scanning every episode for every active series.
    # Deduplicate parent/series IDs: a season belongs to the same root via both.
    for item in items:
        for id_ in {item.series_id, item.collection_id, item.parent_id}:
            root = roots_by_id.get(id_) if id_ is not None else None
            if root is not None and item.metadata_library_id == root.metadata_library_id:
                children_by_root[root.id].append(item)
    for slot in await missing_slots(session, roots, items):
        root_id = slot.collection_id or slot.series_id
        if root_id in children_by_root:
            children_by_root[root_id].append(slot)
    for root in roots:
        choice = _next_unseen(root, children_by_root[root.id], watched)
        selected = by_id.get(choice.item_id) if choice.item_id is not None else None
        if selected is None:
            continue
        relevant = max(activity[root.id], selected.first_available_at or datetime.min)
        if cutoff and relevant < cutoff:
            continue
        candidates.append((relevant, choice))
    return candidates
