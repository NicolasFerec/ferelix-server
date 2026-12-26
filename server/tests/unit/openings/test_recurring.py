import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from app.services.segments.openings.recurring import recurring
from app.services.segments.openings.visual import FRAMES, PIXELS, Verification


class RecurrenceTests(unittest.TestCase):
    def setUp(self):
        def track(n):
            x = rng.normal(size=(n, 16)).astype("f")
            return x / np.linalg.norm(x, axis=1, keepdims=True)

        rng = np.random.default_rng(42)
        self.seq = [track(300) for _ in range(4)]
        self.theme = track(64)

    def test_requires_three_peers_and_finds_subsecond_offsets(self):
        for i, k in enumerate([99, 130, 148]):
            self.seq[i][k : k + 64] = self.theme
            if i == 1:
                self.assertEqual(recurring(self.seq), [None] * 4)
        np.testing.assert_allclose(
            recurring(self.seq)[:3],
            [[k / 8, k / 8 + 8] for k in (99, 130, 148)],
            atol=0.375,
        )

    def test_ignores_ident_at_zero(self):
        for s in self.seq:
            s[:64] = self.theme
        self.assertEqual(recurring(self.seq), [None] * 4)

    @patch.dict("os.environ", FERELIX_INTRO_CUDA="1")
    def test_stable_edges_skip_followup_reads(self):
        with TemporaryDirectory() as d:
            v = Verification(Path(d))
            self.addCleanup(v.pool.shutdown)
            images = np.zeros((4, FRAMES, PIXELS), "u1")
            with patch("app.services.segments.openings.visual.extract", return_value=images) as extract:
                results = {}
                for i in range(8):
                    results[i] = ([30, 60], "pilot", 180)
                    v.queue({"episode": i, "path": "x"}, [30, 60], str(i))
                v.finish(results, np)
                self.assertEqual(extract.call_count, 2)
                self.assertEqual(v.stats, {"gpu": 4, "omitted": 4})

    def test_keyframes_need_changing_scene_and_matching_rhythm(self):
        from app.services.segments.openings.sparse import anchors, vote

        rng = np.random.default_rng(42)
        title = rng.normal(100, 50, (3, 576))

        def track(start, tail, delta=0):
            x = np.vstack([title, np.full(576, tail)])
            return anchors((start + np.array([0, 3, 6 + delta, 8]), x))

        peers = [track(32, 10), track(75, 100)]
        self.assertEqual(vote([*peers, track(100, 180)]), [[32, 39.5], [75, 82.5], [100, 107.5]])
        self.assertEqual(vote([*peers, track(100, 10)]), [None] * 3)
        self.assertEqual(vote([*peers, track(100, 180, 0.7)]), [None] * 3)
