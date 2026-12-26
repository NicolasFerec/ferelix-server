"""One private scratch directory per season. Only validated markers reach the database."""

import asyncio
import json
import sys
import tempfile

from .season import Detector


async def run(episodes):
    detector = Detector(tempfile.gettempdir())
    markers = await detector.season(episodes)
    return [markers[item["episode"]][0] for item in episodes]


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run(json.load(sys.stdin.buffer))), allow_nan=False))
