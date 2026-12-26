import unittest

import numpy as np

from app.services.segments.openings.acoustic import align, detail, interval


class AcousticTest(unittest.TestCase):
    def test_isolated_intro_with_leading_dialogue(self):
        rng = np.random.default_rng(42)
        left = rng.normal(size=(500, 16, 16)).astype("f")
        right = rng.normal(size=(550, 16, 16)).astype("f")
        right[200:360] = left[100:260]
        start, end = align(detail(left), detail(right), (49, 132), (97, 185))
        self.assertAlmostEqual(start, 50, delta=1)
        self.assertAlmostEqual(end, 130, delta=1)

    def test_silence_is_not_a_match(self):
        sound = detail(np.ones((100, 16, 16), "f"))
        self.assertIsNone(align(sound, sound, (0, 35), (5, 40)))

    def test_padding_is_never_an_intro(self):
        scores = np.r_[np.zeros(60), np.ones(60)]
        self.assertIsNone(interval(scores, 30, 0.6))
        self.assertEqual(interval(scores, 60, 0.6), [30, 60])
