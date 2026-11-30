"""Bulk watch actions apply only to currently eligible catalogue entries."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Library, MediaFile, MediaItem, MediaItemFile, UserItemState
from app.services.continuation import next_up_choices


@pytest.fixture
async def upcoming_catalogue(db_session, tmp_path, monkeypatch, container_kind):
    now = datetime.now(UTC).replace(tzinfo=None)
    monkeypatch.setattr("app.services.viewing.utcnow", lambda: now)
    library = Library(name="Catalogue", path=str(tmp_path), enabled=True)
    db_session.add(library)
    await db_session.flush()
    is_collection = container_kind == "collection"
    root = MediaItem(
        kind="collection" if is_collection else "series",
        title="Catalogue",
        metadata_library_id=library.id,
        hierarchy_complete=True,
        order_confirmed=True,
    )
    db_session.add(root)
    await db_session.flush()
    season = None
    if not is_collection:
        season = MediaItem(
            kind="season",
            title="Season 1",
            metadata_library_id=library.id,
            parent_id=root.id,
            series_id=root.id,
            season_number=1,
            hierarchy_complete=True,
            order_confirmed=True,
        )
        db_session.add(season)
        await db_session.flush()
    releases = [now.date() - timedelta(days=1), now.date(), None, now.date() + timedelta(days=1)]
    children = []
    for number, released in enumerate(releases, 1):
        item = MediaItem(
            kind="movie" if is_collection else "episode",
            title=f"Part {number}",
            metadata_library_id=library.id,
            parent_id=season.id if season else None,
            series_id=None if is_collection else root.id,
            collection_id=root.id if is_collection else None,
            season_number=1 if season else None,
            episode_number=number if season else None,
            release_date=released,
        )
        db_session.add(item)
        await db_session.flush()
        children.append(item)
    await db_session.commit()
    target = season if container_kind == "season" else root
    return now, root, target, children


async def bulk(client, headers, item_id, watched, token=None):
    payload = {"watched": watched}
    if token is not None:
        payload.update(preview=False, revision_token=token)
    return await client.post(f"/api/v1/items/{item_id}/watch-state/bulk", headers=headers, json=payload)


@pytest.mark.parametrize("container_kind", ["series", "season", "collection"])
@pytest.mark.parametrize("watched", [True, False])
async def test_bulk_excludes_future_releases_in_preview_and_application(
    client, db_session, auth_headers, test_user, upcoming_catalogue, watched
):
    _now, _root, container, children = upcoming_catalogue
    future_id = children[-1].id
    future_revision = None
    if not watched:
        # Individual actions may still mark a future entry watched (e.g. a preview screening).
        for child in children:
            response = await client.put(
                f"/api/v1/items/{child.id}/watch-state", headers=auth_headers, json={"watched": True}
            )
            assert response.status_code == 200
        future_revision = (await client.get(f"/api/v1/items/{future_id}", headers=auth_headers)).json()[
            "state_revision"
        ]

    preview = await bulk(client, auth_headers, container.id, watched)
    assert preview.status_code == 200
    assert preview.json()["count"] == 3  # Yesterday, today, and unknown date; never tomorrow.
    applied = await bulk(client, auth_headers, container.id, watched, preview.json()["revision_token"])
    assert applied.status_code == 200
    assert applied.json()["count"] == 3
    states = {
        row.item_id: row
        for row in await db_session.scalars(select(UserItemState).where(UserItemState.user_id == test_user.id))
    }
    assert all(states[child.id].watched is watched for child in children[:-1])
    if watched:
        assert future_id not in states
    else:
        assert states[future_id].watched is True
        assert states[future_id].state_revision == future_revision


@pytest.mark.parametrize("container_kind", ["series", "season", "collection"])
async def test_bulk_confirmation_is_invalidated_when_release_eligibility_changes(
    client, db_session, auth_headers, test_user, upcoming_catalogue, monkeypatch
):
    now, _root, container, _children = upcoming_catalogue
    container_id = container.id
    user_id = test_user.id
    preview = await bulk(client, auth_headers, container_id, True)
    assert preview.json()["count"] == 3
    # Crossing midnight makes the announced episode eligible without any metadata edit.
    monkeypatch.setattr("app.services.viewing.utcnow", lambda: now + timedelta(days=1))
    applied = await bulk(client, auth_headers, container_id, True, preview.json()["revision_token"])
    assert applied.status_code == 409
    assert list(await db_session.scalars(select(UserItemState).where(UserItemState.user_id == user_id))) == []
    fresh = await bulk(client, auth_headers, container_id, True)
    assert fresh.json()["count"] == 4


@pytest.mark.parametrize("container_kind", ["series"])
async def test_bulk_seen_preserves_announced_episode_for_next_up_when_it_becomes_available(
    client, db_session, auth_headers, test_user, upcoming_catalogue, tmp_path
):
    now, _root, container, children = upcoming_catalogue
    preview = await bulk(client, auth_headers, container.id, True)
    applied = await bulk(client, auth_headers, container.id, True, preview.json()["revision_token"])
    assert applied.status_code == 200
    assert await next_up_choices(db_session, test_user.id, now=now) == []

    # Much later, the required next episode arrives; a historical bulk action must not have seen it.
    arrived = now + timedelta(days=366)
    future = children[-1]
    source = tmp_path / "new-episode.mkv"
    source.touch()
    file = MediaFile(file_path=str(source), file_name=source.name, file_extension=".mkv", file_size=0, duration=100)
    db_session.add(file)
    await db_session.flush()
    db_session.add(MediaItemFile(item_id=future.id, media_file_id=file.id))
    future.first_available_at = arrived
    await db_session.commit()

    choices = await next_up_choices(db_session, test_user.id, now=arrived)
    assert [(choice.item_id, choice.media_file_id) for choice in choices] == [(future.id, file.id)]
    assert await db_session.get(UserItemState, (test_user.id, future.id)) is None
