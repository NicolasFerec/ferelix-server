import asyncio
import random
import shutil
import struct
import subprocess
from collections import deque
from time import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image, ImageDraw

from app.models import MediaFile, MediaItem, MediaItemFile
from app.models.segments import Analysis, AnalysisConfig, DetectionSettings
from app.services import activity, jobs
from app.services.segments import engine, queue
from app.services.segments.skipper14 import engine as legacy_engine
from scripts.v9 import audio, detector, video


def test_offsets_consensus_and_silence():
    rng = random.Random(138)
    signature = rng.randbytes(320 * 4)
    refs = [rng.randbytes(4 * n) + signature + rng.randbytes(400) for n in (33, 55)]
    raw = rng.randbytes(400) + signature
    hit = audio.match(raw, refs)
    assert hit and abs(hit.start_ms - 12381) < 2
    assert audio.match(raw, refs[:1]) is None
    assert audio.match(struct.pack("<I", 1) * 300, refs) is None
    assert audio.match(signature[:120], refs) is None


def test_sparse_and_night():
    assert video.windows([(6, False)], 0, 10) == [(0, 10)]
    cfg = AnalysisConfig(start=22, end=6)
    assert queue.at_night(cfg, 23) and queue.at_night(cfg, 0)
    assert not queue.at_night(cfg, 6)


def test_roll():
    canvas = Image.new("L", (320, 600))
    draw = ImageDraw.Draw(canvas)
    for y in range(0, 580, 19):
        draw.text((90, y), f"Credit {y} Team {y * y}", fill=245)
    frames = b"".join(canvas.crop((0, y, 320, y + 180)).tobytes() for y in range(0, 300, 10))
    assert video.blocks(video.pages(frames, 0, 2)) == [(0, 15)]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
async def test_real_credits_preserve_story(tmp_path, monkeypatch):
    file = tmp_path / "test.mkv"
    frames = []
    for second in range(160):
        page = Image.new("L", video.SIZE)
        if 114 <= second < 130 or 138 <= second < 154:
            draw = ImageDraw.Draw(page)
            for y in range(30, 150, 22):
                draw.text((60 + second // 4 % 3 * 20, y), f"Team {second // 4} Production {y}", fill=250)
        else:
            page = Image.linear_gradient("L").resize(video.SIZE)
        frames.append(page.tobytes() * 8)
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-s",
            "320x180",
            "-r",
            "8",
            "-i",
            "-",
            "-c:v",
            "ffv1",
            "-g",
            "8",
            str(file),
        ],
        input=b"".join(frames),
        check=True,
    )

    def forbidden(*args):
        pytest.fail("No audio on the credits path")

    monkeypatch.setattr(audio, "fingerprint", forbidden)
    # A probe ending before EOF must keep timestamps and images in sync.
    keys = await video.keyframes(str(file), 110, 15.5)
    assert keys and all(110 <= k.time < 125.5 for k in keys) and any(k.candidate for k in keys)
    native = await legacy_engine.analyze([MediaFile(id=1, file_path=str(file), duration=160)], "credits", "", None)
    assert native[1].error is None
    # A short scene between confirmed rolls must stay playable.
    assert [(s.start_ms, s.end_ms) for s in native[1].segments] == [(114000, 129875), (138000, 153875)]
    assert not any(s.automatic for s in native[1].segments)
    # The fast worker must also preserve the scene on a silent, densely keyed stream.
    fast = await engine.analyze([MediaFile(id=1, file_path=str(file), duration=160)], "credits", "", None)
    assert fast[1].error is None
    first, second = fast[1].segments
    assert first.automatic and second.automatic
    assert 114000 <= first.start_ms < first.end_ms <= 130000
    assert 138000 <= second.start_ms < second.end_ms <= 154000
    segments = await video.credits(str(file), 160, True)
    assert [(s.start_ms, s.end_ms) for s in segments] == [(114000, 130000), (138000, 154000)]
    other = tmp_path / "music.mkv"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(file),
            "-f",
            "lavfi",
            "-i",
            "sine=duration=163",
            "-c:v",
            "copy",
            "-c:a",
            "flac",
            str(other),
        ],
        check=True,
    )
    assert await video.video_end(str(other), 163) == pytest.approx(160, abs=0.01)
    assert await video.credits(str(other), 163, False) == segments
    # The catalogue may report the end of a much longer non-video track.
    assert await video.video_end(str(other), 340) == pytest.approx(160, abs=0.01)
    assert await video.credits(str(other), 340, False) == segments
    recovered = await legacy_engine.analyze([MediaFile(id=1, file_path=str(other), duration=340)], "credits", "s", None)
    assert recovered[1].error is None
    assert recovered == native


async def test_queue_cache(db_session, test_library):
    db = db_session
    cfg = AnalysisConfig(enabled=True, start=0, end=0)
    settings = DetectionSettings(id=1, activated=time() + 100, config=cfg.model_dump())
    movie = MediaItem(kind="movie", metadata_library_id=test_library.id)
    file = MediaFile(
        file_name="film", file_path=test_library.path + "/film.mkv", file_size=10, file_extension="mkv", duration=180.0
    )
    db.add_all([settings, movie, file])
    await db.flush()
    db.add(MediaItemFile(item_id=movie.id, media_file_id=file.id))
    await db.commit()
    await queue.discover(db, settings, cfg)
    [(job, _)] = await queue.next_jobs(db, cfg)
    assert job.kind == "credits" and job.priority == 0
    job.state = "done"
    job.segments = [{"kind": "credits", "start_ms": 158000, "end_ms": 175000, "automatic": True}]
    await db.commit()
    await queue.discover(db, settings, cfg)
    assert await queue.next_jobs(db, cfg) == []
    [segment] = await queue.read_segments(db, file)
    assert segment.automatic
    file.file_size += 1
    await db.commit()
    assert await queue.read_segments(db, file) == []
    await queue.discover(db, settings, cfg)
    assert (await db.get(Analysis, (file.id, "credits"))).state == "pending"


async def test_segment_routes(client, auth_headers, admin_auth_headers):
    url = "/api/v1/dashboard/segments"
    assert (await client.get(url, headers=auth_headers)).status_code == 403
    defaults = (await client.get(url, headers=admin_auth_headers)).json()["config"]
    assert defaults["enabled"] and defaults["intros"] and defaults["credits"]
    assert defaults["start"] == 1 and defaults["end"] == 7 and defaults["libraries"] == []
    assert (await client.put(url, headers=admin_auth_headers, json={"workers": 0})).status_code == 422
    url = "/api/v1/profile/skipping"
    body = {"intro": "off", "credits": "auto"}
    assert (await client.put(url, headers=auth_headers, json=body)).json() == body
    assert (await client.get(url, headers=auth_headers)).json() == body
    assert (await client.get(url, headers=admin_auth_headers)).json() == {"intro": "ask", "credits": "ask"}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
async def test_real_chromaprint_with_offsets(tmp_path):
    if not await audio.available():
        pytest.skip("FFmpeg lacks the Chromaprint muxer")
    raw = []
    for seconds in (1, 5, 8):
        path = tmp_path / f"{seconds}.wav"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                r"aevalsrc=sin(2*PI*(200+mod(floor(t*5)*357\,1500))*t)+sin(2*PI*(400+mod(floor(t*4)*517\,1800))*t):d=42",
                "-af",
                f"adelay={seconds * 1000}:all=1",
                str(path),
            ],
            check=True,
        )
        raw.append(await audio.fingerprint(str(path), 60))
    files = [MediaFile(id=i, file_path=str(tmp_path / f"{i}.wav"), duration=120) for i in (1, 5, 8)]
    native = await engine.analyze(files, "intro", "season", None)
    assert all(p.automatic for result in native.values() for p in result.segments)
    assert [[(p.start_ms, p.end_ms) for p in r.segments] for r in native.values()] == [
        [(0, 40248)],
        [(0, 44211)],
        [(0, 47183)],
    ]
    result = audio.match(raw[0], raw[1:])
    assert result and result.start_ms < 4000 and 37000 < result.end_ms < 43500


def test_brief_scene_between_cards():
    frames = [video.Page(i / 8, i != 119, False, i % 32 == 0, stable=i % 32 != 0) for i in range(240)]
    assert video.blocks(frames, 8) == [(0, 14.875), (15, 30)]
    frames[119].blank = True
    assert video.blocks(frames, 8) == [(0, 30)]


def test_sparse_cards_and_moving_lights():
    cards = []
    lights = []
    for i in range(120):
        img = Image.new("L", video.SIZE)
        ImageDraw.Draw(img).text((70 + 30 * (i // 32), 86), "PRODUCTION TEAM", fill=255)
        cards.append(img.tobytes())
        img = Image.new("L", video.SIZE)
        draw = ImageDraw.Draw(img)
        for x, y in [(10, 100), (45, 108), (80, 119)]:
            draw.ellipse((x + i, y, x + i + 8, y + 7), fill=240)
        lights.append(img.tobytes())
    assert video.blocks(video.pages(b"".join(cards), 0, 8), 8) == [(0, 15)]
    assert not video.blocks(video.pages(b"".join(lights), 0, 8), 8)


async def test_chapter_without_chromaprint(monkeypatch):
    intro = {"tags": {"title": " INTRO "}, "start_time": "20.25", "end_time": "38.125"}
    chapters = [intro]

    async def probe(*args):
        await asyncio.sleep(0)
        return {"chapters": chapters}

    monkeypatch.setattr(audio, "probe", probe)
    monkeypatch.setattr(detector, "audio_unavailable", True)
    row = Analysis(segments=[])
    await detector.intro(row, MediaFile(file_path="a", duration=1800), [], {})
    assert row.segments == [{"kind": "intro", "start_ms": 20250, "end_ms": 38125, "automatic": False}]
    assert not await audio.chapter("a", 30)
    chapters.append(intro)
    assert not await audio.chapter("a", 900)
    for name in ("Chapter 01", "Previously", "Intro scene", "Credits"):
        chapters[:] = [intro | {"tags": {"title": name}}]
        assert not await audio.chapter("a", 900)


async def test_late_intro_extends_cached_references_only_with_consensus_possible(monkeypatch):
    calls = []
    shared = random.Random(222).randbytes(1800)

    async def fingerprint(path, length):
        await asyncio.sleep(0)
        calls.append(length)
        prefix = random.Random(path).randbytes(4 * round(audio.initial_window(1800) / audio.STEP) - 4)
        return (
            prefix
            if length <= audio.initial_window(1800)
            else prefix + random.Random(path + "late").randbytes(8000) + shared
        )

    async def no_chapter(*args):
        await asyncio.sleep(0)

    async def still(*args):
        await asyncio.sleep(0)
        return bytes(video.PIXELS * 24)

    monkeypatch.setattr(video, "sample", still)
    monkeypatch.setattr(audio, "fingerprint", fingerprint)
    monkeypatch.setattr(audio, "chapter", no_chapter)
    sources = {i: MediaFile(file_path=str(i), duration=1800) for i in range(3)}
    refs = []
    for i, file in sources.items():
        row = Analysis(file_id=i, episode=i + 2, segments=[])
        await detector.intro(row, file, refs, sources)
        refs.append(row)
    assert calls == [252, 252, 252, 900, 900, 900]
    assert all(r.segments and r.segments[0]["end_ms"] > 500000 for r in refs)


@pytest.mark.parametrize("with_chapter", [False, True])
async def test_worker_updates_earlier_episodes_and_ignores_stale_work(
    db_session, test_library, monkeypatch, with_chapter, tmp_path
):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    monkeypatch.setattr(queue, "async_session_maker", async_sessionmaker(db_session.bind, expire_on_commit=False))
    db = db_session
    test_library.path = str(tmp_path)
    test_library.library_type = "tv_show"
    cfg = AnalysisConfig(enabled=True, credits=False, start=0, end=0)
    settings = DetectionSettings(id=1, activated=0, config=cfg.model_dump())
    series = MediaItem(kind="series", metadata_library_id=test_library.id)
    db.add_all([series, settings])
    await db.flush()
    files = []
    for n in range(1, 5):
        item = MediaItem(
            kind="episode", metadata_library_id=test_library.id, series_id=series.id, season_number=1, episode_number=n
        )
        path = tmp_path / f"{n}.mkv"
        path.touch()
        file = MediaFile(
            file_name=str(n),
            file_path=str(path),
            file_size=10,
            file_extension="mkv",
            duration=1800.0,
        )
        files.append(file)
        db.add_all([item, file])
        await db.flush()
        db.add(MediaItemFile(item_id=item.id, media_file_id=file.id))
    await db.commit()
    await queue.discover(db, settings, cfg)
    calls = []

    async def analyze(batch, kind, season, device, episodes):
        await asyncio.sleep(0)
        calls.append([f.id for f in batch])
        return {
            f.id: engine.Result([queue.MediaSegment(kind="intro", start_ms=24000, end_ms=80000)])
            if with_chapter
            else engine.Result([])
            for f in batch
        }

    monkeypatch.setattr(engine, "analyze", analyze)
    cfg.acceleration = "cpu"
    async with queue.async_session_maker() as session:
        [(job, source)] = await queue.next_jobs(session, cfg)
    await queue.process(job, source, cfg, settings.generation - 1)
    assert not calls
    await queue.process(job, source, cfg, settings.generation)
    assert calls == [[f.id for f in files]]
    assert not await queue.next_jobs(db, cfg)
    for file in files:
        hits = await queue.read_segments(db, file)
        assert len(hits) == int(with_chapter)
        if hits:
            assert (hits[0].start_ms, hits[0].end_ms) == (24000, 80000)
            assert not hits[0].automatic
    assert not queue.active

    monkeypatch.setattr(engine, "analyze", AsyncMock(side_effect=RuntimeError("Decode failed")))
    await queue.enqueue_item(db, series, cfg)
    await db.commit()
    async with queue.async_session_maker() as session:
        [(job, source)] = await queue.next_jobs(session, cfg)
    assert await queue.process(job, source, cfg, settings.generation) == "Decode failed"
    for file in files:
        assert len(await queue.read_segments(db, file)) == int(with_chapter)
    cfg.credits = True
    await queue.discover(db, settings, cfg)
    [(ending, _)] = await queue.next_jobs(db, cfg)
    assert ending.kind == "credits"
    assert len(await queue.group(db, ending)) == 1


async def test_missing_and_retry_actions(client, admin_auth_headers, db_session, test_library):
    cfg = AnalysisConfig(enabled=True, libraries=[test_library.id], intros=False)
    endpoint = "/api/v1/dashboard/segments"
    file = MediaFile(
        file_name="film", file_path=test_library.path + "/film.mkv", file_size=10, file_extension="mkv", duration=180.0
    )
    item = MediaItem(kind="movie", metadata_library_id=test_library.id)
    db_session.add_all([file, item])
    await db_session.flush()
    db_session.add(MediaItemFile(media_file_id=file.id, item_id=item.id))
    await db_session.commit()

    async def apply(action):
        result = await client.put(
            endpoint, params={"action": action}, headers=admin_auth_headers, json=cfg.model_dump()
        )
        assert result.status_code == 200
        queue.wake.clear()

    await apply("missing")
    settings = await db_session.get(DetectionSettings, 1)
    await queue.discover(db_session, settings, cfg)
    assert not settings.expedite
    job = await db_session.get(Analysis, (file.id, "credits"))
    assert job.priority == 1
    job.state = "error"
    await db_session.commit()
    await apply("retry")
    await db_session.refresh(job)
    assert job.state == "pending"
    await apply("rescan")
    result = await client.get(endpoint, headers=admin_auth_headers)
    assert result.json()["pending"] == 0


def test_centered_film_cards_fade_but_never_bridge_story():
    frames = []
    for i in range(10):
        card = Image.new("L", video.SIZE)
        ImageDraw.Draw(card).text((116, 84), f"PRODUCTION TEAM {i}", fill=230)
        frames.extend([card.tobytes()] * 16)
        frames.extend([bytes(video.PIXELS)] * 16)
    pages = video.pages(b"".join(frames), 0, 8, movie=True)
    assert video.film_blocks(pages, 8) == [(0, 38)]
    assert not video.blocks(pages, 8)
    frames[156] = Image.linear_gradient("L").resize(video.SIZE).tobytes()
    pages = video.pages(b"".join(frames), 0, 8, movie=True)
    assert video.film_blocks(pages, 8) == [(0, 18), (20, 38)]


def test_sparse_keyframes_only_decode_uncertain_intervals():
    frames = [(float(t), t >= 150) for t in range(0, 180, 6)]
    assert video.windows(frames, 0, 180) == [(144, 180)]
    assert video.windows([(t, p) for t, p in frames if t not in (36, 42)], 0, 180) == [(30, 48), (144, 180)]
    assert video.windows([], 0, 180) == [(0, 180)]
    assert video.windows([(t, t == 30) for t in range(0, 181, 2)], 0, 180) == []
    assert video.windows([(t, False) for t in range(0, 160, 6)], 0, 180) == [(156, 180)]
    assert video.windows([(t, False) for t in range(0, 181, 6)], 0, 180) == []


async def test_calibrate_at_scan_rate_and_refresh_decision(monkeypatch):
    device = video.HardwareDevice("nvidia:0", "nvidia", "GPU")
    clock = [0.0]
    calls = []

    async def sample(path, start, length, fps, target):
        await asyncio.sleep(0)
        assert fps == video.SCAN_FPS and length >= 12
        calls.append(target)
        clock[0] += 1 if target else 3
        if target and clock[0] > 3600:
            raise TimeoutError
        return bytes(video.PIXELS * fps * length)

    monkeypatch.setattr(video, "sample", sample)
    monkeypatch.setattr(video, "calibration", {})
    monkeypatch.setattr(video, "monotonic", lambda: clock[0])
    assert await video.choose("a", 10, device, "hevc", 1080) is device
    assert await video.choose("b", 10, device, "hevc", 1080) is device
    assert calls == [device, None]
    assert await video.choose("c", 10, device, "hevc", 720) is device
    clock[0] += 3601
    assert await video.choose("d", 10, device, "hevc", 1080) is None
    assert calls == [device, None, device, None, device]


def test_keyframes_are_paired_before_reordering():
    dark = Image.new("L", video.SIZE)
    draw = ImageDraw.Draw(dark)
    for y in range(35, 150, 22):
        draw.text((96, y), "PRODUCTION TEAM", fill=255)
    raw = dark.tobytes() + bytes(video.PIXELS)
    log = (
        b"[Parsed_showinfo_3 @ 0x1] n: 0 pts: 9000 pts_time:9.0 fmt:gray\n"
        b"[Parsed_showinfo_3 @ 0x1] n: 1 pts: 2000 pts_time:2.0 fmt:gray\n"
    )
    assert video.previews(raw, log, 100) == [
        video.Preview(102, False, False, dark=True),
        video.Preview(109, True, True, title=True),
    ]
    assert video.previews(raw[:-1], log, 100) == []


def test_sparse_roll_requires_uninterrupted_lettering():
    keys = [video.Preview(t, True, True) for t in range(0, 61, 6)]
    assert video.uniform_run(keys) == (0, 60)
    assert video.uniform_run(keys[:5] + keys[6:]) is None
    keys[5] = video.Preview(30, True, False)
    assert video.uniform_run(keys) is None


async def test_packet_guard_rejects_discontinuities_and_unknown_cuts(monkeypatch):
    keys = [video.Preview(t, True, True) for t in range(0, 61, 6)]
    packets = [{"pts_time": i / 25 + 1, "flags": "K" if i % 150 == 0 else "_", "size": "50"} for i in range(1501)]

    async def probe(*args):
        await asyncio.sleep(0)
        return {"packets": packets, "format": {"start_time": "1"}}

    monkeypatch.setattr(video, "probe", probe)
    assert await video.continuous_packets("a", 0, 60, keys)
    packets[551]["size"] = "8000"
    assert not await video.continuous_packets("a", 0, 60, keys)
    packets[551]["flags"] = "K"
    assert not await video.continuous_packets("a", 0, 60, keys)
    del packets[550:570]
    assert not await video.continuous_packets("a", 0, 60, keys)


async def test_fast_roll_checks_both_edges_and_never_automates(monkeypatch):
    keys = [video.Preview(t, True, True) for t in range(6, 67, 6)]
    calls = []

    async def consistent(*args):
        await asyncio.sleep(0)
        return True

    async def scan(path, start, end, fps, device, movie=False):
        await asyncio.sleep(0)
        calls.append((start, end))
        return [
            video.Page(i / 8, 3 <= i / 8 < 69 and not (path == "scene" and i == 500), path != "static", False)
            for i in range(int(start * fps), int(end * fps))
        ]

    monkeypatch.setattr(video, "continuous_packets", consistent)
    monkeypatch.setattr(video, "scan", scan)
    [hit] = await video.credits("roll", 72, False, regions=[(0, 72, keys)])
    assert calls == [(0, 14), (58, 72)]
    assert (hit.start_ms, hit.end_ms, hit.automatic) == (3000, 69000, False)
    for path in ("scene", "static"):
        assert await video.rolling_edges(path, 0, 72, keys, None) is None
    calls.clear()
    await video.credits("roll", 72, True, regions=[(0, 72, keys)])
    assert calls == [(0, 72)]


async def test_episode_search_expands_only_when_needed(monkeypatch):
    calls = []

    async def end(path, duration):
        await asyncio.sleep(0)
        return duration

    async def preview(path, start, length):
        await asyncio.sleep(0)
        calls.append((start, length))
        return [
            video.Preview(t, path == "titles" and t >= 940, False) for t in range(int(start), int(start + length), 5)
        ]

    monkeypatch.setattr(video, "video_end", end)
    monkeypatch.setattr(video, "keyframes", preview)
    [(start, end_time, _)] = await video.plan("titles", 1000, False)
    assert (start, end_time) == (935, 1000)
    assert calls == [(880, 120)]
    calls.clear()
    assert await video.plan("story", 1000, False) == []
    assert calls == [(880, 120), (700, 180)]
    calls.clear()
    assert await video.plan("story", 4000, True) == []
    assert calls == [(3280, 720)]


async def test_episode_credits_start_before_initial_window(monkeypatch):
    async def end(path, duration):
        await asyncio.sleep(0)
        return duration

    async def preview(path, start, length):
        await asyncio.sleep(0)
        if path == "missing" and start < 880:
            return []
        return [video.Preview(t, t >= 820, t >= 820) for t in range(int(start), int(start + length), 5)]

    monkeypatch.setattr(video, "video_end", end)
    monkeypatch.setattr(video, "keyframes", preview)
    [(start, stop, keys)] = await video.plan("long", 1000, False)
    assert (start, stop) == (815, 1000)
    assert keys[0].time == 815
    assert await video.plan("missing", 1000, False) == [(760, 1000, [])]


def test_audio_budget_accounts_for_length():
    assert audio.initial_window(200) == 100
    assert audio.initial_window(1200) == 240
    assert audio.initial_window(2400) == 336
    assert audio.initial_window(6000) == 420


def test_dense_lettering_on_black_requires_multiple_strokes():
    lines = Image.new("L", video.SIZE)
    draw = ImageDraw.Draw(lines)
    for y in range(5, 176, 10):
        for x in range(36, 280, 6):
            draw.rectangle((x, y, x + 2, y + 3), fill=220)
    assert video.features(lines, None, 0).text
    bars = Image.new("L", video.SIZE)
    draw = ImageDraw.Draw(bars)
    for y in range(5, 176, 10):
        draw.rectangle((95, y, 225, y + 3), fill=220)
    assert not video.features(bars, None, 0).text


async def test_long_roll_never_masks_an_earlier_block(monkeypatch):
    keys = [video.Preview(t, True, True) for t in range(36, 97, 6)]

    async def consistent(*args):
        await asyncio.sleep(0)
        return True

    async def scan(path, start, end, fps, device, movie=False):
        await asyncio.sleep(0)
        return [
            video.Page(i / fps, i >= 32 * fps or (path == "two" and i < 16 * fps), True, False)
            for i in range(int(start * fps), int(end * fps))
        ]

    monkeypatch.setattr(video, "continuous_packets", consistent)
    monkeypatch.setattr(video, "scan", scan)
    for path, starts in [("one", [32000]), ("two", [0, 32000])]:
        hits = await video.credits(path, 100, False, regions=[(0, 100, keys)])
        assert [p.start_ms for p in hits] == starts


def test_short_audio_interruption_requires_same_alignment_and_consensus():
    rng = random.Random(545)
    opening = rng.randbytes(70 * 4)
    theme = rng.randbytes(400 * 4)
    gap = rng.randbytes(16 * 4)
    raw = opening + gap + theme + rng.randbytes(36 * 4)
    first = rng.randbytes(40) + opening + rng.randbytes(len(gap)) + theme + rng.randbytes(36 * 4)
    second = rng.randbytes(80) + raw
    match = audio.match(raw, [first, second])
    assert match and match.start_ms == 0 and 59000 < match.end_ms < 61000
    # Inserting footage changes the alignment of the main theme.
    shifted = opening + rng.randbytes(len(gap) + 60) + theme
    assert audio.match(raw, [shifted, second]) is None


async def test_generic_french_chapter_requires_intro_context(monkeypatch):
    chapters = [{"tags": {"title": "Générique"}, "start_time": "12", "end_time": "84"}]

    async def probe(*args):
        await asyncio.sleep(0)
        return {"chapters": chapters}

    monkeypatch.setattr(audio, "probe", probe)
    assert not await audio.chapter("x", 400)
    chapters.append({"tags": {"title": "Après le générique"}})
    hit = await audio.chapter("x", 400)
    assert hit and (hit.start_ms, hit.end_ms) == (12000, 84000)


async def test_backtracking_stops_after_the_current_roll(monkeypatch):
    calls = []

    async def end(path, duration):
        await asyncio.sleep(0)
        return duration

    async def preview(path, start, length):
        await asyncio.sleep(0)
        calls.append(start)
        return [video.Preview(t, t >= 820 or t < 790, t >= 820) for t in range(int(start), int(start + length), 5)]

    monkeypatch.setattr(video, "video_end", end)
    monkeypatch.setattr(video, "keyframes", preview)
    [(start, stop, _)] = await video.plan("titles", 1000, False)
    assert (start, stop) == (815, 1000)
    assert calls == [880, 760]


def test_fading_card_requires_pixel_alignment():
    card = Image.new("L", video.SIZE)
    ImageDraw.Draw(card).text((116, 84), "PRODUCTION TEAM", fill=230)
    dim = Image.new("L", video.SIZE)
    dot = (130, 89)
    card.putpixel(dot, 230)
    dim.putpixel(dot, 42)
    story = dim.copy()
    story.putpixel((24, 21), 40)
    frames = [card, dim, Image.new("L", video.SIZE), story, card]
    samples = video.pages(b"".join(frame.tobytes() for frame in frames), 0, 8, movie=True)
    assert samples[1].centered
    assert not samples[3].centered


def test_film_roll_emerges_from_black_without_bridging_an_unknown_frame():
    bottom = Image.new("L", video.SIZE)
    draw = ImageDraw.Draw(bottom)
    for x in range(110, 211, 5):
        draw.point((x, 179), fill=180)
    frames = bytes(video.PIXELS) + bottom.tobytes()
    blank, entry = video.pages(frames, 12, 8, movie=True)
    assert entry.entering
    head = [video.Page(i / 8, True, True, False) for i in range(96)]
    tail = [video.Page(i / 8, True, True, False) for i in range(98, 194)]
    assert video.film_blocks([*head, blank, entry, *tail], 8) == [(0, 24.25)]
    draw.point((60, 75), fill=75)
    _, scene = video.pages(bytes(video.PIXELS) + bottom.tobytes(), 12, 8, movie=True)
    assert not scene.entering
    assert video.film_blocks([*head, blank, scene, *tail], 8) == [(0, 12), (12.25, 24.25)]


@pytest.mark.parametrize("chapter_index", [0, 1, 2])
async def test_chaptered_episode_can_supply_missing_consensus(monkeypatch, chapter_index):
    signature = random.Random(222).randbytes(1800)
    calls = []

    async def probe(path, *args):
        await asyncio.sleep(0)
        if path == str(chapter_index):
            return {"chapters": [{"tags": {"title": "Intro"}, "start_time": 4, "end_time": 62}]}
        return {}

    async def fingerprint(path, length, *, start=0):
        await asyncio.sleep(0)
        calls.append(path)
        return random.Random(path).randbytes(4 * 40) + signature + random.Random(path).randbytes(120)

    async def still(*args):
        await asyncio.sleep(0)
        return bytes(video.PIXELS * 24)

    monkeypatch.setattr(audio, "probe", probe)
    monkeypatch.setattr(audio, "fingerprint", fingerprint)
    monkeypatch.setattr(video, "sample", still)
    sources = {i: MediaFile(file_path=str(i), duration=1800) for i in range(3)}
    refs = []
    for i, source in sources.items():
        row = Analysis(file_id=i, episode=i + 1, segments=[])
        await detector.intro(row, source, refs, sources)
        refs.append(row)
        if i < 2:
            assert all(not ref.segments for ref in refs if ref.file_id != chapter_index)
    assert sorted(calls) == ["0", "1", "2"]
    assert refs[chapter_index].segments == [{"kind": "intro", "start_ms": 4000, "end_ms": 62000, "automatic": False}]
    assert all(r.fingerprint and r.segments for r in refs)


def test_mixed_opening_requires_two_peers_distinctive_music_and_a_consistent_end():
    rng = random.Random(137)
    theme = [rng.getrandbits(32) for _ in range(760)]

    def mixed(shift, mask, cut):
        words = [rng.getrandbits(32) for _ in range(shift)]
        words.extend(x ^ mask for x in theme[:cut])
        words.extend(rng.getrandbits(32) for _ in range(220))
        return struct.pack(f"<{len(words)}I", *words)

    raw = mixed(10, 0, 760)
    refs = [mixed(3, 127, 760), mixed(5, 254, 760)]
    assert not audio.match(raw, refs)
    result = audio.match_intro(raw, refs)
    assert result and not result.automatic
    assert 85000 < result.end_ms < 96000
    assert not audio.match_intro(raw, refs[:1])
    assert not audio.match_intro(raw, [refs[0], mixed(1, 63, 580)])
    assert not audio.match_intro(raw, [refs[0], rng.randbytes(len(raw))])
    silence = bytes(4000)
    assert not audio.match_intro(silence, [silence, silence])


async def test_episode_black_keyframes_request_verification_only(monkeypatch):
    async def end(path, duration):
        await asyncio.sleep(0)
        return duration

    async def preview(path, start, length):
        await asyncio.sleep(0)
        return [video.Preview(t, False, False, dark=930 <= t <= 980) for t in range(int(start), int(start + length), 5)]

    monkeypatch.setattr(video, "video_end", end)
    monkeypatch.setattr(video, "keyframes", preview)
    [(start, stop, _)] = await video.plan("cards", 1000, False)
    assert (start, stop) == (925, 985)
    assert not await video.plan("cards", 1000, True)
    assert not video.blocks(video.pages(bytes(video.PIXELS * 120), 0, 8), 8)


def test_card_fades_must_match_nearby_lettering():
    blank = bytes(video.PIXELS)
    frames = []
    for i in range(12):
        card = Image.new("L", video.SIZE)
        draw = ImageDraw.Draw(card)
        for y in (70, 85, 100):
            draw.text((96, y), f"Production Team {i}", fill=230)
        fade = card.point(lambda v: v // 5)
        frames.extend(
            [blank, fade.tobytes(), card.point(lambda v: v * 0.6).tobytes()] + [card.tobytes()] * 12 + [fade.tobytes()]
        )
    [(start, stop)] = video.blocks(video.pages(b"".join(frames), 0, 8), 8)
    assert start < 1 and stop > 23
    scene = Image.new("L", video.SIZE)
    ImageDraw.Draw(scene).rectangle((20, 20, 50, 45), fill=45)
    frames[97] = scene.tobytes()
    assert not video.blocks(video.pages(b"".join(frames), 0, 8), 8)


def test_prefix_rejects_audio_continuing_through_search_limit():
    shared = random.Random(301).randbytes(4 * 1900)
    assert audio.opening(shared, [shared, shared]) is None


async def test_backtrack_across_black_keyframe_but_stop_at_scene(monkeypatch):
    async def end(path, duration):
        await asyncio.sleep(0)
        return duration

    async def preview(path, start, length):
        await asyncio.sleep(0)
        return [
            video.Preview(t, t >= 800 and t not in (820, 850), False, dark=t == 850)
            for t in range(int(start), int(start + length), 10)
        ]

    monkeypatch.setattr(video, "video_end", end)
    monkeypatch.setattr(video, "keyframes", preview)
    [(start, stop, keys)] = await video.plan("cards", 1000, False)
    assert (start, stop) == (820, 1000)
    assert any(k.time == 850 and not k.candidate for k in keys)


def test_isolated_producer_card_must_be_separated_by_black_only():
    samples = [video.Page(i / 8, False, False, False, blank=True) for i in range(48)]
    for p in samples[4:28]:
        p.text = p.centered = p.stable = True
        p.blank = False
    samples.extend(video.Page(i / 8, True, True, False) for i in range(48, 160))
    assert video.episode_blocks(samples, 8) == [(0.5, 20)]
    samples[32].blank = False
    assert video.episode_blocks(samples, 8) == [(6, 20)]


def test_mixed_theme_uses_partial_seeds_but_checks_full_words_and_timing():
    rng = random.Random(740)
    theme = [rng.getrandbits(32) for _ in range(260)]

    def track(offset, mask):
        words = [x ^ mask for x in theme]
        return rng.randbytes(offset * 4) + struct.pack("<260I", *words) + rng.randbytes(400)

    original = track(900, 0)
    peers = [track(100, 0x000F0000), track(300, 0x00F00000)]
    assert not audio.match(original, peers)
    hit = audio.match_intro(original, peers)
    assert hit and not hit.automatic
    assert 111000 < hit.start_ms < 114000 and 142000 < hit.end_ms < 145000
    assert not audio.match_intro(original, [peers[0], track(200, 0xFFFF0000)])
    assert not audio.match_intro(original, peers[:1])


def test_producer_card_may_have_verified_fades():
    samples = [video.Page(i / 8, False, False, False, blank=True) for i in range(48)]
    for p in samples[4:28]:
        p.text = p.centered = p.stable = True
        p.blank = False
    for p in (samples[3], samples[28]):
        p.blank = False
        p.fade = True
    samples.extend(video.Page(i / 8, True, True, False) for i in range(48, 160))
    assert video.episode_blocks(samples, 8) == [(0.5, 20)]
    samples[3].fade = False
    assert video.episode_blocks(samples, 8) == [(6, 20)]


def test_vertical_shift_matches_exact_integer_distance():
    rng = random.Random(926)
    for _ in range(25):
        a, b = rng.randbytes(180), rng.randbytes(180)
        distances = [sum(abs(a[i] - b[i + d]) for i in range(120)) for d in range(1, 60)]
        assert video.vertical_shift(a, b) == 1 + distances.index(min(distances))
    assert video.vertical_shift(bytes(180), bytes(180)) == 1


async def test_known_unsupported_gpu_does_not_probe(monkeypatch):
    device = video.HardwareDevice("nvidia:0", "nvidia", "GPU", decoders={"h264", "hevc"})

    async def fail(*args):
        await asyncio.sleep(0)
        pytest.fail("unnecessary probe")

    monkeypatch.setattr(video, "sample", fail)
    assert await video.choose("test", 0, device, "av1", 1080) is None


async def test_scan_overlaps_decode_and_analysis_in_order(monkeypatch):
    import threading

    decoding = threading.Event()
    started = threading.Event()

    async def sample(path, start, length, fps, device):
        if start:
            assert await asyncio.to_thread(started.wait, 2)
            decoding.set()
        return bytes(video.PIXELS * int(length * fps))

    def pages(raw, start, fps, movie):
        if not start:
            started.set()
            assert decoding.wait(2)
        return [video.Page(start, False, False, False)]

    monkeypatch.setattr(video, "sample", sample)
    monkeypatch.setattr(video, "pages", pages)
    assert [p.time for p in await video.scan("movie", 0, 95, 1, None)] == [0, 60]


def test_fade_plus_black_does_not_bridge_scene():
    samples = [video.Page(i / 8, True, False, stable=True, cut=i in (8, 24, 40)) for i in range(128)]
    samples[16] = video.Page(2, False, False, False, fade=True)
    for i in range(17, 23):
        samples[i] = video.Page(i / 8, False, False, False, blank=True)
    assert video.blocks(samples, 8) == [(0, 16)]
    samples[16].fade = False
    assert video.blocks(samples, 8) == [(23 / 8, 16)]


async def test_calibration_stops_the_slower_software_trial(monkeypatch):
    device = video.HardwareDevice("nvidia:0", "nvidia", "GPU")
    stopped = asyncio.Event()
    calls = []

    async def sample(path, start, length, fps, target):
        calls.append(target)
        if target:
            await asyncio.sleep(0.01)
            return bytes(video.PIXELS * fps * length)
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(video, "sample", sample)
    monkeypatch.setattr(video, "calibration", {})
    async with asyncio.timeout(2):
        assert await video.choose("a", 0, device, "hevc", 2160) is device
        assert stopped.is_set()
        assert await video.choose("b", 0, device, "hevc", 2160) is device
    assert calls == [device, None]


async def test_video_end_retries_past_long_audio_tail(monkeypatch):
    from app.services.segments import extract

    seeks = []

    async def probe(path, *args):
        await asyncio.sleep(0)
        seeks.append(args[1])
        return {
            "format": {"start_time": "2"},
            "packets": [] if len(seeks) == 1 else [{"pts_time": "803.96", "duration_time": "0.04"}],
        }

    monkeypatch.setattr(extract, "probe", probe)
    assert await extract.video_end("file", 1000) == pytest.approx(802)
    assert seeks == ["985%", "700%"]


async def test_incomplete_gpu_tail_retries_only_the_last_chunk(monkeypatch):
    device = video.HardwareDevice("nvidia:0", "nvidia", "GPU")
    calls = []

    async def sample(path, start, length, fps, decoder):
        await asyncio.sleep(0)
        calls.append((start, decoder))
        if start and (decoder or path == "broken"):
            return b""
        return bytes(video.PIXELS * int(length * fps))

    monkeypatch.setattr(video, "sample", sample)
    assert len(await video.scan("movie", 0, 70, 1, device)) == 70
    assert calls == [(0, device), (60, device), (60, None)]
    with pytest.raises(video.IncompleteSample, match=r"expected 10\.0 frames"):
        await video.scan("broken", 0, 70, 1, device)


def test_audio_pair_cache_does_not_cache_consensus():
    rng = random.Random(2222)
    raw = rng.randbytes(400 * 4)
    refs = [rng.randbytes(4 * i) + raw for i in (50, 80)]
    audio.strict_run.cache_clear()
    assert audio.match(raw, refs)
    assert not audio.match(raw, [refs[0], rng.randbytes(len(raw))])
    assert audio.strict_run.cache_info().hits == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
async def test_real_illustrated_credits_keep_post_credit_scene(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No audio on the credits path")

    monkeypatch.setattr(audio, "fingerprint", forbidden)
    sources = {}
    refs = []
    for i in range(3):
        path = tmp_path / f"{i}.mkv"
        frames = []
        for t in range(160):
            frame = Image.new("L", video.SIZE, 45 + 40 * i)
            if 113 + i <= t < 149 + i:
                rng = random.Random(t - i)
                draw = ImageDraw.Draw(frame)
                for x in range(0, 320, 40):
                    for y in range(0, 180, 30):
                        draw.rectangle((x, y, x + 39, y + 29), fill=rng.randrange(40, 150))
                for line in range(4):
                    draw.text((90, 54 + line * 16), "Film Team Names", fill=255)
            frames.append(frame.tobytes())
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-s",
                "320x180",
                "-r",
                "1",
                "-i",
                "-",
                "-c:v",
                "ffv1",
                "-g",
                "1",
                str(path),
            ],
            input=b"".join(frames),
            check=True,
        )
        sources[i] = MediaFile(file_path=str(path), duration=160)
        row = Analysis(file_id=i, kind="credits", episode=i + 1, season="s", segments=[])
        tail = []
        await video.plan(str(path), 160, False, tail)
        await detector.fallback(row, sources[i], refs, sources, None, tail)
        refs.append(row)
    for i, row in enumerate(refs):
        [part] = row.segments
        assert not part["automatic"]
        assert part["start_ms"] >= (113 + i) * 1000
        assert part["end_ms"] <= (149 + i) * 1000
        assert part["end_ms"] - part["start_ms"] >= 22000


def test_film_join_requires_every_frame_of_a_verified_card():
    head = [video.Page(i / 8, True, True, False) for i in range(104)]
    tail = [video.Page(i / 8, True, True, False) for i in range(144, 248)]
    # A short card separated by fades is not long enough to be a block.
    gap = [video.Page(i / 8, True, False, False, stable=True, centered=True) for i in range(104, 144)]
    for i in (*range(8), *range(32, 40)):
        gap[i] = video.Page((104 + i) / 8, False, False, False, blank=True)
    assert video.film_blocks(head + gap + tail, 8) == [(0, 31)]
    assert len(video.film_blocks(head + gap[:18] + gap[19:] + tail, 8)) == 2
    gap[0].blank = False
    assert len(video.film_blocks(head + gap + tail, 8)) == 2


def test_v7_invalidates_only_intro_cache():
    file = MediaFile(file_identity="sample", file_size=5000, file_modified_at=100, duration=3000)
    assert queue.stamp(file, "intro") == "23:sample:5000:100:3000.0"
    assert queue.stamp(file, "credits") == "22:sample:5000:100:3000.0"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg")
@pytest.mark.parametrize("season", ["", "series/1"])
async def test_fast_credits_worker_with_sound_and_silent_episode(tmp_path, season):
    path = tmp_path / "test.mkv"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=3",
            *([] if season else ["-f", "lavfi", "-i", "sine"]),
            "-t",
            "65",
            "-c:v",
            "ffv1",
            "-g",
            "6",
            str(path),
        ],
        check=True,
    )
    files = [MediaFile(id=1, file_path=str(path), duration=65), MediaFile(id=2, file_path=str(path), duration=0)]
    results = await engine.analyze(files, "credits", season, None)
    assert results[1] == engine.Result([])
    assert results[2].error


async def test_automatic_credits_leave_scene_intact(monkeypatch):
    from unittest.mock import AsyncMock

    worker = AsyncMock()
    worker.returncode = 0
    worker.communicate.side_effect = [(b"[[10, 42.375], [58, 91]]", None), (b"[[10, 120]]", None)]
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=worker))
    files = [MediaFile(id=i, file_path="test", duration=91) for i in [1, 2]]
    results = await engine.analyze(files, "credits", "", None)
    assert [(s.start_ms, s.end_ms, s.automatic) for s in results[1].segments] == [
        (10000, 42375, True),
        (58000, 91000, True),
    ]
    assert results[2].error and not results[2].segments


async def test_detection_controls_use_saved_settings(client, admin_auth_headers, auth_headers):
    url = "/api/v1/dashboard/segments"
    cfg = AnalysisConfig(enabled=True, workers=3, start=23, end=4).model_dump()
    await client.put(url, headers=admin_auth_headers, json=cfg)
    assert (await client.post(url + "/pause", headers=auth_headers)).status_code == 403
    paused = await client.post(url + "/pause", headers=admin_auth_headers)
    assert paused.json() == {**cfg, "paused": True}
    cfg["workers"] = 2
    saved = await client.put(url + "?action=settings", headers=admin_auth_headers, json=cfg)
    assert saved.json()["paused"]
    resumed = await client.post(url + "/resume", headers=admin_auth_headers)
    assert resumed.json() == cfg
    queue.wake.clear()


async def test_continuous_detection_records_one_run_per_kind(monkeypatch):
    cfg = AnalysisConfig(enabled=True)
    session = MagicMock()
    session.get = AsyncMock(return_value=DetectionSettings(config=cfg.model_dump(), generation=1))
    maker = MagicMock()
    maker.return_value.__aenter__.return_value = session
    monkeypatch.setattr(queue, "async_session_maker", maker)
    monkeypatch.setattr(queue, "wake", asyncio.Event())
    monkeypatch.setattr(queue, "audio_unavailable", False)
    monkeypatch.setattr(queue.engine, "chromaprint_available", AsyncMock(return_value=True))
    monkeypatch.setattr(queue, "discover", AsyncMock())
    batches = iter([["intro", "credits"], ["intro"], []])

    def choose(_db, _cfg, _first, ready):
        kinds = next(batches)
        ready.update(kinds)
        return [(Analysis(kind=k), None) for k in kinds]

    monkeypatch.setattr(queue, "next_jobs", AsyncMock(side_effect=choose))
    monkeypatch.setattr(jobs, "_JOB_EXECUTION_HISTORY", deque())
    monkeypatch.setattr(queue.video_budget, "playing", False)
    monkeypatch.setattr(queue.video_budget, "active", 0)
    transcoder = MagicMock()
    transcoder.scheduler.jobs = []
    monkeypatch.setattr(queue, "get_transcoder", lambda: transcoder)
    finished = asyncio.Event()

    def batch(rows, *_):
        assert {task.id for task in activity.snapshot(True).tasks} >= {f"segment_{row.kind}" for row, _ in rows}
        assert not activity.snapshot(False).tasks
        return {"intro": "Decode error"} if len(rows) == 2 else {}

    async def idle():
        finished.set()
        await asyncio.Future()

    monkeypatch.setattr(queue.wake, "wait", idle)
    monkeypatch.setattr(queue, "batch", AsyncMock(side_effect=batch))
    monitor = asyncio.create_task(queue.monitor_segments())
    try:
        await asyncio.wait_for(finished.wait(), 2)
        assert len(jobs.get_job_history()) == 2
        records = {record.job_id: record for record in jobs.get_job_history()}
        assert records["segment_credits"].status == "completed"
        record = records["segment_intro"]
        assert record.status == "failed"
        assert record.error == "Decode error" and record.duration_seconds is not None
        assert not any(task.id.startswith("segment_") for task in activity.snapshot(True).tasks)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)


async def test_detection_defaults_initialized_once(db_session):
    settings = await queue.ensure_settings(db_session)
    assert settings.config["enabled"]
    activation = settings.activated
    settings.config = {"enabled": False}
    await db_session.commit()
    again = await queue.ensure_settings(db_session)
    assert again.activated == activation and not again.config["enabled"]


async def test_library_overrides_pause_and_scoped_rescan(db_session, client, admin_auth_headers, test_library):
    db = db_session
    test_library.library_type = "tv_show"
    file = MediaFile(
        file_name="e", file_path=test_library.path + "/e.mkv", file_size=10, file_extension="mkv", duration=180.0
    )
    series = MediaItem(kind="series", metadata_library_id=test_library.id)
    db.add_all([series, file])
    await db.flush()
    episode = MediaItem(
        kind="episode", series_id=series.id, metadata_library_id=test_library.id, season_number=1, episode_number=1
    )
    db.add(episode)
    await db.flush()
    db.add(MediaItemFile(media_file_id=file.id, item_id=episode.id))
    await db.commit()
    url = "/api/v1/dashboard/segments"
    cfg = AnalysisConfig(start=0, end=0, workers=1, intros=False)
    await client.put(url, headers=admin_auth_headers, json=cfg.model_dump())
    settings = await db.get_one(DetectionSettings, 1)

    async def patch(**fields):
        response = await client.patch(
            f"/api/v1/dashboard/libraries/{test_library.id}", headers=admin_auth_headers, json=fields
        )
        assert response.status_code == 200 and all(response.json()[k] == v for k, v in fields.items())
        await db.refresh(settings)
        await queue.discover(db, settings, cfg)

    await patch(detect_intros=True, detect_credits=False)
    [(intro, _)] = await queue.next_jobs(db, cfg)
    assert intro.kind == "intro"
    await patch(detect_credits=None)
    [(credits, _)] = await queue.next_jobs(db, cfg, "credits")
    assert credits.kind == "credits"
    intro.state = credits.state = "error"
    await db.commit()
    assert (await client.post(url + "/retry?kind=credits", headers=admin_auth_headers)).status_code == 200
    await db.refresh(intro)
    await db.refresh(credits)
    assert (intro.state, credits.state) == ("error", "pending")
    assert (await client.post(url + "/missing?kind=intro", headers=admin_auth_headers)).status_code == 200
    await db.refresh(intro)
    await db.refresh(settings)
    assert intro.state == "pending" and settings.expedite_kind == "intro"
    paused = await client.post(url + "/pause?kind=intro", headers=admin_auth_headers)
    cfg = AnalysisConfig.model_validate(paused.json())
    assert cfg.paused_kinds == ["intro"]
    assert [row.kind for row, _ in await queue.next_jobs(db, cfg)] == ["credits"]
    intro.state = credits.state = "done"
    intro.segments = [{"kind": "intro", "start_ms": 0, "end_ms": 35000}]
    credits.segments = [{"kind": "credits", "start_ms": 140000, "end_ms": 175000}]
    await db.commit()
    assert len(await queue.read_segments(db, file)) == 2
    await patch(detect_intros=None)
    assert [hit.kind for hit in await queue.read_segments(db, file)] == ["credits"]
    await patch(detect_intros=True)
    assert len(await queue.read_segments(db, file)) == 2
    await client.post(url + "/rescan?kind=credits", headers=admin_auth_headers)
    status = (await client.get(url, headers=admin_auth_headers)).json()["tasks"]
    assert status["intro"]["paused"] and status["intro"]["found"] == 1
    assert not status["credits"]["paused"] and status["credits"]["done"] == 0
    assert [hit.kind for hit in await queue.read_segments(db, file)] == ["intro"]
    queue.wake.clear()
    queue.interrupt.clear()


async def test_pausing_intro_preserves_inflight_credits_and_releases_budget(monkeypatch):
    intro_stopped = asyncio.Event()
    started = asyncio.Event()
    transcoder = MagicMock()
    transcoder.scheduler.jobs = []
    monkeypatch.setattr(queue, "get_transcoder", lambda: transcoder)
    monkeypatch.setattr(queue, "interrupt", set())
    monkeypatch.setattr(queue, "wake", asyncio.Event())
    monkeypatch.setattr(queue.video_budget, "playing", False)
    monkeypatch.setattr(queue.video_budget, "active", 0)

    async def process(row, *_):
        if row.kind == "intro":
            try:
                await asyncio.Future()
            finally:
                intro_stopped.set()
        started.set()
        await intro_stopped.wait()
        return "credits result"

    monkeypatch.setattr(queue, "process", process)
    rows = [(Analysis(kind=kind), None) for kind in ("intro", "credits")]
    task = asyncio.create_task(queue.batch(rows, AnalysisConfig(workers=2), 1))
    await asyncio.wait_for(started.wait(), 2)
    assert queue.video_budget.active == 2
    queue.notify("intro")
    assert await asyncio.wait_for(task, 2) == {"credits": "credits result"}
    assert queue.video_budget.active == 0


async def test_manual_analysis_is_scoped_during_pause(
    client, db_session, test_library, admin_auth_headers, auth_headers
):
    db = db_session
    test_library.library_type = "tv_show"
    cfg = AnalysisConfig(paused=True)
    series = MediaItem(kind="series", metadata_library_id=test_library.id)
    movie = MediaItem(kind="movie", metadata_library_id=test_library.id)
    db.add_all([series, movie, DetectionSettings(id=1, activated=time(), config=cfg.model_dump())])
    await db.flush()
    seasons = []
    files = []
    for n in range(3):
        target = movie
        if n:
            season = MediaItem(
                kind="season",
                parent_id=series.id,
                series_id=series.id,
                season_number=n,
                metadata_library_id=test_library.id,
            )
            seasons.append(season)
            db.add(season)
            await db.flush()
            target = MediaItem(
                kind="episode",
                parent_id=season.id,
                series_id=series.id,
                season_number=n,
                episode_number=1,
                metadata_library_id=test_library.id,
            )
            db.add(target)
        file = MediaFile(
            file_name=str(n), file_path=f"{test_library.path}/{n}.mkv", file_size=10, file_extension="mkv", duration=180
        )
        files.append(file)
        db.add(file)
        await db.flush()
        db.add(MediaItemFile(item_id=target.id, media_file_id=file.id))
    await db.commit()
    url = "/api/v1/dashboard/segments"

    async def request(item):
        response = await client.post(f"{url}/items/{item.id}", headers=admin_auth_headers)
        assert response.status_code == 200, response.text
        return response.json()

    assert (await client.post(f"{url}/items/{series.id}", headers=auth_headers)).status_code == 403
    assert await request(seasons[0]) == {"intro": 1, "credits": 1}
    assert not await db.get(Analysis, (files[2].id, "intro"))
    [(job, _)] = await queue.next_jobs(db, cfg)
    assert job.file_id == files[1].id and job.kind == "intro"
    job.state = "done"
    job.segments = [{"kind": "intro", "start_ms": 0, "end_ms": 35000}]
    await db.commit()
    assert await request(series) == {"intro": 2, "credits": 2}
    await db.refresh(job)
    assert job.state == "pending" and len(await queue.read_segments(db, files[1])) == 1
    assert await request(movie) == {"credits": 1, "intro": 0}
    assert not await db.get(Analysis, (files[0].id, "intro"))
    status = (await client.get(url, headers=admin_auth_headers)).json()
    assert status["config"]["paused"]
    assert status["tasks"]["intro"]["manual_pending"] == 2
    assert status["tasks"]["credits"]["manual_pending"] == 3
    await client.post(url + "/pause", headers=admin_auth_headers)
    assert not await queue.next_jobs(db, cfg)
    [cached] = await queue.read_segments(db, files[1])
    assert (cached.start_ms, cached.end_ms) == (0, 35000)
    test_library.detect_intros = False
    await db.commit()
    assert await request(seasons[1]) == {"intro": 0, "credits": 1}
    test_library.detect_credits = False
    await db.commit()
    assert (await client.post(f"{url}/items/{seasons[1].id}", headers=admin_auth_headers)).status_code == 409
