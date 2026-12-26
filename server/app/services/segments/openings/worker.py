"""One private scratch directory per season. Only validated markers reach the database."""

import asyncio
import json
import os
import sys
import tempfile

from ..vulkan import configure_headless
from .season import Detector


async def run(episodes):
    vendor = os.getenv("FERELIX_ANALYSIS_VENDOR")
    if vendor == "nvidia":
        configure_headless()
    detector = Detector(tempfile.gettempdir(), vendor)
    markers = await detector.season(episodes)
    return [markers[item["episode"]][0] for item in episodes]


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run(json.load(sys.stdin.buffer))), allow_nan=False))
