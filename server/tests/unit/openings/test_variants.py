import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.services.segments.openings.sparse import cached_track
from app.services.segments.openings.variants import confirm, propose
from app.services.segments.openings.visual import FRAMES, PIXELS


class VariantTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(42)
        self.frames = self.rng.integers(16, 235, (2, FRAMES, PIXELS), dtype="u1")
        self.peers = [([20, 40], self.frames), ([30, 50], self.frames.copy())]
        self.track = (np.array([41.0, 78.0]), self.frames[[0, 1], [8, 8]])

    def test_long_premiere_needs_both_anchors(self):
        self.assertEqual(propose(self.track, self.peers), [40, 80])
        self.assertEqual(confirm([40, 80], self.frames, self.peers), [40, 80])
        changed = self.frames.copy()
        changed[1] = 0
        self.assertIsNone(confirm([40, 80], changed, self.peers))
        self.assertIsNone(propose(self.track, self.peers[:1]))

    def test_disagreeing_positions_are_ambiguous(self):
        t, x = self.track
        self.assertIsNone(propose((np.r_[t, 90], np.vstack([x, x[1]])), self.peers))

    def test_index_reuse(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch("app.services.segments.openings.sparse.keyframes", return_value=self.track) as decode,
        ):
            for _ in range(2):
                _, x = cached_track({"path": "x", "duration": 1800}, Path(root) / "test.frames")
                np.testing.assert_array_equal(x, self.track[1])
            decode.assert_called_once()
