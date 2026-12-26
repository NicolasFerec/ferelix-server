"""Exercise the multi-episode policy without media or production data."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.services.segments.openings import season


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.items = [{"path": __file__, "episode": i, "season": "show/1", "duration": 1400} for i in range(1, 13)]
        self.detector = object.__new__(season.Detector)
        self.detector.cache = Path(temp.name)
        self.detector.revision = "test"
        self.enterContext(patch.object(season, "scan", return_value=[]))
        self.empty = ([None] * 4, None, [300] * 4)

    async def test_premiere_is_not_a_pilot_and_negative_cache_rechecks(self):
        self.detector.pilots = AsyncMock(return_value=self.empty)
        with patch.object(season, "named", return_value=None):
            results = await self.detector.season(self.items)
        self.assertEqual(self.detector.pilots.call_args_list[0].args[0], self.items[1:5])
        self.assertEqual(self.detector.pilots.await_count, 2)
        self.assertEqual(results[6][1], "deferred")
        self.assertEqual(len(results), 12)

    async def test_partial_agreement_without_template_requires_full_scan(self):
        self.detector.pilots = AsyncMock(side_effect=[([[8, 40], None, None, None], None, [180] * 4), self.empty])
        results = await self.detector.season(self.items[1:9])
        self.assertEqual(self.detector.pilots.await_count, 2)
        self.assertEqual(results[6][1], "fallback")

    async def test_duplicate_episode_cannot_train_a_motif(self):
        with self.assertRaises(ValueError):
            await self.detector.season([*self.items[:4], self.items[1]])

    def test_file_replacement_or_model_change_invalidates_key(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "media"
            group = [dict(self.items[1], path=str(f))]
            f.write_bytes(b"a")
            key = season.cache_key(group, "1")
            self.assertNotEqual(season.cache_key(group, "2"), key)
            f.write_bytes(b"changed")
            self.assertNotEqual(season.cache_key(group, "1"), key)

    def test_late_search_reuses_overlap_and_limits_decoding(self):

        import numpy as np

        spec = np.zeros((1200, 16, 16))
        motif = Mock(prelude=0, clips=[np.zeros((720, 16))])
        motif.locate.return_value = [80, 170]
        with patch.object(season, "read", return_value=np.zeros(300 * 8000)) as read:
            found, n = season.late_opening({"duration": 2700, "path": "x"}, motif, spec)
            self.assertEqual((found, n), ([588, 678], 900))
            read.assert_called_once_with(("x", 600, 900))
            motif.clips = [np.zeros((96, 16))]
            self.assertEqual(season.late_opening({"duration": 2700}, motif, spec), (None, 600))
            self.assertEqual(read.call_count, 1)

    async def test_complete_season_cache_tracks_members(self):
        self.detector.pilots = AsyncMock(return_value=self.empty)
        episodes = self.items[:4]
        first = await self.detector.season(episodes)
        cached = await self.detector.season(episodes[::-1])
        self.assertEqual(cached, {i: (p, source, 0) for i, (p, source, _) in first.items()})
        self.detector.pilots.assert_awaited_once()
        with patch.object(season, "named", return_value=None):
            await self.detector.season(self.items[:5])
        self.assertEqual(self.detector.pilots.await_count, 2)

    def test_completion_requires_same_start(self):

        import numpy as np

        motif = Mock(clips=[np.zeros((560, 16))])
        with patch.object(season, "read", return_value=np.zeros(78 * 8000, "i2")):
            motif.locate.return_value = [3, 73]
            item = {"path": "x", "duration": 3000}
            self.assertEqual(season.complete(item, motif, [535, 599], 600), ([535, 605], 78))
            motif.locate.return_value = [6, 76]
            self.assertIsNone(season.complete(item, motif, [535, 599], 600)[0])

    async def test_later_template_recovers_missing_pilot(self):

        m = Mock()
        self.detector.pilots = AsyncMock(
            side_effect=[
                ([[8, 40], None, None, None], None, [600] * 4),
                ([None] * 4, m, [600] * 4),
            ]
        )
        self.detector.cached_search = Mock(return_value=([720, 790], 900))
        with patch.object(season.Verification, "queue"):
            result = await self.detector.season(self.items[1:9])
        self.assertEqual(result[3], ([720, 790], "recovered", 1500))
        self.assertEqual(result[2][0], [8, 40])

    def test_late_search_stops_at_first_confirmed_chunk(self):

        import numpy as np

        motif = Mock(prelude=0, clips=[np.zeros((560, 16))])
        motif.locate.return_value = [210, 280]
        with patch.object(season, "read", return_value=np.zeros(300 * 8000, "i2")) as reader:
            p, n = season.late_opening({"duration": 3900, "path": "x"}, motif, np.zeros((1200, 16, 16)))
            self.assertEqual((p, n), ([738, 808], 900))
            reader.assert_called_once_with(("x", 600, 900))

    async def test_unsuccessful_retry_preserves_previous_theme(self):
        motif = object()
        self.detector.explicit = set()
        self.detector.pilots = AsyncMock(side_effect=[([[8, 40]] * 4, motif, [180] * 4), self.empty])
        with (
            patch.object(season, "named", return_value=None),
            patch.object(
                self.detector, "cached_search", side_effect=[(None, 180)] * 4 + [([10, 42], 180)] * 4
            ) as search,
        ):
            result = await self.detector.analyze(self.items, Mock())
        self.assertEqual(search.call_count, 8)
        self.assertIs(search.call_args.args[1], motif)
        self.assertEqual(result[1][0], [10, 42])
