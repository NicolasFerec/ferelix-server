import unittest

import numpy as np

from app.services.segments.openings.edges import fade_end, prefix_matches, refine_edges, repair, with_lead


class EdgeTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(42)
        self.x = self.rng.normal(size=(4, 600, 16))
        self.x /= np.linalg.norm(self.x, axis=2, keepdims=True)
        for t in self.x[1:]:
            t[120:360] = self.x[0, 120:360]

    def test_middle_edited_and_chapter_protected(self):
        self.x[3, 200:328] = self.x[0, 232:360]
        self.x[3, 328:360] = 0
        markers = [[15, 45]] * 3 + [[27, 41]]
        result, _ = refine_edges(self.x, markers, [False] * 4)
        self.assertEqual(result[-1], [15, 41])
        locked, _ = refine_edges(self.x, markers, [True] * 4)
        self.assertEqual(locked, markers)

    def test_one_anchor_cannot_confirm_a_skip(self):
        self.x[3, 260:360] = 0
        self.assertIsNone(repair(self.x[3], self.x[:3, 120:360]))

    def test_silence_requires_agreement_and_local_confirmation(self):
        self.x[:2, 56:120] = 0
        markers = [[15, 45]] * 4
        self.assertEqual(refine_edges(self.x, markers, [False] * 4)[1], 0)
        self.x[2, 56:120] = 0
        _, lead = refine_edges(self.x, markers, [False] * 4)
        self.assertEqual(with_lead(self.x[0], markers[0], lead), [8, 45])
        self.assertEqual(with_lead(self.x[3], markers[3], lead), [15, 45])

    def test_cold_open_before_chapter(self):
        first = self.rng.normal(size=(8, 16, 16))
        self.assertEqual(prefix_matches([first, first, first, first * 0]), [True] * 3 + [False])

    def test_fade_needs_peer_duration_and_unbroken_decay(self):
        x = np.ones((40, 16, 16)) * 10
        x[20:30] = np.repeat([10, 9, 8, 7, 6], 2)[:, None, None]
        self.assertEqual(fade_end(x, [1, 10], [14, 14]), [1, 13.5])
        self.assertEqual(fade_end(x, [1, 10], [14, 9]), [1, 10])
        x[26] = 11
        self.assertEqual(fade_end(x, [1, 10], [14, 14]), [1, 10])

    def test_prelude_requires_quiet_audio(self):
        from app.services.segments.openings.edges import fade_start, prelude

        spec = np.full((200, 16, 16), 10.0)
        p = [20, 90]
        self.assertEqual(fade_start(spec, p), 0)
        self.assertEqual(prelude(spec, p, 2), p)
        spec[34:40] = 6
        self.assertEqual(fade_start(spec, p), 3)
        self.assertEqual(prelude(spec, p, 2), [18, 90])
