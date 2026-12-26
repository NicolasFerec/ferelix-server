import json
from unittest.mock import Mock, patch

import numpy as np
import pytest

from app.models import MediaFile
from app.services.segments import engine
from app.services.segments.openings import recovery, season, visual
from app.services.segments.skipper14 import fingerprint as fp
from app.services.transcoding.hardware import HardwareDevice


def test_common_theme_requires_three_matching_pilots_despite_variable_cuts():
    rng = np.random.default_rng(42)
    tracks = [rng.normal(size=(200, 16, 16)).astype("f") for _ in range(4)]
    marks = [[12, 60], [20, 62], [37, 73], [15, 56]]
    for x, start in zip(tracks[:3], (15, 20, 32), strict=True):
        x[start * 2 : start * 2 + 80] = tracks[0][30:110]
    motif = recovery.common_theme(tracks, marks)
    assert motif is not None
    assert motif.offsets == pytest.approx((15, 20, 32), abs=0.5)
    assert len(motif.clips[0]) / 8 == pytest.approx(40, abs=0.5)
    assert recovery.common_theme(tracks[1:], marks[1:]) is None


def test_old_theme_recovers_only_missing_marker_from_buffer():
    bank = recovery.Recovery()
    bank.themes = [Mock(), Mock()]
    bank.themes[0].locate.return_value = [50, 80]
    bank.themes[1].locate.return_value = None
    bank.audio[1] = np.zeros(100 * 8000, dtype=np.int16)
    group = [{"episode": i, "duration": 300, "path": "clip"} for i in range(1, 5)]
    results = {1: (None, "unconfirmed", 100), **{i: ([5, 35], "pilot", 100) for i in range(2, 5)}}
    with (
        patch.object(recovery, "read", side_effect=AssertionError),
        patch.object(recovery, "signature", side_effect=AssertionError),
    ):
        bank.rescue(group, results)
    assert results[1][0] == [50, 80]
    assert all(results[i][0] == [5, 35] for i in range(2, 5))


def test_chromaprint_needs_independent_agreement_and_unique_position():
    rng = np.random.default_rng(123)

    def words(x):
        points = tuple(map(int, x))
        return fp.Print(points, {v: i for i, v in enumerate(points)})

    audio = rng.integers(0, 2**32, 1000, dtype=np.uint32)
    ref = words(audio[100:400])
    other = words(audio[101:401])
    assert recovery.fingerprint_vote(words(audio), [ref]) is None
    assert recovery.fingerprint_vote(words(audio), [ref, other]) == pytest.approx([100.5 * fp.STEP, 399.5 * fp.STEP])
    audio[600:901] = audio[100:401]
    assert recovery.fingerprint_vote(words(audio), [ref, other]) is None


def test_chromaprint_validates_exact_alignment_before_snapping_early_intro():
    rng = np.random.default_rng(42)
    audio = rng.integers(0, 2**32, 500, dtype=np.uint32)

    def words(x):
        points = tuple(map(int, x))
        return fp.Print(points, {v: i for i, v in enumerate(points)})

    target = words(audio)
    refs = [words(audio[16:316]), words(audio[17:317])]
    assert fp.compare(target, refs[0]) == pytest.approx((0, 315 * fp.STEP, 0, 299 * fp.STEP))
    assert recovery.fingerprint_vote(target, refs) == pytest.approx([0, 315.5 * fp.STEP])


def test_buffered_recovery_only_reads_missing_suffix_for_late_theme():
    bank = recovery.Recovery()
    theme = Mock()
    theme.locate.side_effect = lambda seq, **kwargs: [620, 680] if len(seq) >= 680 * 8 else None
    bank.themes = [theme]
    bank.audio[1] = np.zeros(600 * 8000, dtype=np.int16)
    group = [{"episode": i, "duration": 3000, "path": str(i)} for i in range(1, 5)]
    results = {1: (None, "unconfirmed", 600), **{i: ([5, 65], "pilot", 100) for i in range(2, 5)}}
    with patch.object(recovery, "read", return_value=np.zeros(140 * 8000, dtype=np.int16)) as decode:
        bank.rescue(group, results)
    decode.assert_called_once_with(("1", 600, 740))
    assert results[1][0] == [620, 680]


def test_video_verification_skips_unsupported_decoder_in_mixed_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("FERELIX_INTRO_CUDA", "1")
    files = [MediaFile(file_path=str(tmp_path / codec), duration=1000, codec=codec) for codec in ("av1", "hevc")]
    device = HardwareDevice("nvidia:0", "nvidia", "GPU", decoders={"hevc"})
    items = json.loads(engine._manifest(files, "show/1", [1, 2], device))
    requests = [(str(i), item["path"], (1, 30), item["cuda_decode"]) for i, item in enumerate(items)]
    frames = np.zeros((2, visual.FRAMES, visual.PIXELS), dtype=np.uint8)
    with patch.object(visual, "extract", return_value=frames) as decode:
        assert [mode for _, mode in visual.combined(tmp_path, requests)] == ["cpu", "gpu"]
        assert [call.args[2] for call in decode.call_args_list] == [False, True]


def test_last_pass_uses_only_original_references_and_keeps_unmatched_episodes():
    bank = recovery.Recovery()
    group = [{"episode": i, "duration": 3000, "path": str(i)} for i in range(1, 7)]
    results = {i: ([5, 35], "chapter", 0) if i < 5 else (None, "deferred", 0) for i in range(1, 7)}
    with (
        patch.object(recovery, "read", return_value=np.zeros(30 * 8000, dtype=np.int16)) as decode,
        patch.object(recovery, "signature", return_value=(object(), 0)) as fingerprint,
        patch.object(recovery, "fingerprint_vote", side_effect=[[45, 74], None]) as vote,
    ):
        bank.rescue(group, results)
        assert results[5] == ([45, 74], "chromaprint", 0)
        assert results[6][0] is None
        assert fingerprint.call_count == 6
        assert decode.call_count == 6
        assert len(vote.call_args.args[1]) == 4
        assert vote.call_args.args[1] is vote.call_args_list[0].args[1]


def test_recovery_reuses_audio_already_decoded_by_late_search():
    bank = recovery.Recovery()
    episode = {"path": "clip", "duration": 2700, "episode": 1}
    motif = Mock(clips=[np.zeros((480, 16))], prelude=0)
    motif.window.return_value = (0, 600)
    motif.locate.return_value = None
    with patch.object(season, "read", side_effect=[np.zeros(600 * 8000, "i2"), np.ones(300 * 8000, "i2")]):
        assert season.search(episode, motif, bank) == (None, 900)
    with patch.object(recovery, "read", side_effect=AssertionError):
        samples = bank.take_audio(episode)
    assert len(samples) == 740 * 8000
    assert samples[600 * 8000 - 1] == 0
    assert samples[600 * 8000 :].all()
