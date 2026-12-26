# SPDX-License-Identifier: GPL-3.0-only
# Python port of Intro Skipper (contributors), modified for Ferelix, 2026-12-24.
"""Chromaprint alignment with cross-episode confirmation for short openings."""

import asyncio
import os
import struct
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from ..extract import ffmpeg
from .rolls import Part

STEP = 4096 / 11025 / 3


@dataclass
class Print:
    points: tuple[int, ...]
    index: dict[int, int]


async def sample(file, credits, limit=600):
    duration = file.duration
    a, b = (
        (max(0, duration - 450), duration)
        if credits
        else (0, min(duration * 0.25 if duration >= 300 else duration, limit))
    )
    raw = await ffmpeg([
        "-ss",
        str(a),
        "-i",
        file.file_path,
        "-to",
        str(b - a),
        "-ac",
        "2",
        "-f",
        "chromaprint",
        "-fp_format",
        "raw",
        "-",
    ])
    if not raw or len(raw) % 4:
        raise ValueError("Invalid Chromaprint fingerprint")
    points = struct.unpack(f"<{len(raw) // 4}I", raw)
    return Print(points, {v: i for i, v in enumerate(points)})


def snapped(a, b):
    return b - (0 if a <= 5 else a)


def varied_runs(runs, left, right, shift, shorts):
    # Reject silence and steady tones before joining or selecting the longest
    # run. Only count matching words, so unrelated audio cannot add diversity.
    varied = []
    for a, b in runs:
        duration = (b - a) * STEP
        if duration < (5.5 if shorts is not None else 8):
            continue
        hits = [i for i in range(a, b + 1) if (left[i] ^ right[i + shift]).bit_count() <= 6]
        if any(
            len({points[i + delta] for i in hits}) < len(hits) * 0.7 for points, delta in ((left, 0), (right, shift))
        ):
            continue
        if (
            shorts is not None
            and duration < 15
            and len(hits) >= 0.8 * (b - a + 1)
            and all(y - x <= 10 for x, y in pairwise(hits))
        ):
            shorts.append((len(hits), a, b, a + shift, b + shift))
        if duration >= 8:
            varied.append([a, b])
    return varied


def contiguous(left, right, shift, maximum, shorts=None):
    start, stop = max(0, -shift), min(len(left), len(right) - shift)
    # Even a perfect run cannot reach the minimum supported duration.
    if (stop - start - 1) * STEP < (5.5 if shorts is not None else 15):
        return None
    runs = []
    for i in range(start, stop):
        if (left[i] ^ right[i + shift]).bit_count() > 6:
            continue
        if runs and (i - runs[-1][1]) * STEP <= 3.5:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    runs = varied_runs(runs, left, right, shift, shorts)
    if not runs:
        return None
    joined = True
    while joined:
        joined = False
        i = 0
        while i + 1 < len(runs):
            (a, b), (c, d) = runs[i : i + 2]
            shorter = min(b - a, d - c) * STEP
            if (
                shorter >= 8
                and (c - b) * STEP <= shorter * 0.5
                and max(snapped(a * STEP, d * STEP), snapped((a + shift) * STEP, (d + shift) * STEP)) <= maximum
            ):
                runs[i : i + 2] = [[a, d]]
                joined = True
            i += 1
    a, b = max(runs, key=lambda r: r[1] - r[0])
    if (b - a) * STEP < 15:
        return None
    return (a * STEP, b * STEP, (a + shift) * STEP, (b + shift) * STEP)


def cap(limits, t):
    return next((x for x in limits if x > t + 0.5), None)


def compare(lhs, rhs, credits=False, left_limits=(), right_limits=(), shorts=None):
    match = compare_aligned(lhs, rhs, credits, left_limits, right_limits, shorts)
    if not match:
        return None
    a, b, c, d = match
    return (0 if a <= 5 else a, b, 0 if c <= 5 else c, d)


def compare_aligned(lhs, rhs, credits=False, left_limits=(), right_limits=(), shorts=None):
    """Keep the original coordinates for callers validating aligned fingerprint words."""
    maximum = min(len(lhs.points), len(rhs.points)) * STEP - 1 if credits else 120
    # HashSet enumerates unique shifts in insertion order. Ties keep the first.
    shifts = {}
    for point, pos in lhs.index.items():
        for delta in range(-2, 3):
            other = rhs.index.get((point + delta) & 0xFFFFFFFF)
            if other is not None:
                shifts[other - pos] = None
    pairs = [p for shift in shifts if (p := contiguous(lhs.points, rhs.points, shift, maximum, shorts))]
    if not pairs:
        return None
    seed = max(range(len(pairs)), key=lambda i: pairs[i][1] - pairs[i][0])
    a, b, c, d = pairs[seed]
    if credits:
        remaining = sorted(pairs[:seed] + pairs[seed + 1 :], key=lambda p: (p[0] - p[1], p[0]))
        joined = True
        while joined:
            joined = False
            for x, y, z, w in remaining.copy():
                before = x < pairs[seed][0] and z < pairs[seed][2] and a <= y + 20 and c <= w + 20
                after = y > pairs[seed][1] and w > pairs[seed][3] and x <= b + 20 and z <= d + 20
                if not (before or after):
                    continue
                u, v, s, t = min(a, x), max(b, y), min(c, z), max(d, w)
                if (
                    max(snapped(u, v), snapped(s, t)) <= maximum
                    and cap(left_limits, u) == cap(left_limits, a)
                    and cap(right_limits, s) == cap(right_limits, c)
                ):
                    a, b, c, d = u, v, s, t
                    remaining.remove((x, y, z, w))
                    joined = True
    return a, b, c, d


def candidates(files, prints, credits, limits, episodes):
    result = {}
    votes = defaultdict(dict)
    for i, left in enumerate(files):
        for right in files[i + 1 :]:
            if episodes.get(left.id, left.id) == episodes.get(right.id, right.id):
                continue
            if left.id not in prints or right.id not in prints:
                continue
            shorts = None if credits else []
            pair = compare(prints[left.id], prints[right.id], credits, limits[left.id], limits[right.id], shorts)
            if not pair and shorts:
                _, a, b, c, d = max(shorts)
                for file, peer, x, y in ((left, right, a, b), (right, left, c, d)):
                    votes[file.id][episodes.get(peer.id, peer.id)] = (x * STEP, y * STEP)
            if not pair:
                continue
            a, b, c, d = pair
            if d <= c or d - c > (int(min(right.duration, 450) - 1) if credits else 120):
                continue
            for file, x, y in ((left, a, b), (right, c, d)):
                offset = max(0, file.duration - 450) if credits else 0
                candidate = Part(x + offset, y + offset, "audio")
                prior = result.get(file.id)
                if not prior or candidate.end - candidate.start > prior.end - prior.start:
                    result[file.id] = candidate
            break
    for key, peers in votes.items():
        if key in result or len(peers) < 2:
            continue
        starts, ends = zip(*peers.values())
        if max(starts) - min(starts) > 1 or max(ends) - min(ends) > 1:
            continue
        # The fingerprint needs context on both sides. Stay inside the
        # transition instead of snapping to a potentially distant chapter.
        start = median(starts)
        result[key] = Part(0 if start < STEP else start + 0.5, median(ends) + 2, "short")
    return result


async def match(files, pending, credits, limits, episodes):
    if not pending or len({episodes.get(f.id, f.id) for f in files}) <= 1:
        return {}, set()
    queue = [f for f in files if f.id in pending]
    # Two encodes of one episode must never corroborate each other.
    if len({episodes.get(f.id, f.id) for f in queue}) == 1:
        episode = episodes.get(queue[0].id, queue[0].id)
        i = files.index(queue[0])
        for neighbours in (reversed(files[:i]), files[i + 1 :]):
            peer = next((f for f in neighbours if episodes.get(f.id, f.id) != episode), None)
            if peer:
                queue.append(peer)
    slots = asyncio.Semaphore(min(3, os.process_cpu_count() or 1))
    prints = {}
    failures = set()

    # For long episodes first look for a complete opening in the prefix.
    # Keep the original search window for late openings and ambiguous matches.
    prefix = 390
    staged = not credits and len(queue) >= 4
    partial = {f.id for f in queue if staged and f.duration * 0.25 >= 500}

    async def read(f, short=False):
        async with slots:
            try:
                prints[f.id] = await sample(f, credits, prefix) if short else await sample(f, credits)
            except RuntimeError, TimeoutError, OSError, ValueError, struct.error:
                failures.add(f.id)

    async with asyncio.TaskGroup() as group:
        for f in queue:
            group.create_task(read(f, f.id in partial))
    if partial:
        early = await asyncio.to_thread(candidates, queue, prints, credits, limits, episodes)
        # A match near the edge could still grow. Never accept short votes
        # or a clipped theme on the strength of the prefix alone.
        complete = {key for key, part in early.items() if part.end - part.start >= 30 and part.end < prefix - 15}
        retry = partial - complete - failures
        if not retry:
            return early, failures
        async with asyncio.TaskGroup() as group:
            for f in queue:
                if f.id in retry:
                    del prints[f.id]
                    group.create_task(read(f))
    return await asyncio.to_thread(candidates, queue, prints, credits, limits, episodes), failures
