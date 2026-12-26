"""Bounded editorial projections; physical playback continues to use file IDs."""

import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, case, false, func, null, or_, select, true, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.models import Artwork, Library, MediaCardSchema, MediaFile, MediaItem, MediaItemFile, MediaView, UserItemState
from app.models.metadata import (
    Availability,
    CollectionMember,
    ItemCardSchema,
    ItemDetailSchema,
    ItemKind,
    ItemRating,
    LocalTrailerSchema,
    SeriesPreview,
    SeriesStatus,
    TrailerSchema,
)
from app.models.watchlist import FollowedTitle
from app.services.catalogue import visible_media_filter, watchlist_membership
from app.services.catalogue_filters import edition_order, tmdb_score
from app.services.collections import manual_leaves, memberships
from app.services.library_paths import library_roots
from app.services.local_trailers import local_trailer_ids
from app.services.metadata.portraits import detail_credits
from app.services.metadata.trailers import item_trailers
from app.services.remote_members import released_references
from app.services.scan_workers import prioritize_item
from app.services.titles import display_title, display_title_sql


def playable_title_filter(library_id: int | None = None) -> ColumnElement[bool]:
    """A visible file for the movie itself or at least one episode of a series."""
    # Probe the candidate's file links and stop at the first playable edition.
    # Materializing all playable IDs would read every episode even for one search hit.
    files = (
        select(MediaItemFile.item_id)
        .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
        .where(visible_media_filter(library_id))
        .correlate(MediaItem)
    )
    direct = files.where(MediaItemFile.item_id == MediaItem.id).exists()
    leaf = aliased(MediaItem)
    children = files.join(leaf, leaf.id == MediaItemFile.item_id).where(leaf.series_id == MediaItem.id)
    return or_(and_(MediaItem.series_id.is_(None), direct), children.exists())


def visible_item_filter(library_id: int | None = None) -> ColumnElement[bool]:
    # Collections shared between libraries are discoverable from either library.
    shared = (
        select(CollectionMember.collection_id)
        .join(MediaItem, MediaItem.id == CollectionMember.item_id)
        .where(_base_visible(library_id))
        .correlate(None)
    )
    return or_(_base_visible(library_id), and_(MediaItem.kind == "collection", MediaItem.id.in_(shared)))


def collection_sizes():
    """Count visible direct members once across provider and manual memberships."""
    members = union(
        select(MediaItem.collection_id, MediaItem.id.label("item_id")).where(MediaItem.collection_id.is_not(None)),
        select(CollectionMember.collection_id, CollectionMember.item_id),
    ).subquery()
    return (
        select(members.c.collection_id, func.count().label("metric"))
        .select_from(members)
        .join(MediaItem, MediaItem.id == members.c.item_id)
        .where(visible_item_filter())
        .group_by(members.c.collection_id)
        .subquery()
    )


def _base_visible(library_id: int | None = None) -> ColumnElement[bool]:
    """Metadata ownership never changes the existing nested-directory visibility rules."""
    owner, visible = library_roots(), library_roots()
    prefix = func.rtrim(visible.c.path, os.sep).concat(os.sep)
    libraries = (
        select(visible.c.id)
        .select_from(visible)
        .join(owner, owner.c.id == MediaItem.metadata_library_id)
        .where(
            visible.c.enabled.is_(True),
            or_(visible.c.id == owner.c.id, func.substr(owner.c.path, 1, func.length(prefix)) == prefix),
        )
    )
    if library_id is not None:
        libraries = libraries.where(visible.c.id == library_id)
    # An explicitly removed owner must not destroy the metadata of a still-visible physical file.
    # Keep the direct lookup on the item_id index. Combining it with the group
    # fallback in one join makes SQLite scan every file link for each unowned title.
    files = (
        select(MediaItemFile.item_id)
        .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
        .where(visible_media_filter(library_id))
        .correlate(MediaItem)
    )
    direct = files.where(MediaItemFile.item_id == MediaItem.id).exists()
    linked = aliased(MediaItem)
    series = case((MediaItem.kind == "series", MediaItem.id), else_=MediaItem.series_id)
    collection = case((MediaItem.kind == "collection", MediaItem.id), else_=MediaItem.collection_id)
    relatives = (
        select(linked.id)
        .where(or_(linked.series_id == series, linked.collection_id == collection))
        .correlate(MediaItem)
    )
    physical = or_(
        direct,
        and_(
            MediaItem.metadata_library_id.is_(None),
            or_(series.is_not(None), collection.is_not(None)),
            files.where(MediaItemFile.item_id.in_(relatives)).exists(),
        ),
    )
    # Older scans may have created standalone catalogue entries for extras.
    # Preserve their metadata and any other versions while excluding trailer-only entries.
    # Start with the partial trailer index, even when requesting a single poster.
    legacy_extras = (
        select(MediaItemFile.item_id)
        .where(MediaItemFile.media_file_id.in_(select(MediaFile.id).where(MediaFile.trailer_for.is_not(None))))
        .correlate(None)
    )
    return or_(and_(libraries.exists(), MediaItem.id.not_in(legacy_extras)), physical)


async def require_item(session: AsyncSession, item_id: int) -> MediaItem:
    item = await session.scalar(select(MediaItem).where(MediaItem.id == item_id, visible_item_filter()))
    if item is None:
        raise HTTPException(404, "Media item not found")
    return item


def artwork_url(artwork: Artwork) -> str:
    return f"/api/v1/items/{artwork.item_id}/images/{artwork.role}?v={artwork.sha256}"


CollectionSort = Literal[
    "count",
    "count_asc",
    "latest_added",
    "latest_added_asc",
    "latest_release",
    "latest_release_asc",
    "progress",
    "progress_asc",
]


def _container_children(ids: Sequence[int] | None, *, include_upcoming: bool = False):
    """With no page of container IDs, expand collections only for catalogue ordering."""
    manual = manual_leaves(ids)
    columns = (
        (MediaItem.parent_id, MediaItem.series_id, MediaItem.collection_id)
        if ids is not None
        else (MediaItem.collection_id,)
    )
    # Most items are movies or episodes. Hint SQLite to start with the selective
    # parent/series/collection index instead of walking the kind index per branch.
    children = union(
        *[
            select(column.label("container_id"), MediaItem.id.label("child_id")).where(
                column.in_(ids) if ids is not None else column.is_not(None),
                func.likely(MediaItem.kind.in_(("movie", "episode"))),
            )
            for column in columns
        ],
        select(manual.c.container_id, manual.c.child_id),
    ).subquery()
    query = (
        select(children.c.container_id, children.c.child_id, MediaItem.release_date, MediaItem.first_available_at)
        .join(MediaItem, MediaItem.id == children.c.child_id)
        .where(_base_visible())
    )
    if not include_upcoming:
        query = query.where(or_(MediaItem.release_date.is_(None), MediaItem.release_date <= datetime.now(UTC).date()))
        # Remote members cannot have a user state. Count each released gap once
        # per container, including a season also added via its series.
        gaps = released_references()
        parents = union(
            select(MediaItem.id.label("container_id"), MediaItem.id.label("parent_id")).where(
                MediaItem.id.in_(ids) if ids is not None else MediaItem.kind == "collection"
            ),
            select(MediaItem.series_id, MediaItem.id).where(
                MediaItem.kind == "season", MediaItem.series_id.in_(ids) if ids is not None else false()
            ),
            select(CollectionMember.collection_id, MediaItem.id)
            .join(
                MediaItem,
                or_(MediaItem.id == CollectionMember.item_id, MediaItem.series_id == CollectionMember.item_id),
            )
            .where(MediaItem.kind == "season", CollectionMember.collection_id.in_(ids) if ids is not None else true()),
        ).subquery()
        remote = (
            select(parents.c.container_id, null(), gaps.c.released, null())
            .select_from(parents)
            .join(gaps, gaps.c.parent_id == parents.c.parent_id)
            .join(MediaItem, MediaItem.id == parents.c.parent_id)
            .where(_base_visible())
        )
        return query.union_all(remote).subquery()
    return query.subquery()


def collection_metric(sort: CollectionSort, user_id: int):
    if sort in ("count", "count_asc"):
        return collection_sizes()
    added = sort in ("latest_added", "latest_added_asc")
    children = _container_children(None, include_upcoming=added)
    if sort in ("progress", "progress_asc"):
        query = select(
            children.c.container_id.label("collection_id"),
            func.avg(case((UserItemState.watched.is_(True), 1), else_=0)).label("metric"),
        ).outerjoin(UserItemState, and_(UserItemState.item_id == children.c.child_id, UserItemState.user_id == user_id))
    else:
        query = select(
            children.c.container_id.label("collection_id"),
            func.max(children.c.first_available_at if added else children.c.release_date).label("metric"),
        )
    return query.group_by(children.c.container_id).subquery()


async def _container_states(session: AsyncSession, user_id: int, ids: Sequence[int]) -> dict[int, tuple[int, int, int]]:
    """Aggregate seen state in SQL without loading every episode's metadata."""
    children = _container_children(ids)
    rows = await session.execute(
        select(
            children.c.container_id,
            func.count(),
            func.sum(case((UserItemState.watched.is_(True), 1), else_=0)),
            func.coalesce(func.max(UserItemState.state_revision), 0),
        )
        .outerjoin(UserItemState, and_(UserItemState.item_id == children.c.child_id, UserItemState.user_id == user_id))
        .group_by(children.c.container_id)
    )
    return {row[0]: (row[1], row[2], row[3]) for row in rows}


async def add_home_file_previews(session: AsyncSession, cards: list[MediaCardSchema]) -> None:
    """Preserve file IDs and playback for saved episodes and custom home rows."""
    ids = {card.item_id for card in cards if card.item_kind == "episode" and card.item_id}
    if not ids:
        return
    episode = aliased(MediaItem)
    rows = await session.execute(
        select(
            episode.id,
            episode.season_number,
            episode.episode_number,
            MediaItem.title,
            MediaItem.original_title,
            Artwork,
        )
        .select_from(MediaItem)
        .join(episode, episode.series_id == MediaItem.id)
        .outerjoin(Artwork, and_(Artwork.item_id == MediaItem.id, Artwork.role == "poster"))
        .where(episode.id.in_(ids), MediaItem.kind == "series", visible_item_filter())
    )
    by_episode = {row[0]: row[1:] for row in rows}
    for card in cards:
        if card.item_id and card.item_id in by_episode:
            card.season_number, card.episode_number, title, original, art = by_episode[card.item_id]
            card.series_preview = SeriesPreview(
                title=display_title(title, original), poster_url=artwork_url(art) if art else None
            )


async def add_series_previews(session: AsyncSession, cards: list[ItemCardSchema]) -> None:
    series_ids = {card.series_id for card in cards if card.kind == "episode" and card.series_id}
    if not series_ids:
        return
    rows = await session.execute(
        select(MediaItem.id, MediaItem.title, MediaItem.original_title, Artwork)
        .outerjoin(Artwork, and_(Artwork.item_id == MediaItem.id, Artwork.role == "poster"))
        .where(MediaItem.id.in_(series_ids), MediaItem.kind == "series", visible_item_filter())
    )
    previews = {
        key: SeriesPreview(title=display_title(title, original), poster_url=artwork_url(art) if art else None)
        for key, title, original, art in rows
    }
    for card in cards:
        if card.kind == "episode" and card.series_id:
            card.series_preview = previews.get(card.series_id)


async def item_cards(session: AsyncSession, user_id: int, item_ids: Sequence[int]) -> list[ItemCardSchema]:
    if not item_ids:
        return []
    rows = list(
        await session.execute(
            select(
                MediaItem,
                MediaItem.provider_data["year"].as_integer().label("discovered_year"),
                tmdb_score(),
                MediaItem.provider_data["series_status"].label("status"),
                MediaItem.provider_ids["tmdb"].as_string().label("tmdb"),
            )
            .where(MediaItem.id.in_(item_ids), visible_item_filter())
            .options(
                load_only(
                    MediaItem.id,
                    MediaItem.kind,
                    MediaItem.title,
                    MediaItem.original_title,
                    MediaItem.release_date,
                    MediaItem.parent_id,
                    MediaItem.series_id,
                    MediaItem.collection_id,
                    MediaItem.season_number,
                    MediaItem.episode_number,
                    MediaItem.hierarchy_complete,
                    MediaItem.metadata_status,
                )
            )
        )
    )
    items = [row[0] for row in rows]
    if not items:
        return []
    states = {
        state.item_id: state
        for state in await session.scalars(
            select(UserItemState).where(UserItemState.user_id == user_id, UserItemState.item_id.in_(item_ids))
        )
    }
    # Select the actual most recent resume edition, never carry seconds between editions.
    other_links = aliased(MediaItemFile)
    ranked = (
        select(
            MediaItemFile.item_id,
            MediaItemFile.start_seconds,
            MediaItemFile.end_seconds,
            select(func.count())
            .select_from(other_links)
            .where(other_links.media_file_id == MediaItemFile.media_file_id)
            .scalar_subquery()
            .label("link_count"),
            MediaFile.id.label("file_id"),
            MediaFile.thumbnail_path,
            MediaFile.duration,
            MediaView.position_seconds,
            MediaView.duration_seconds,
            MediaView.resume_active,
            func
            .row_number()
            .over(
                partition_by=MediaItemFile.item_id,
                order_by=edition_order(),
            )
            .label("rank"),
        )
        .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
        .outerjoin(MediaView, and_(MediaView.media_file_id == MediaFile.id, MediaView.user_id == user_id))
        .where(MediaItemFile.item_id.in_(item_ids), visible_media_filter())
        .subquery()
    )
    files = {row.item_id: row for row in await session.execute(select(ranked).where(ranked.c.rank == 1))}
    art_ids = set(item_ids)
    art_ids.update(id_ for item in items for id_ in (item.parent_id, item.series_id) if id_ is not None)
    artwork = {
        (art.item_id, art.role): art
        for art in await session.scalars(
            select(Artwork).where(Artwork.item_id.in_(art_ids), Artwork.role.in_(("poster", "still", "backdrop")))
        )
    }
    containers = [item.id for item in items if item.kind in ("series", "season", "collection")]
    aggregate = await _container_states(session, user_id, containers) if containers else {}
    available_containers: set[int] = set()
    if containers:
        available_rows = await session.execute(
            select(MediaItem.parent_id, MediaItem.series_id, MediaItem.collection_id)
            .join(MediaItemFile, MediaItemFile.item_id == MediaItem.id)
            .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
            .where(
                or_(
                    MediaItem.parent_id.in_(containers),
                    MediaItem.series_id.in_(containers),
                    MediaItem.collection_id.in_(containers),
                ),
                visible_media_filter(),
            )
            .distinct()
        )
        available_containers = {id_ for row in available_rows for id_ in row if id_ is not None}
        collection_ids = [item.id for item in items if item.kind == "collection"]
        if collection_ids:
            manual = manual_leaves(collection_ids)
            available_containers.update(
                await session.scalars(
                    select(manual.c.container_id)
                    .join(MediaItemFile, MediaItemFile.item_id == manual.c.child_id)
                    .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
                    .where(visible_media_filter())
                    .distinct()
                )
            )
    cards: dict[int, ItemCardSchema] = {}
    today = datetime.now(UTC).date()
    for row in rows:
        item = row[0]
        file = files.get(item.id)
        state = states.get(item.id)
        availability: Availability = "missing"
        if file is not None or item.id in available_containers:
            availability = "available"
        elif item.release_date and item.release_date > today:
            availability = "upcoming"
        elif item.metadata_status in ("pending", "error", "needs_identification"):
            availability = "incomplete"
        poster = next(
            (
                artwork[id_, "poster"]
                for id_ in (item.id, item.parent_id, item.series_id)
                if id_ is not None and (id_, "poster") in artwork
            ),
            None,
        )
        if item.kind == "episode":
            poster = (
                artwork.get((item.id, "backdrop"))
                or artwork.get((item.id, "still"))
                or artwork.get((item.id, "poster"))
            )
        total, seen, revision = aggregate.get(item.id, (0, 0, 0))
        position = (file.position_seconds or 0) if file else 0
        duration = (file.duration_seconds or file.duration) if file else None
        active = bool(file and file.resume_active)
        progress = 0.0
        playback_end = duration
        if file:
            if (
                file.start_seconds is not None
                and file.end_seconds is not None
                and file.start_seconds < file.end_seconds
            ):
                playback_end = file.end_seconds
                active = active and file.start_seconds <= position < file.end_seconds
                progress = 100 * max(0, position - file.start_seconds) / (file.end_seconds - file.start_seconds)
            elif file.link_count > 1:
                active = False
            elif duration and duration > 0:
                progress = 100 * position / duration
        cards[item.id] = ItemCardSchema(
            remote=not file
            and item.kind == "episode"
            and item.parent_id is not None
            and item.episode_number is not None
            and item.season_number is not None
            and item.metadata_status == "ready",
            remote_movie_id=int(row.tmdb)
            if item.kind == "movie"
            and not file
            and row.tmdb
            and str(row.tmdb).isdecimal()
            and len(str(row.tmdb)) <= 18
            and int(row.tmdb) > 0
            else None,
            tmdb_score=row.tmdb_score,
            series_status=stored_series_status(row.status, row.tmdb) if item.kind == "series" else None,
            id=item.id,
            kind=cast("ItemKind", item.kind),
            title=display_title(item.title, item.original_title),
            original_title=item.original_title,
            year=item.release_date.year if item.release_date else row.discovered_year,
            release_date=item.release_date,
            parent_id=item.parent_id,
            series_id=item.series_id,
            collection_id=item.collection_id,
            season_number=item.season_number,
            episode_number=item.episode_number,
            poster_url=artwork_url(poster)
            if poster
            else (f"/api/v1/media/{file.file_id}/thumbnail" if file and file.thumbnail_path else None),
            availability=availability,
            playable_file_id=file.file_id if file else None,
            watched=(total > 0 and total == seen) if item.id in aggregate else bool(state and state.watched),
            watched_member_count=seen if item.kind == "collection" else None,
            watched_episode_count=seen if item.kind in ("series", "season") else 0,
            state_revision=revision if item.id in aggregate else (state.state_revision if state else 0),
            position_seconds=position if active else ((file.start_seconds or 0) if file else 0),
            duration_seconds=duration,
            remaining_seconds=max(0, playback_end - position) if active and playback_end else None,
            progress_percent=min(100, max(0, progress)) if active else 0,
            resume_active=active,
            hierarchy_complete=item.hierarchy_complete,
            metadata_status=item.metadata_status,
        )
    return [cards[id_] for id_ in item_ids if id_ in cards]


def item_age_rating(item: MediaItem) -> str | None:
    """Never infer a jurisdiction from a language or show another title's rating."""
    ratings = (item.provider_data or {}).get(f"{item.kind}_ratings") or {}
    tmdb_id = (item.provider_ids or {}).get("tmdb")
    if item.kind not in ("movie", "series") or not tmdb_id or ratings.get("tmdb") != tmdb_id:
        return None
    region = item.metadata_locale.partition("-")[2]
    return ratings.get("countries", {}).get(region)


def current_series_status(status: str | None, air_dates: Sequence[str]) -> SeriesStatus | None:
    # Re-evaluate the seven-day window on read, even between metadata refreshes.
    if status == "returning":
        today = datetime.now(UTC).date()
        start, end = today.isoformat(), (today + timedelta(days=7)).isoformat()
        if any(start <= day < end for day in air_dates):
            return "airing"
    return cast("SeriesStatus | None", status)


def stored_series_status(status: dict | None, tmdb: str | None) -> SeriesStatus | None:
    if not status or not tmdb or status.get("tmdb") != tmdb:
        return None
    return current_series_status(status.get("value"), status.get("air_dates", []))


async def get_item_detail(session: AsyncSession, user_id: int, item_id: int) -> ItemDetailSchema:
    item = await require_item(session, item_id)
    prioritize_item(item.series_id or item.id)
    cards = await item_cards(session, user_id, [item_id])
    await add_series_previews(session, cards)
    file_ids = list(
        await session.scalars(
            select(MediaItemFile.media_file_id)
            .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
            .where(MediaItemFile.item_id == item_id, visible_media_filter())
            .order_by(MediaItemFile.position, MediaFile.id)
        )
    )
    multi = bool(
        file_ids
        and await session.scalar(
            select(MediaItemFile.item_id)
            .where(MediaItemFile.media_file_id.in_(file_ids), MediaItemFile.item_id != item_id)
            .limit(1)
        )
    )
    backdrop = await session.scalar(
        select(Artwork)
        .where(Artwork.item_id.in_([item_id, item.series_id or item_id]), Artwork.role == "backdrop")
        .order_by((Artwork.item_id == item_id).desc())
        .limit(1)
    )
    credits = detail_credits(item.id, item.credits)
    if (
        item.kind in ("episode", "season")
        and item.series_id
        and not item.locked
        and "credits" not in item.locked_fields
    ):
        # Keep the regular cast on the series, not duplicated on every episode.
        regular = await session.scalar(
            select(MediaItem.credits).where(MediaItem.id == item.series_id, visible_item_filter())
        )
        if regular:
            credits = detail_credits(item.series_id, regular) + credits
    score = (item.provider_data or {}).get("tmdb_score", {})
    if not score.get("tmdb") or score["tmdb"] != item.provider_ids.get("tmdb"):
        score = {}
    trailers: list[LocalTrailerSchema | TrailerSchema] = [
        LocalTrailerSchema(media_file_id=file_id) for file_id in await local_trailer_ids(session, item, file_ids)
    ]
    trailers.extend(item_trailers(item))
    rating = await session.get(ItemRating, (user_id, item.id))
    tmdb = str(item.provider_ids.get("tmdb") or "")
    followed = None
    if item.kind in ("movie", "series") and tmdb.isdecimal() and len(tmdb) <= 18:
        followed = await session.get(FollowedTitle, (user_id, item.kind, int(tmdb)))
    layout = "seasons"
    if item.kind == "series":
        direct = MediaItem.parent_id == item.id
        kinds = set(
            await session.scalars(
                select(direct)
                .distinct()
                .where(MediaItem.series_id == item.id, MediaItem.kind == "episode", visible_item_filter())
            )
        )
        if True in kinds:
            layout = "mixed" if False in kinds else "direct"
    return ItemDetailSchema(
        episode_layout=layout,
        followed_tmdb_id=followed.tmdb_id if followed else None,
        my_rating=rating.stars if rating else None,
        association_detached=bool((item.provider_data or {}).get("detached")),
        collections=await memberships(session, item, visible=visible_item_filter()),
        trailer=trailers[0] if trailers else None,
        trailers=trailers,
        tmdb_vote_count=score.get("vote_count"),
        **cards[0].model_dump(),
        age_rating=item_age_rating(item),
        overview=item.overview,
        tagline=item.tagline,
        metadata_locale=item.metadata_locale,
        aliases=item.aliases,
        genres=item.genres,
        keywords=item.keywords,
        credits=credits,
        provider_ids=item.provider_ids,
        backdrop_url=artwork_url(backdrop) if backdrop else None,
        file_ids=file_ids,
        multi_episode_file=multi,
        order_confirmed=item.order_confirmed,
        in_watchlist=bool(
            followed
            or (
                cards[0].playable_file_id
                and await session.scalar(
                    select(watchlist_membership(user_id))
                    .select_from(MediaFile)
                    .where(MediaFile.id == cards[0].playable_file_id)
                )
            )
        ),
    )


async def refresh_library_metadata(session: AsyncSession, library: Library) -> None:
    from app.services.metadata import enqueue_metadata

    items = await session.scalars(select(MediaItem).where(MediaItem.metadata_library_id == library.id))
    for item in items:
        item.metadata_locale = library.metadata_locale
        item.generation += 1
        item.revision += 1
        if item.kind in ("movie", "series", "collection"):
            await enqueue_metadata(session, item)


async def enrich_file_cards[Card: MediaCardSchema](
    session: AsyncSession, user_id: int, cards: list[Card]
) -> list[Card]:
    """One bounded extra query for legacy file cards, never fetch full editorial payloads."""
    if not cards:
        return cards
    own_art, still, fallback = aliased(Artwork), aliased(Artwork), aliased(Artwork)
    rows = await session.execute(
        select(
            MediaItemFile.media_file_id,
            MediaItem.id,
            display_title_sql,
            MediaItem.release_date,
            MediaItem.provider_data["discovery"]["year"].as_integer(),
            UserItemState.watched,
            UserItemState.state_revision,
            MediaItem.kind,
            func.coalesce(still.role, fallback.role, own_art.role),
            func.coalesce(still.sha256, fallback.sha256, own_art.sha256),
            MediaFile.thumbnail_path,
            MediaItem.metadata_status,
            tmdb_score(),
        )
        .select_from(MediaItemFile)
        .join(MediaItem, MediaItem.id == MediaItemFile.item_id)
        .outerjoin(UserItemState, and_(UserItemState.item_id == MediaItem.id, UserItemState.user_id == user_id))
        .outerjoin(own_art, and_(own_art.item_id == MediaItem.id, own_art.role == "poster"))
        .outerjoin(still, and_(still.item_id == MediaItem.id, MediaItem.kind == "episode", still.role == "backdrop"))
        .outerjoin(
            fallback, and_(fallback.item_id == MediaItem.id, MediaItem.kind == "episode", fallback.role == "still")
        )
        .join(MediaFile, MediaFile.id == MediaItemFile.media_file_id)
        .where(MediaItemFile.media_file_id.in_([card.id for card in cards]))
        .order_by(MediaItemFile.media_file_id, MediaItemFile.position, MediaItem.id)
    )
    linked = {}
    for row in rows:
        linked.setdefault(row[0], row)
    for card in cards:
        row = linked.get(card.id)
        if row:
            _, item_id, title, released, year, watched, revision, kind, role, digest, thumbnail, status, score = row
            card.tmdb_score = score
            card.metadata_status = status
            card.item_kind = kind
            card.item_id, card.title, card.year = item_id, title, released.year if released else year
            card.watched = bool(watched)
            card.state_revision = revision or 0
            if role:
                card.poster_url = f"/api/v1/items/{item_id}/images/{role}?v={digest}"
            elif thumbnail:
                card.poster_url = card.thumbnail_url
        elif card.user_view:
            card.watched = card.user_view.watched
    return cards
