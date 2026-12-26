"""Short opening confirmation."""

import random
import unittest
from unittest.mock import patch

import numpy as np

from app.services.segments.openings import hybrid


class ShortIntroTest(unittest.TestCase):
    def test_two_independent_peers_are_required(self):
        rng = random.Random(44)

        def words(size):
            return tuple(rng.getrandbits(32) for _ in range(size))

        shared = words(80)
        for n in (2, 3, 4):
            indexed = {}
            for i in range(4):
                pts = words(130 + i * 12) + (shared if i < n else words(80)) + words(80)
                indexed[i] = (
                    hybrid.fp.Print(pts, {v: j for j, v in enumerate(pts)}),
                    i * 4,
                )
            with patch.object(
                hybrid,
                "signature",
                side_effect=lambda a, _, indexed=indexed: indexed[int(a[0])],
            ):
                hits = hybrid.refine(
                    [None] * 4,
                    [np.ones((80, 16, 16))] * 4,
                    [np.full(320000, i) for i in range(4)],
                )
            for i, hit in enumerate(hits):
                if n < 3 or i >= n:
                    self.assertIsNone(hit)
                else:
                    self.assertAlmostEqual(hit[0], i * 4 + (130 + i * 12) * hybrid.fp.STEP + 0.5, delta=0.2)
