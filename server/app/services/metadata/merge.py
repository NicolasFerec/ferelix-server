"""Lock-aware provider merges and identity-preserving catalogue reconciliation."""

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.metadata import Artwork, MediaItem, MediaItemFile, UserItemState
from app.models.playback_session import PlaybackSession

from .types import EDITABLE_FIELDS, IdentificationRequired, MetadataConflict, MetadataProposal


def content_hash(fields: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def merge_proposal(item: MediaItem, proposal: MetadataProposal, mode: str = "unlocked") -> dict[str, Any]:
    """Pure merge preserves manual empty values and every locked field, including identity."""
    if item.locked:
        return {}
    values: dict[str, Any] = {}
    provenance = dict(item.provenance or {})
    for name, value in proposal.fields.items():
        if name not in EDITABLE_FIELDS or name in (item.locked_fields or []):
            continue
        if mode == "missing" and getattr(item, name) not in (None, "", [], {}):
            continue
        if value is None or (name == "title" and not value):
            continue
        if name == "provider_ids":
            value = {**(item.provider_ids or {}), **value}
        values[name] = value
        provenance[name] = proposal.provenance.get(name, {"source": "provider"})
    values["provenance"] = provenance
    values["locked_fields"] = sorted(set(item.locked_fields or []) | set(proposal.locked_fields))
    values["locked"] = proposal.locked
    if "order" not in (item.locked_fields or []):
        values["order_confirmed"] = proposal.order_confirmed or item.order_confirmed
    values["hierarchy_complete"] = proposal.hierarchy_complete or item.hierarchy_complete
    values["revision"] = item.revision + 1
    values["content_hash"] = content_hash({name: values.get(name, getattr(item, name)) for name in EDITABLE_FIELDS})
    values["metadata_status"] = "ready"
    values["provider_data"] = {
        **(item.provider_data or {}),
        "last_proposal": {
            "fields": json.loads(json.dumps(proposal.fields, default=str)),
            "provenance": proposal.provenance,
        },
    }
    return values


async def _save_proposal(
    session: AsyncSession,
    item: MediaItem,
    proposal: MetadataProposal,
    generation: int,
    revision: int,
    mode: str = "unlocked",
) -> None:
    values = merge_proposal(item, proposal, mode)
    if item.locked and item.kind in {"series", "season", "collection"} and "order" not in (item.locked_fields or []):
        values = {
            "revision": item.revision + 1,
            "hierarchy_complete": proposal.hierarchy_complete or item.hierarchy_complete,
            "order_confirmed": proposal.order_confirmed or item.order_confirmed,
            "metadata_status": "ready",
        }
    if not values:
        return
    result = await session.execute(
        update(MediaItem)
        .where(MediaItem.id == item.id, MediaItem.generation == generation, MediaItem.revision == revision)
        .values(**values)
        .returning(MediaItem.id)
        .execution_options(synchronize_session=False)
    )
    if result.scalar_one_or_none() is None:
        raise MetadataConflict("Discarded metadata fetched before an administrator change")
    await session.refresh(item)


async def _save_children(
    session: AsyncSession,
    parent: MediaItem,
    proposal: MetadataProposal,
    series_id: int,
    mode: str = "unlocked",
    placeholders: list[MediaItem] | None = None,
    placements: dict[int, tuple[int, int]] | None = None,
) -> None:
    if "order" in (parent.locked_fields or []):
        return
    existing = list(await session.scalars(select(MediaItem).where(MediaItem.parent_id == parent.id)))
    for child in proposal.children:
        identifiers = child.fields.get("provider_ids", {})
        match = next(
            (
                item
                for item in existing
                if item.kind == child.kind
                and any(
                    identifier == (item.provider_ids or {}).get(provider)
                    for provider, identifier in identifiers.items()
                    if provider != "anidb"
                )
            ),
            None,
        )
        if match is None:
            number_field = "season_number" if child.kind == "season" else "episode_number"
            match = next(
                (
                    item
                    for item in existing
                    if item.kind == child.kind and getattr(item, number_field) == child.fields.get(number_field)
                ),
                None,
            )
            if match and any(
                provider in (match.provider_ids or {}) and match.provider_ids[provider] != identifier
                for provider, identifier in identifiers.items()
            ):
                raise IdentificationRequired("Episode numbering conflicts with existing identification")
        if child.kind == "episode" and placeholders and placements:
            match = await _adopt_absolute(session, match, parent, child, placeholders, placements)
        if match is None:
            match = MediaItem(
                kind=child.kind,
                parent_id=parent.id,
                series_id=series_id,
                metadata_library_id=parent.metadata_library_id,
                title="",
                metadata_locale=parent.metadata_locale,
            )
            session.add(match)
            await session.flush()
            existing.append(match)
        await _save_proposal(session, match, child, match.generation, match.revision, mode)
        await _save_artwork(session, match, child.prepared_artwork, mode)
        if child.children:
            await _save_children(session, match, child, series_id, mode, placeholders, placements)


async def _adopt_absolute(
    session: AsyncSession,
    target: MediaItem | None,
    parent: MediaItem,
    child: MetadataProposal,
    placeholders: list[MediaItem],
    placements: dict[int, tuple[int, int]],
) -> MediaItem | None:
    coordinate = (child.fields.get("season_number"), child.fields.get("episode_number"))
    candidates = [
        item
        for item in placeholders
        if placements.get((item.provider_data or {}).get("absolute_number", -1)) == coordinate
    ]
    if len(candidates) != 1:
        return target
    source = candidates[0]
    if source.locked or set(source.locked_fields or []) & {"order", "season_number", "episode_number"}:
        return target
    if target is not None and target.id != source.id:
        has_files = await session.scalar(
            select(MediaItemFile.item_id).where(MediaItemFile.item_id == target.id).limit(1)
        )
        has_state = await session.scalar(
            select(UserItemState.item_id).where(UserItemState.item_id == target.id).limit(1)
        )
        if target.locked or target.locked_fields or has_files or has_state:
            source.metadata_status = "needs_identification"
            return target
        await session.delete(target)
        await session.flush()
    source.parent_id = parent.id
    source.season_number, source.episode_number = coordinate
    placeholders.remove(source)
    return source


async def _save_artwork(
    session: AsyncSession, item: MediaItem, assets: dict[str, tuple[str, str, str]], mode: str
) -> None:
    for role, (location, digest, source) in assets.items():
        if item.locked or role in (item.locked_fields or []):
            continue
        art = await session.scalar(select(Artwork).where(Artwork.item_id == item.id, Artwork.role == role))
        if mode == "missing" and art is not None:
            continue
        if art is None:
            art = Artwork(item_id=item.id, role=role)
            session.add(art)
        art.path, art.sha256, art.source = location, digest, source
        art.language = None


async def _save_collection(
    session: AsyncSession, owner: MediaItem, proposal: MetadataProposal, mode: str, *, refresh_members: bool = False
) -> None:
    identifier = proposal.fields["provider_ids"]["tmdb"]
    existing = list(
        await session.scalars(
            select(MediaItem).where(
                MediaItem.metadata_library_id == owner.metadata_library_id, MediaItem.kind.in_(["collection", "movie"])
            )
        )
    )
    collection = next(
        (row for row in existing if row.kind == "collection" and (row.provider_ids or {}).get("tmdb") == identifier),
        None,
    )
    if collection is None:
        collection = MediaItem(
            kind="collection",
            metadata_library_id=owner.metadata_library_id,
            title="",
            metadata_locale=owner.metadata_locale,
        )
        session.add(collection)
        await session.flush()
    await _save_proposal(session, collection, proposal, collection.generation, collection.revision, mode)
    await _save_artwork(session, collection, proposal.prepared_artwork, mode)
    if "order" in (collection.locked_fields or []):
        return
    linked_ids = set(
        await session.scalars(
            select(MediaItemFile.item_id).where(MediaItemFile.item_id.in_([row.id for row in existing]))
        )
    )
    for child in proposal.children:
        movie_id = child.fields["provider_ids"]["tmdb"]
        matches = [row for row in existing if row.kind == "movie" and (row.provider_ids or {}).get("tmdb") == movie_id]
        # Keep the item whose job is being applied: deleting it would cascade to that job.
        movie = min(matches, key=lambda row: (row.id != owner.id, row.id not in linked_ids, row.id), default=None)
        if movie is not None:
            for duplicate in matches:
                if duplicate.id != movie.id and duplicate.collection_id in (None, collection.id):
                    await _merge_collection_movie(session, movie, duplicate, owner.id)
        if movie is None:
            movie = MediaItem(
                kind="movie",
                metadata_library_id=owner.metadata_library_id,
                title="",
                metadata_locale=owner.metadata_locale,
            )
            session.add(movie)
            await session.flush()
            existing.append(movie)
        if "order" not in (movie.locked_fields or []) or any(row.collection_id == collection.id for row in matches):
            movie.collection_id = collection.id
        member_mode = mode if refresh_members else "missing"
        await _save_proposal(session, movie, child, movie.generation, movie.revision, member_mode)
        await _save_artwork(session, movie, child.prepared_artwork, member_mode)


async def _merge_collection_movie(session: AsyncSession, movie: MediaItem, duplicate: MediaItem, owner_id: int) -> None:
    """Consolidate two entries with the same provider identity into one movie."""
    for entry in sorted((movie, duplicate), key=lambda row: row.id):
        claimed = await session.scalar(
            update(MediaItem)
            .where(MediaItem.id == entry.id, MediaItem.revision == entry.revision)
            .values(revision=MediaItem.revision + 1, generation=MediaItem.generation + int(entry.id != owner_id))
            .returning(MediaItem.id)
        )
        if claimed is None:
            raise MetadataConflict("Movie identity changed during collection reconciliation")

    ids = (movie.id, duplicate.id)
    locks = set(movie.locked_fields)
    other_locks = set(duplicate.locked_fields)
    other_fields = EDITABLE_FIELDS if duplicate.locked and not movie.locked else EDITABLE_FIELDS & other_locks
    provenance = dict(movie.provenance)
    for field in other_fields - locks:
        if movie.locked:
            continue
        setattr(movie, field, getattr(duplicate, field))
        if field in duplicate.provenance:
            provenance[field] = duplicate.provenance[field]
    movie.provenance = provenance
    movie.locked_fields = sorted(locks | other_locks)
    movie.locked = movie.locked or duplicate.locked
    movie.content_hash = content_hash({field: getattr(movie, field) for field in EDITABLE_FIELDS})
    available = [stamp for stamp in (movie.first_available_at, duplicate.first_available_at) if stamp is not None]
    movie.first_available_at = min(available, default=None)
    movie.collection_id = movie.collection_id or duplicate.collection_id

    links = list(await session.scalars(select(MediaItemFile).where(MediaItemFile.item_id.in_(ids))))
    own_files = {link.media_file_id for link in links if link.item_id == movie.id}
    for link in links:
        if link.item_id == duplicate.id and link.media_file_id not in own_files:
            link.item_id = movie.id

    artwork = list(await session.scalars(select(Artwork).where(Artwork.item_id.in_(ids))))
    own_artwork = {art.role: art for art in artwork if art.item_id == movie.id}
    for art in artwork:
        if art.item_id != duplicate.id:
            continue
        current = own_artwork.get(art.role)
        if current is None:
            art.item_id = movie.id
        elif art.role not in locks and (art.role in other_locks or art.source == "manual"):
            current.path, current.sha256, current.language, current.source = (
                art.path,
                art.sha256,
                art.language,
                art.source,
            )

    await _merge_movie_watch_state(session, movie.id, duplicate.id)
    await session.execute(
        update(PlaybackSession)
        .where(PlaybackSession.item_id == duplicate.id)
        .values(item_id=movie.id, file_state_revision=None)
    )
    await session.flush()
    await session.delete(duplicate)
    await session.flush()


async def _merge_movie_watch_state(session: AsyncSession, movie_id: int, duplicate_id: int) -> None:
    ids = (movie_id, duplicate_id)
    states = list(await session.scalars(select(UserItemState).where(UserItemState.item_id.in_(ids)).with_for_update()))
    own_states = {state.user_id: state for state in states if state.item_id == movie_id}
    for state in states:
        if state.item_id != duplicate_id:
            continue
        current = own_states.get(state.user_id)
        if current is None:
            state.item_id = movie_id
            state.state_revision += 1
        else:
            if (state.last_activity_at or state.watched_at or datetime.min) > (
                current.last_activity_at or current.watched_at or datetime.min
            ):
                current.watched, current.watched_at = state.watched, state.watched_at
                current.last_activity_at = state.last_activity_at
            current.state_revision = max(current.state_revision, state.state_revision) + 1
