import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.services.segments.openings.visual import FRAMES, PIXELS, adjust, sample


@patch.dict("os.environ", FERELIX_INTRO_CUDA="1")
class VisualTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(42)
        self.images = rng.integers(16, 235, (4, 2, FRAMES, PIXELS), dtype="u1")
        self.markers = [[30, 70]] * 4
        self.images[:, 0, 16:] = self.images[0, 0, 16:]
        self.images[:, 1, :12] = self.images[0, 1, :12]

    def test_match_on_both_edges(self):
        self.assertEqual(adjust(self.markers, self.images), [[33, 69]] * 4)

    def test_black_or_unrelated_shots_are_not_evidence(self):
        self.assertEqual(adjust(self.markers, self.images * 0), self.markers)
        self.assertEqual(adjust(self.markers[:2], self.images[:2]), self.markers[:2])
        self.images[2:] = 0
        self.assertEqual(adjust(self.markers, self.images), self.markers)

    def test_failed_decode_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            args = (Path(d), "key", "media", (1, 10))
            with patch(
                "app.services.segments.openings.visual.extract", side_effect=[OSError(), self.images[0]]
            ) as call:
                self.assertEqual(sample(*args)[1], "cpu")
                frames, source = sample(*args)
                self.assertEqual(source, "cached")
                np.testing.assert_array_equal(frames, self.images[0])
                self.assertEqual(call.call_count, 2)
            with patch("app.services.segments.openings.visual.extract", side_effect=OSError()):
                self.assertIsNone(sample(Path(d), "changed", "media", (1, 10))[0])

    def test_never_extend_a_skip(self):
        with patch("app.services.segments.openings.visual.transitions", return_value=([1] * 4, [1] * 4)):
            self.assertEqual(adjust(self.markers, self.images), self.markers)

    def test_short_title_requires_both_edges_and_independent_peers(self):
        from app.services.segments.openings.visual import short_edges

        rng = np.random.default_rng(59)
        clips = rng.integers(16, 235, (4, 80, PIXELS), dtype="u1")
        marks = [[20, 26]] * 4
        offsets = [19] * 4
        clips[1:3, 16:52] = clips[0, 16:52]
        self.assertEqual(short_edges(clips, marks, offsets), [[21, 25.5]] * 3 + [[20, 26]])
        clips[2] = clips[3]
        self.assertEqual(short_edges(clips, marks, offsets), marks)
