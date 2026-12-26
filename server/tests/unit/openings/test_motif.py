import tempfile
import unittest
from pathlib import Path

import numpy as np

from app.services.segments.openings.motif import Motif, build


class MotifTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(59)
        samples = rng.normal(size=(5, 800, 16))
        self.audio = (samples / np.linalg.norm(samples, axis=-1, keepdims=True)).astype("f")
        for i, k in enumerate([8, 13, 16, 19, 50]):
            self.audio[i, k * 8 : k * 8 + 96] = self.audio[0, 64:160]
        self.markers = [[8, 20], [13, 25], [16, 28], None]

    def test_requires_three_independent_pilots(self):
        self.assertIsNone(build(self.audio[:4], [*self.markers[:2], None, None]))
        self.assertIsNone(build(self.audio[:4] * 0, self.markers))

    def test_persistent_motif_and_unseen_episode(self):
        m = build(self.audio[:4], self.markers)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "app.services.segments.openings.motif.npz"
            m.save(f, "key")
            self.assertIsNone(Motif.load(f, "new-file"))
            saved = Motif.load(f, "key")
            self.assertEqual(saved.locate(self.audio[4]), [50, 62])
            self.assertIsNone(saved.locate(self.audio[4, :80]))
            self.assertIsNone(saved.locate(self.audio[4] * 0))

    def test_two_equal_locations_are_ambiguous(self):
        m = build(self.audio[:4], self.markers)
        self.audio[4, 100:196] = self.audio[4, 400:496]
        self.assertIsNone(m.locate(self.audio[4]))
