"""Cross-check opening boundaries using independent acoustic evidence."""

from itertools import combinations

import numpy as np


def prefix_matches(clips):
    width = min(map(len, clips))
    if width < 8:
        return [False] * len(clips)
    offsets = sorted(set(range(0, width - 7, 4)) | {width - 8})
    windows = [_window_matches([clip[k : k + 8] for clip in clips]) for k in offsets]
    return np.all(windows, axis=0).tolist()


def _window_matches(clips):
    # Compare four seconds of level-independent dynamics with +/- 0.5s jitter.
    votes = [0] * len(clips)
    tracks = []
    for clip in clips:
        x = clip[:8].reshape(32, 4, 16).mean(1)
        tracks.append(x - x.mean(0))
    for i, j in combinations(range(len(tracks)), 2):
        a, b = tracks[i], tracks[j]
        core = a[4:28]
        if core.std() < 0.4:
            continue
        if any(
            (core * v).sum() > 0.85 * np.linalg.norm(core) * np.linalg.norm(v)
            for v in (b[k : k + 24] for k in range(9))
        ):
            votes[i] += 1
            votes[j] += 1
    return [v >= 2 for v in votes]


def anchor(seq, clip):
    if len(seq) < len(clip) or len(clip) < 40:
        return None
    sim = np.asarray(sum(np.correlate(seq[:, k], clip[:, k], "valid") for k in range(clip.shape[1]))) / len(clip)
    pos = int(sim.argmax())
    peak = sim[pos]
    if peak < 0.51:
        return None
    sim[max(0, pos - 12) : pos + 13] = 0
    return pos if sim.max() < peak * 0.85 else None


def paired(seq, clip):
    # Opening and closing bars may be identical despite a shorter middle edit.
    n = len(clip)
    w = min(48, n - 16)
    if w < 40:
        return None
    a = anchor(seq, clip[4 : 4 + w])
    b = anchor(seq, clip[n - 4 - w : n - 4])
    if a is None or b is None:
        return None
    start, stop = a - 4, b + w + 4
    if start < 0 or stop > len(seq) or not 0.75 * n <= stop - start <= 1.2 * n:
        return None
    return start / 8, stop / 8


def repair(seq, clips):
    votes = [v for c in clips if (v := paired(seq, c))]
    if len(votes) < 2:
        return None
    # Require a unique agreeing majority, even when one peer uses a different cut.
    pairs = [(a, b) for a, b in combinations(votes, 2) if max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 1.0]
    if not pairs or np.ptp(np.vstack(pairs), axis=0).max() > 1.5:
        return None
    return np.median(np.vstack(pairs), axis=0).tolist()


def silence(seq, start):
    # Digitally silent lead-ins only. A quiet conversation is not silence.
    end = round(start * 8)
    quiet = np.max(abs(seq[max(0, end - 112) : end]), axis=1) < 0.001
    stops = np.flatnonzero(~quiet)
    prior = stops[stops < len(quiet) - 8]
    left = int(prior[-1] + 1) if len(prior) else 0
    if 32 <= len(quiet) - left <= 96 and quiet[left:-8].all():
        return (len(quiet) - left) / 8
    return 0


def refine_edges(details, markers, locked):
    result = list(markers)
    clips = [
        s[round(a * 8) : round(b * 8)] if p else None
        for s, p in zip(details, markers, strict=True)
        for a, b in [p or (0, 0)]
    ]
    lengths = [len(c) for c in clips if c is not None]
    if len(lengths) < 3:
        return result, 0
    for i, (seq, p) in enumerate(zip(details, markers, strict=True)):
        if locked[i]:
            continue
        others = [c for j, c in enumerate(clips) if i != j and c is not None]
        if p and abs((p[1] - p[0]) * 8 - np.median(lengths)) < 16:
            continue
        vote = repair(seq, others)
        if vote and (not p or abs(vote[1] - p[1]) <= 1.5):
            result[i] = vote
    gaps = [silence(s, p[0]) for s, p in zip(details, result, strict=True) if p]
    gaps = [x for x in gaps if x]
    lead = float(np.median(gaps)) if len(gaps) >= 3 and np.ptp(gaps) <= 1.5 else 0
    return result, lead


def with_lead(seq, p, lead):
    if p and lead:
        gap = silence(seq, p[0])
        if gap and abs(gap - lead) <= 1.5:
            return [p[0] - gap + 1, p[1]]
    return p


def fade_end(spec, p, lengths):
    """Stop inside a sustained fade, only when peers suggest a missing tail."""
    start, end = p
    t = round(end)
    if t < 4 or len(spec) < 2 * (t + 6):
        return p
    level = spec[2 * (t - 4) : 2 * (t + 6)].reshape(10, -1).mean(1)
    # A fade to digital silence can safely end within that silence.
    for j in range(1, 3):
        if level[4 + j] < 0.1 and np.all(np.diff(level[2 : 5 + j]) < 0):
            return [start, max(end, t + j + 0.25)]
    if sum(length > end - start + 3 for length in lengths) < 2:
        return p
    for n in (4, 5):
        tail = level[4 : 4 + n]
        if np.all(np.diff(tail) < -0.15) and tail[0] - tail[-1] > 2.4 and level[4 + n] > tail[-1]:
            return [start, t + min(3.5, n - 1)]
    return p


def fade_start(raw, p):
    """Estimate a hard cut to a quiet prelude before a long opening."""
    if not p or p[1] - p[0] < 60 or p[0] < 5:
        return 0
    end = round(p[0] * 2)
    x = raw[end - 10 : end].reshape(40, -1).mean(1)
    k = int(np.argmin(np.diff(x))) + 1
    if not 8 <= k <= 24 or x[k - 1] - x[k] < 0.5 or np.max(x[k:]) > np.mean(x[k - 4 : k]) + 0.1:
        return 0
    return (40 - k) / 8


def prelude(raw, p, seconds):
    if not p or not seconds or p[0] < seconds:
        return p
    # Require local evidence even on unseen episodes.
    end = round(p[0] * 2)
    levels = raw[end - round(seconds * 2) : end].mean((1, 2))
    if len(levels) and levels.max() < 8 and np.max(np.abs(np.diff(levels))) < 0.7:
        return [p[0] - seconds, p[1]]
    return p
