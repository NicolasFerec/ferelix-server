"""Look for a differently edited opening only when ordinary matching failed."""

import subprocess

import numpy as np

from .sparse import cached_track
from .visual import FPS, extract, hardware_modes, sample, windows


def rms(a, b):
    # Compute distances without allocating a frames x frames x pixels tensor.
    a, b = a.astype("f"), b.astype("f")
    return np.sqrt(
        np.maximum(
            0,
            (a * a).mean(1)[:, None] + (b * b).mean(1)[None, :] - 2 * (a @ b.T) / a.shape[1],
        )
    )


def candidates(track, peers, side, threshold=16):
    t, x = track
    votes = {}
    for p, frames in peers:
        pos = windows(p)[side] + np.arange(len(frames[side])) / FPS - p[side]
        inner = pos if not side else -pos
        keep = (inner >= 0) & (inner <= 5.5) & (frames[side].std(1) > 8)
        if not keep.any():
            continue
        dist = rms(x, frames[side][keep])
        for k in np.flatnonzero(dist.min(1) < threshold):
            j = dist[k].argmin()
            votes.setdefault(k, []).append(float(t[k] - pos[keep][j]))
    return [float(np.median(v)) for v in votes.values() if len(v) >= 2 and np.ptp(v) <= 1]


def propose(track, peers):
    if len(peers) < 2:
        return None
    duration = np.median([p[1] - p[0] for p, _ in peers])
    starts, ends = [candidates(track, peers, s) for s in (0, 1)]
    if not starts and ends:
        starts = candidates(track, peers, 0, 39)
        if not any(0.85 * duration <= b - a <= min(120, 4 * duration) for a in starts for b in ends):
            starts = [b - duration for b in ends if b > duration]
    if starts and not ends:
        ends = candidates(track, peers, 1, 26)
    pairs = [(a, b) for a in starts for b in ends if 0.85 * duration <= b - a <= min(120, 4 * duration)]
    if not pairs or np.ptp(pairs, axis=0).max() > 2:
        return None
    return np.median(pairs, axis=0).tolist()


def confirm(p, images, peers, origin=None):
    # Verify both estimates against continuous footage, not a single I-frame.
    origin = origin or windows(p)
    bounds = []
    for side in (0, 1):
        votes = []
        for ref, frames in peers:
            offset = windows(ref)[side]
            idx = round((ref[side] - offset) * FPS)
            inside = 12 if not side and p[1] - p[0] > 1.35 * (ref[1] - ref[0]) and ref[1] - ref[0] > 15 else 0
            lo = max(0, idx + inside - (6 if side else 0))
            hi = min(len(frames[side]), idx + inside + (0 if side else 6))
            if hi - lo < 5:
                continue
            clip = frames[side, lo:hi]
            if clip.std(1).mean() < 9:
                continue
            dist = rms(images[side], clip)
            scores = np.array([dist.diagonal(-i).mean() for i in range(len(dist) - len(clip) + 1)])
            best = int(scores.argmin())
            if scores[best] < 16 or (scores[best] < 22 and clip.std(1).mean() > 18):
                votes.append(origin[side] + (best + idx - lo) / FPS)
        if len(votes) < 2 or np.ptp(votes) > 1.0:
            return None
        bounds.append(float(np.median(votes)))
    duration = np.median([r[1] - r[0] for r, _ in peers])
    return bounds if max(5, 0.8 * duration) <= bounds[1] - bounds[0] <= min(120, 4 * duration) else None


def recover(episodes, result, verifier, keys):
    refs = [e for e in episodes if result[e["episode"]][0]]
    missing = [e for e in episodes if not result[e["episode"]][0]]
    if len(refs) < 3 or not missing or len(missing) > len(episodes) / 3:
        return
    cache = verifier.cache

    def pictures(e, p):
        frames, source = sample(cache, keys[e["episode"]], e["path"], windows(p), e.get("cuda_decode", True))
        verifier.stats[source] = verifier.stats.get(source, 0) + 1
        return frames

    peers = []
    for e in refs[:3]:
        i = e["episode"]
        p = result[i][0]
        if i in verifier.jobs:
            p = verifier.jobs[i][0]
        if p[1] - p[0] >= 6:
            frames = pictures(e, p)
            if frames is not None:
                peers.append((p, frames))
    if len(peers) < 2:
        return
    for e in missing:
        i = e["episode"]
        try:
            track = cached_track(e, cache / (keys[i] + ".frames"))
        except OSError, ValueError, subprocess.SubprocessError:
            verifier.stats["unavailable"] = 1
            continue
        p = propose(track, peers)
        if not p:
            continue
        origin = [max(0, int(v) - 7) for v in p]
        for cuda in hardware_modes(e.get("cuda_decode", True)):
            try:
                frames = extract(e["path"], origin, cuda, count=14 * FPS)
                tag = "gpu" if cuda else "cpu"
                verifier.stats[tag] = verifier.stats.get(tag, 0) + 1
                break
            except OSError, ValueError, subprocess.SubprocessError:
                continue
        else:
            verifier.stats["unavailable"] = 1
            continue
        if hit := confirm(p, frames, peers, origin):
            result[i] = (hit, "variant", result[i][2])
