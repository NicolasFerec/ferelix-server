"""Logical ordering precedes availability, and polling does not extend next-up activity."""

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest
from sqlalchemy import event, select

from app.models import Artwork, Library, MediaFile, MediaView, Settings
from app.models.metadata import MediaItem, MediaItemFile, UserItemState
from app.services.continuation import next_up_choices, resolve_continuation, resume_choices
from app.services.item_catalogue import item_cards


@pytest.fixture
async def series(db_session, tmp_path):
    library = Library(name="Series", path=str(tmp_path), enabled=True)
    db_session.add(library)
    await db_session.flush()
    root = MediaItem(
        kind="series", title="Series", metadata_library_id=library.id, hierarchy_complete=True, order_confirmed=True
    )
    db_session.add(root)
    await db_session.flush()
    season = MediaItem(
        kind="season",
        title="S1",
        metadata_library_id=library.id,
        parent_id=root.id,
        series_id=root.id,
        season_number=1,
        hierarchy_complete=True,
        order_confirmed=True,
    )
    db_session.add(season)
    await db_session.flush()
    episodes = [
        MediaItem(
            kind="episode",
            title=f"E{number}",
            metadata_library_id=library.id,
            parent_id=season.id,
            series_id=root.id,
            season_number=1,
            episode_number=number,
            release_date=date(2000, 1, 1),
        )
        for number in range(1, 4)
    ]
    db_session.add_all(episodes)
    await db_session.flush()
    files = []
    for episode in episodes:
        path = tmp_path / f"{episode.title}.mkv"
        path.touch()
        file = MediaFile(file_path=str(path), file_name=path.name, file_extension=".mkv", file_size=0, duration=100)
        db_session.add(file)
        await db_session.flush()
        db_session.add(MediaItemFile(item_id=episode.id, media_file_id=file.id))
        files.append(file)
    await db_session.commit()
    return root, season, episodes, files


async def test_first_unseen_and_immediate_successor_are_distinct(db_session, test_user, series):
    root, _season, episodes, files = series
    db_session.add_all([
        UserItemState(user_id=test_user.id, item_id=episode.id, watched=True) for episode in episodes[:2]
    ])
    await db_session.commit()
    homepage = await resolve_continuation(db_session, test_user.id, root.id)
    autoplay = await resolve_continuation(db_session, test_user.id, episodes[0].id, "next")
    assert (homepage.status, homepage.item_id, homepage.media_file_id) == ("ready", episodes[2].id, files[2].id)
    assert (autoplay.status, autoplay.item_id, autoplay.position_seconds) == ("ready", episodes[1].id, 0)


@pytest.mark.parametrize("unavailable,expected", [("missing", "missing"), ("upcoming", "upcoming")])
async def test_unavailable_successor_never_skips_to_later_file(db_session, test_user, series, unavailable, expected):
    root, _season, episodes, files = series
    db_session.add(
        UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=datetime.now())
    )
    if unavailable == "missing":
        files[1].deleted_at = datetime.now()
    else:
        episodes[1].release_date = date.today() + timedelta(days=30)
    await db_session.commit()
    requests: list[tuple[int, Literal["next", "continue"]]] = [(root.id, "continue"), (episodes[0].id, "next")]
    for item_id, mode in requests:
        choice = await resolve_continuation(db_session, test_user.id, item_id, mode)
        assert (choice.status, choice.item_id, choice.media_file_id) == (expected, episodes[1].id, None)
    assert await next_up_choices(db_session, test_user.id) == []


@pytest.mark.parametrize(
    "damage", ["series_incomplete", "season_incomplete", "unknown_order", "duplicate", "missing_number", "wrong_parent"]
)
async def test_unsafe_hierarchy_has_no_inferred_order(db_session, test_user, series, damage):
    root, season, episodes, _files = series
    if damage == "series_incomplete":
        root.hierarchy_complete = False
    elif damage == "season_incomplete":
        season.hierarchy_complete = False
    elif damage == "unknown_order":
        root.order_confirmed = False
    elif damage == "duplicate":
        episodes[1].episode_number = 1
    elif damage == "missing_number":
        episodes[1].episode_number = None
    else:
        episodes[1].parent_id = root.id
    await db_session.commit()
    choice = await resolve_continuation(db_session, test_user.id, episodes[0].id, "next")
    assert choice.status == "unknown_order"
    assert choice.media_file_id is None


async def test_next_up_expiry_uses_selected_candidate_not_later_newly_available_item(db_session, test_user, series):
    _root, _season, episodes, _files = series
    now = datetime(2026, 11, 7, 12)
    activity = now - timedelta(days=100)
    db_session.add(UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=activity))
    episodes[2].first_available_at = now - timedelta(days=1)
    await db_session.commit()
    assert await next_up_choices(db_session, test_user.id, now=now) == []
    episodes[1].first_available_at = now - timedelta(days=1)
    await db_session.commit()
    assert [choice.item_id for choice in await next_up_choices(db_session, test_user.id, now=now)] == [episodes[1].id]
    assert [choice.item_id for choice in await next_up_choices(db_session, test_user.id, now=now)] == [episodes[1].id]
    state = await db_session.get(UserItemState, (test_user.id, episodes[0].id), populate_existing=True)
    assert state.last_activity_at == activity
    db_session.add(Settings(id=1, next_up_retention_days=0))
    episodes[1].first_available_at = None
    await db_session.commit()
    assert [choice.item_id for choice in await next_up_choices(db_session, test_user.id, now=now)] == [episodes[1].id]


async def test_autoplay_start_rechecks_source_availability_at_the_last_moment(client, db_session, auth_headers, series):
    _root, _season, episodes, files = series
    payload = {"item_id": episodes[1].id, "media_file_id": files[1].id, "continuation_from_item_id": episodes[0].id}
    await asyncio.to_thread(Path(files[1].file_path).unlink)
    response = await client.post("/api/v1/playback-sessions", headers=auth_headers, json=payload)
    assert response.status_code == 409
    payload.update(item_id=episodes[2].id, media_file_id=files[2].id)
    response = await client.post("/api/v1/playback-sessions", headers=auth_headers, json=payload)
    assert response.status_code == 409


async def test_collection_uses_release_date_and_refuses_ambiguous_dates(db_session, test_user, series):
    root, _season, episodes, _files = series
    collection = MediaItem(
        kind="collection",
        title="Collection",
        metadata_library_id=root.metadata_library_id,
        hierarchy_complete=True,
        order_confirmed=True,
    )
    db_session.add(collection)
    await db_session.flush()
    for index, episode in enumerate(episodes):
        episode.kind = "movie"
        episode.collection_id = collection.id
        episode.release_date = date(2000 + (2 - index), 1, 1)
    await db_session.commit()
    choice = await resolve_continuation(db_session, test_user.id, collection.id)
    assert choice.item_id == episodes[2].id
    episodes[1].release_date = episodes[2].release_date
    await db_session.commit()
    assert (await resolve_continuation(db_session, test_user.id, collection.id)).status == "unknown_order"


async def test_bulk_preview_guards_descendants_and_states_then_applies_atomically(
    client, db_session, auth_headers, test_user, series
):
    root, season, episodes, _files = series
    user_id, library_id, root_id, season_id = test_user.id, root.metadata_library_id, root.id, season.id
    episode_ids = [episode.id for episode in episodes]
    endpoint = f"/api/v1/items/{root.id}/watch-state/bulk"
    preview = await client.post(endpoint, headers=auth_headers, json={"watched": True})
    assert preview.status_code == 200
    assert preview.json()["count"] == 3
    assert list(await db_session.scalars(select(UserItemState))) == []
    await client.put(f"/api/v1/items/{episodes[0].id}/watch-state", headers=auth_headers, json={"watched": True})
    stale = await client.post(
        endpoint,
        headers=auth_headers,
        json={"watched": True, "preview": False, "revision_token": preview.json()["revision_token"]},
    )
    assert stale.status_code == 409
    assert await db_session.get(UserItemState, (user_id, episode_ids[1])) is None
    preview = (await client.post(endpoint, headers=auth_headers, json={"watched": True})).json()
    applied = await client.post(
        endpoint,
        headers=auth_headers,
        json={"watched": True, "preview": False, "revision_token": preview["revision_token"]},
    )
    assert applied.status_code == 200
    states = list(await db_session.scalars(select(UserItemState).where(UserItemState.user_id == user_id)))
    assert len(states) == 3 and all(state.watched for state in states)
    before = {state.item_id: state.state_revision for state in states}
    preview = (await client.post(endpoint, headers=auth_headers, json={"watched": True})).json()
    await client.post(
        endpoint,
        headers=auth_headers,
        json={"watched": True, "preview": False, "revision_token": preview["revision_token"]},
    )
    assert {state.item_id: state.state_revision for state in await db_session.scalars(select(UserItemState))} == before
    new = MediaItem(
        kind="episode",
        title="E4",
        metadata_library_id=library_id,
        parent_id=season_id,
        series_id=root_id,
        season_number=1,
        episode_number=4,
    )
    db_session.add(new)
    await db_session.commit()
    stale = await client.post(
        endpoint,
        headers=auth_headers,
        json={"watched": True, "preview": False, "revision_token": preview["revision_token"]},
    )
    assert stale.status_code == 409


async def test_bulk_query_count_does_not_grow_per_episode(client, db_session, auth_headers, series):
    root, season, _episodes, _files = series
    db_session.add_all([
        MediaItem(
            kind="episode",
            title=f"E{number}",
            metadata_library_id=root.metadata_library_id,
            parent_id=season.id,
            series_id=root.id,
            season_number=1,
            episode_number=number,
        )
        for number in range(4, 104)
    ])
    await db_session.commit()
    endpoint = f"/api/v1/items/{root.id}/watch-state/bulk"
    preview = (await client.post(endpoint, headers=auth_headers, json={"watched": True})).json()
    statements = []
    engine = db_session.bind.sync_engine

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = await client.post(
            endpoint,
            headers=auth_headers,
            json={"watched": True, "preview": False, "revision_token": preview["revision_token"]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 103
    assert len(statements) <= 12, statements


async def test_seen_rewatch_resume_suppresses_the_whole_series_from_next_up(db_session, test_user, series):
    _root, _season, episodes, files = series
    db_session.add(
        UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=datetime.now())
    )
    view = MediaView(
        user_id=test_user.id,
        media_file_id=files[0].id,
        watched=True,
        resume_active=True,
        position_seconds=20,
        duration_seconds=100,
    )
    db_session.add(view)
    await db_session.commit()
    assert [choice.item_id for choice in await resume_choices(db_session, test_user.id)] == [episodes[0].id]
    assert await next_up_choices(db_session, test_user.id) == []


async def test_threshold_setting_does_not_rewrite_persisted_resume_during_a_read(db_session, test_user, series):
    _root, _season, episodes, files = series
    db_session.add_all([
        Settings(id=1, watched_threshold_percent=50),
        MediaView(
            user_id=test_user.id,
            media_file_id=files[0].id,
            resume_active=True,
            position_seconds=80,
            duration_seconds=100,
        ),
    ])
    await db_session.commit()
    assert [choice.item_id for choice in await resume_choices(db_session, test_user.id)] == [episodes[0].id]


async def test_physical_end_of_shared_episode_file_cannot_replay_its_second_episode(
    client, db_session, auth_headers, test_user, series
):
    _root, _season, episodes, files = series
    second_link = await db_session.get(MediaItemFile, (episodes[1].id, files[1].id))
    await db_session.delete(second_link)
    first_link = await db_session.get(MediaItemFile, (episodes[0].id, files[0].id))
    first_link.start_seconds, first_link.end_seconds = 0, 50
    db_session.add(MediaItemFile(item_id=episodes[1].id, media_file_id=files[0].id, start_seconds=50, end_seconds=100))
    await db_session.commit()
    assert (await resolve_continuation(db_session, test_user.id, episodes[0].id, "next")).status == "unknown_order"
    response = await client.post(
        "/api/v1/playback-sessions",
        headers=auth_headers,
        json={"item_id": episodes[1].id, "media_file_id": files[0].id, "continuation_from_item_id": episodes[0].id},
    )
    assert response.status_code == 409


async def test_bulk_preview_cannot_be_reused_by_another_user(
    client, db_session, auth_headers, admin_auth_headers, admin_user, series
):
    root, _season, episodes, _files = series
    root_id, second_id, admin_id = root.id, episodes[1].id, admin_user.id
    endpoint = f"/api/v1/items/{root_id}/watch-state/bulk"
    preview = (await client.post(endpoint, headers=auth_headers, json={"watched": True})).json()
    response = await client.post(
        endpoint,
        headers=admin_auth_headers,
        json={"watched": True, "preview": False, "revision_token": preview["revision_token"]},
    )
    assert response.status_code == 409
    assert await db_session.get(UserItemState, (admin_id, second_id)) is None


@pytest.mark.parametrize("missing", ["episode", "season"])
async def test_complete_flag_cannot_hide_a_numeric_gap(db_session, test_user, series, missing):
    root, _season, episodes, _files = series
    if missing == "episode":
        # The metadata catalogue itself contains E1,E3: even the provider's
        # complete flag cannot authorize skipping the unrepresented E2.
        await db_session.delete(episodes[1])
    else:
        season_three = MediaItem(
            kind="season",
            title="S3",
            metadata_library_id=root.metadata_library_id,
            parent_id=root.id,
            series_id=root.id,
            season_number=3,
            hierarchy_complete=True,
            order_confirmed=True,
        )
        db_session.add(season_three)
        await db_session.flush()
        db_session.add(
            MediaItem(
                kind="episode",
                title="S3E1",
                metadata_library_id=root.metadata_library_id,
                parent_id=season_three.id,
                series_id=root.id,
                season_number=3,
                episode_number=1,
            )
        )
    await db_session.commit()
    choice = await resolve_continuation(db_session, test_user.id, episodes[0].id, "next")
    assert choice.status == "unknown_order"
    assert choice.item_id is None


async def test_series_and_season_count_only_watched_episodes(db_session, test_user, series):
    root, season, episodes, _files = series
    ids = [root.id, season.id]
    assert [card.watched_episode_count for card in await item_cards(db_session, test_user.id, ids)] == [0, 0]
    state = UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True)
    db_session.add(state)
    await db_session.flush()
    cards = await item_cards(db_session, test_user.id, ids)
    assert [(card.watched_episode_count, card.watched) for card in cards] == [(1, False), (1, False)]
    state.watched = False
    await db_session.flush()
    assert [card.watched_episode_count for card in await item_cards(db_session, test_user.id, ids)] == [0, 0]


async def test_next_up_does_not_bind_one_parameter_per_episode(db_session, test_user, series):
    root, season, episodes, _files = series
    now = datetime(2026, 12, 17)
    db_session.add(UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=now))
    db_session.add_all(
        MediaItem(
            kind="episode",
            title=f"E{number}",
            metadata_library_id=root.metadata_library_id,
            parent_id=season.id,
            series_id=root.id,
            season_number=1,
            episode_number=number,
        )
        for number in range(4, 1101)
    )
    await db_session.commit()
    engine = db_session.bind.sync_engine
    sizes = []

    def capture(_conn, _cursor, _statement, params, _context, _many):
        sizes.append(len(params))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = await next_up_choices(db_session, test_user.id, now=now)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert [choice.item_id for choice in result] == [episodes[1].id]
    assert max(sizes) < 999


async def test_next_up_fills_missing_prefix_and_respects_new_releases(db_session, test_user, series):
    root, _, _, files = series
    now = datetime(2026, 12, 17)
    collections = [
        MediaItem(
            kind="collection",
            title=str(i),
            metadata_library_id=root.metadata_library_id,
            hierarchy_complete=True,
            order_confirmed=True,
        )
        for i in range(98)
    ]
    db_session.add_all(collections)
    await db_session.flush()
    movies = [
        MediaItem(
            kind="movie",
            title=str(i),
            metadata_library_id=root.metadata_library_id,
            collection_id=collection.id,
            release_date=date(2020, 1, 1),
        )
        for i, collection in enumerate(collections)
    ]
    predecessors = [
        MediaItem(
            kind="movie",
            title=f"First {i}",
            metadata_library_id=root.metadata_library_id,
            collection_id=collection.id,
            release_date=date(2019, 1, 1),
        )
        for i, collection in enumerate(collections)
    ]
    db_session.add_all(movies + predecessors)
    await db_session.flush()
    db_session.add_all(
        UserItemState(
            user_id=test_user.id, item_id=movie.id, watched=True, last_activity_at=now - timedelta(hours=i + 1)
        )
        for i, movie in enumerate(predecessors)
    )
    for i, existing in zip((0, 96, 97), files, strict=True):
        file = MediaFile(
            file_path=existing.file_path + ".mp4", file_name="movie.mp4", file_extension=".mp4", file_size=1
        )
        db_session.add(file)
        await db_session.flush()
        db_session.add(MediaItemFile(item_id=movies[i].id, media_file_id=file.id))
    await db_session.commit()
    assert [c.item_id for c in await next_up_choices(db_session, test_user.id, 2, now)] == [movies[0].id, movies[96].id]
    movies[97].first_available_at = now
    await db_session.commit()
    assert [c.item_id for c in await next_up_choices(db_session, test_user.id, 2, now)] == [movies[97].id, movies[0].id]


async def test_virtual_gap_blocks_autoplay_and_preserves_resume(client, db_session, auth_headers, test_user, series):
    from app.services.metadata.merge import _save_children
    from app.services.metadata.types import MetadataProposal

    root, season, episodes, files = series
    episodes[2].episode_number = 4
    await db_session.flush()
    children = [
        MetadataProposal(
            "episode",
            {
                "episode_number": n,
                "season_number": 1,
                "title": f"Part {n}",
                "provider_ids": {"tmdb": str(n)},
            },
        )
        for n in range(1, 5)
    ]
    await _save_children(
        db_session,
        season,
        MetadataProposal("season", children=children),
        root.id,
    )
    db_session.add(
        UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=datetime.now())
    )
    view = MediaView(
        user_id=test_user.id, media_file_id=files[1].id, resume_active=True, position_seconds=30, duration_seconds=100
    )
    db_session.add(view)
    await db_session.commit()
    assert episodes[2].episode_number == 4
    resume = await resolve_continuation(db_session, test_user.id, root.id)
    assert (resume.media_file_id, resume.position_seconds) == (files[1].id, 30)
    view.resume_active = False
    db_session.add(
        UserItemState(user_id=test_user.id, item_id=episodes[1].id, watched=True, last_activity_at=datetime.now())
    )
    await db_session.commit()
    requests: list[tuple[int, Literal["continue", "next"]]] = [(root.id, "continue"), (episodes[1].id, "next")]
    for source, mode in requests:
        choice = await resolve_continuation(db_session, test_user.id, source, mode)
        assert choice.status == "missing" and choice.media_file_id is None
    assert await next_up_choices(db_session, test_user.id) == []
    response = await client.post(
        "/api/v1/playback-sessions",
        headers=auth_headers,
        json={"item_id": episodes[2].id, "media_file_id": files[2].id, "continuation_from_item_id": episodes[1].id},
    )
    assert response.status_code == 409
    response = await client.get(
        f"/api/v1/items?parent_id={season.id}&kind=episode&skip=2&limit=2", headers=auth_headers
    )
    assert [(card["episode_number"], card["remote"]) for card in response.json()] == [(3, True), (4, False)]
    detail = await client.get(f"/api/v1/items/{season.id}/episodes/3", headers=auth_headers)
    assert detail.json()["title"] == "Part 3"
    assert detail.json()["series_preview"]["title"] == root.title
    from app.services.item_discovery import attach_file

    library = await db_session.get(Library, root.metadata_library_id)
    library.library_type = "tv_show"
    filename = "Series S01E03.mkv"
    arrival = MediaFile(
        file_path=f"{library.path}/Series/{filename}", file_name=filename, file_size=1, file_extension=".mkv"
    )
    db_session.add(arrival)
    await db_session.flush()
    (local,) = await attach_file(db_session, arrival, [library])
    await db_session.commit()
    assert local.parent_id == season.id and root.metadata_status == "pending"
    assert (await resolve_continuation(db_session, test_user.id, episodes[1].id, "next")).media_file_id == arrival.id
    detail = await client.get(f"/api/v1/items/{season.id}/episodes/3", headers=auth_headers)
    assert detail.json()["id"] == local.id
    response = await client.get(f"/api/v1/items?parent_id={season.id}&kind=episode", headers=auth_headers)
    assert [card["episode_number"] for card in response.json()] == [1, 2, 3, 4]


async def test_missing_last_episode_prevents_jumping_to_next_season(db_session, series, test_user):
    from app.services.metadata.types import MetadataProposal
    from app.services.remote_members import reference

    root, season, episodes, _files = series
    second = MediaItem(
        kind="season",
        season_number=2,
        parent_id=root.id,
        series_id=root.id,
        metadata_library_id=root.metadata_library_id,
        hierarchy_complete=True,
        order_confirmed=True,
    )
    db_session.add(second)
    await db_session.flush()
    episodes[2].parent_id = second.id
    episodes[2].season_number = 2
    episodes[2].episode_number = 1
    season.provider_data = {
        "remote_members": [reference(MetadataProposal("episode", {"episode_number": 3, "title": "Finale"}))]
    }
    await db_session.commit()
    next_choice = await resolve_continuation(db_session, test_user.id, episodes[1].id, "next")
    assert next_choice.status == "missing" and next_choice.remote and next_choice.remote.title == "Finale"


async def test_virtual_collection_member_is_replaced_on_match(
    client, db_session, series, test_user, auth_headers, tmp_path
):
    from app.services.metadata.merge import _save_collection
    from app.services.metadata.types import MetadataProposal

    root, _, _, _ = series
    movie = MediaItem(
        kind="movie", title="First", provider_ids={"tmdb": "1"}, metadata_library_id=root.metadata_library_id
    )
    db_session.add(movie)
    await db_session.flush()
    proposal = MetadataProposal(
        "collection",
        {"title": "Saga", "provider_ids": {"tmdb": "60"}},
        children=[
            MetadataProposal(
                "movie", {"title": f"Movie {n}", "release_date": date(2000 + n, 1, 1), "provider_ids": {"tmdb": str(n)}}
            )
            for n in (1, 2)
        ],
        hierarchy_complete=True,
        order_confirmed=True,
    )
    await _save_collection(db_session, movie, proposal, "unlocked")
    await db_session.commit()
    url = f"/api/v1/items?collection_id={movie.collection_id}&skip=1&limit=1"
    result = await client.get(url, headers=auth_headers)
    assert result.json()[0]["remote_movie_id"] == 2 and result.json()[0]["remote"]
    choice = await resolve_continuation(db_session, test_user.id, movie.id, "next")
    assert choice.status == "missing" and choice.remote and choice.remote.title == "Movie 2"
    sequel = MediaItem(
        kind="movie", title="Second", provider_ids={"tmdb": "2"}, metadata_library_id=root.metadata_library_id
    )
    db_session.add(sequel)
    await db_session.flush()
    file = MediaFile(
        file_path=str(tmp_path / "sequel.mkv"), file_name="sequel.mkv", file_size=100, file_extension=".mkv"
    )
    db_session.add(file)
    await db_session.flush()
    db_session.add(MediaItemFile(item_id=sequel.id, media_file_id=file.id))
    await _save_collection(db_session, sequel, proposal, "unlocked")
    await db_session.commit()
    result = await client.get(url, headers=auth_headers)
    assert result.json()[0]["id"] == sequel.id and not result.json()[0]["remote"]
    assert (await resolve_continuation(db_session, test_user.id, movie.id, "next")).media_file_id == file.id


async def test_mixed_collection_resumes_inside_series_then_stops_on_gap(
    db_session, series, test_user, client, auth_headers
):
    from app.models.metadata import CollectionMember

    root, _, episodes, files = series
    collection = MediaItem(kind="collection", title="Mixed", hierarchy_complete=True)
    movie = MediaItem(
        kind="movie", title="First", release_date=date(2000, 1, 1), metadata_library_id=root.metadata_library_id
    )
    db_session.add_all([collection, movie])
    await db_session.flush()
    db_session.add_all([CollectionMember(collection_id=collection.id, item_id=member.id) for member in [root, movie]])
    db_session.add_all([
        UserItemState(user_id=test_user.id, item_id=movie.id, watched=True),
        MediaView(
            user_id=test_user.id,
            media_file_id=files[0].id,
            resume_active=True,
            position_seconds=45,
            duration_seconds=100,
        ),
    ])
    await db_session.commit()
    url = f"/api/v1/items/{collection.id}"
    assert (await client.get(url, headers=auth_headers)).json()["watched_member_count"] == 1
    result = (await client.get(url + "/continuation", headers=auth_headers)).json()
    assert result["item"]["id"] == episodes[0].id
    assert (result["media_file_id"], result["position_seconds"]) == (files[0].id, 45)
    files[0].deleted_at = datetime.now()
    await db_session.commit()
    assert (await resolve_continuation(db_session, test_user.id, collection.id)).status == "missing"


async def test_collection_continue_does_not_skip_missing_second_movie(db_session, test_user, series):
    root, _, episodes, files = series
    collection = MediaItem(
        kind="collection", metadata_library_id=root.metadata_library_id, hierarchy_complete=True, order_confirmed=True
    )
    db_session.add(collection)
    await db_session.flush()
    for n, item in enumerate(episodes):
        item.kind = "movie"
        item.parent_id = item.series_id = None
        item.collection_id = collection.id
        item.release_date = date(2000 + n, 1, 1)
    files[1].deleted_at = datetime.now()
    await db_session.commit()
    assert (await resolve_continuation(db_session, test_user.id, collection.id)).media_file_id == files[0].id
    db_session.add(UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True))
    await db_session.commit()
    result = await resolve_continuation(db_session, test_user.id, collection.id)
    assert (result.status, result.item_id, result.media_file_id) == ("missing", episodes[1].id, None)


@pytest.mark.parametrize("release", ["aired", "future", "undated", "replaced"])
async def test_remote_episode_watched_state_and_filters(db_session, series, test_user, release):
    from app.models.metadata import CollectionMember
    from app.services.catalogue_filters import watched_filter
    from app.services.item_catalogue import collection_metric
    from app.services.metadata.types import MetadataProposal
    from app.services.remote_members import reference, save_references

    root, season, episodes, _files = series
    for episode in episodes:
        db_session.add(UserItemState(user_id=test_user.id, item_id=episode.id, watched=True))
    slot = reference(
        MetadataProposal(
            "episode",
            {
                "title": "Gap",
                "episode_number": 3 if release == "replaced" else 4,
                "release_date": None if release == "undated" else date.max if release == "future" else date.min,
            },
        )
    )
    save_references(season, [slot])
    collection = MediaItem(kind="collection", title="Mixed")
    db_session.add(collection)
    await db_session.flush()
    db_session.add_all([CollectionMember(collection_id=collection.id, item_id=member.id) for member in [root, season]])
    await db_session.flush()
    watched = release in ("future", "replaced")
    cards = await item_cards(db_session, test_user.id, [root.id, season.id])
    assert [(card.watched_episode_count, card.watched) for card in cards] == [(3, watched)] * 2
    for expected in [True, False]:
        found = await db_session.scalar(
            select(MediaItem.id).where(MediaItem.id == root.id, watched_filter(test_user.id) == expected)
        )
        assert (found is not None) == (expected == watched)

    assert (await item_cards(db_session, test_user.id, [collection.id]))[0].watched == watched
    metric = collection_metric("progress", test_user.id)
    ratio = await db_session.scalar(select(metric.c.metric).where(metric.c.collection_id == collection.id))
    assert ratio == pytest.approx(1 if watched else 0.75)


async def test_home_next_up_starts_after_latest_watched_season_and_keeps_episode_identity(
    client, db_session, auth_headers, test_user, series
):
    root, season, episodes, files = series
    root.title = "Outlander"
    season.season_number = 8
    for episode in episodes:
        episode.season_number = 8
    for number in range(1, 8):
        earlier = MediaItem(
            kind="season",
            season_number=number,
            parent_id=root.id,
            series_id=root.id,
            metadata_library_id=root.metadata_library_id,
            hierarchy_complete=True,
            order_confirmed=True,
        )
        db_session.add(earlier)
        await db_session.flush()
        db_session.add(
            MediaItem(
                kind="episode",
                season_number=number,
                episode_number=1,
                parent_id=earlier.id,
                series_id=root.id,
                metadata_library_id=root.metadata_library_id,
            )
        )
    db_session.add(Artwork(item_id=root.id, role="poster", path="poster.jpg", sha256="abc", source="local"))
    db_session.add(
        UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=datetime.now())
    )
    await db_session.commit()
    [card] = (await client.get("/api/v1/items/next-up", headers=auth_headers)).json()
    assert (card["id"], card["playable_file_id"]) == (episodes[1].id, files[1].id)
    assert (card["season_number"], card["episode_number"]) == (8, 2)
    assert card["series_preview"] == {
        "title": "Outlander",
        "poster_url": f"/api/v1/items/{root.id}/images/poster?v=abc",
    }
    assert (await client.put(f"/api/v1/users/me/watchlist/{files[1].id}", headers=auth_headers)).status_code == 200
    [saved] = (await client.get("/api/v1/users/me/watchlist", headers=auth_headers)).json()
    assert (saved["id"], saved["series_preview"], saved["season_number"], saved["episode_number"]) == (
        files[1].id,
        card["series_preview"],
        8,
        2,
    )


async def test_next_up_uses_activity_then_episode_order_and_never_wraps(db_session, test_user, series):
    _, _, episodes, _ = series
    now = datetime.now()
    first = UserItemState(user_id=test_user.id, item_id=episodes[0].id, watched=True, last_activity_at=now)
    last = UserItemState(
        user_id=test_user.id, item_id=episodes[2].id, watched=True, last_activity_at=now - timedelta(days=1)
    )
    db_session.add_all([first, last])
    await db_session.commit()
    assert [c.item_id for c in await next_up_choices(db_session, test_user.id)] == [episodes[1].id]
    last.last_activity_at = now
    await db_session.commit()
    assert not await next_up_choices(db_session, test_user.id)
    first.watched = last.watched = False
    await db_session.commit()
    assert not await next_up_choices(db_session, test_user.id)
