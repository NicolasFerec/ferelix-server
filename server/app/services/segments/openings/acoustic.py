"""Refine a predicted interval against the same sound in a different episode."""

import numpy as np


def strongest(values):
    total = best = 0.0
    span = None
    start = 0
    for i, x in enumerate(values):
        total += float(x)
        if total <= 0:
            start = i + 1
            total = 0.0
        elif total > best:
            best = total
            span = start, i + 1
    return span, best


def detail(raw):
    a = raw.reshape(-1, 4, 16).mean(1)
    # Whiten the slowly changing spectrum, suppress sustained notes.
    s = np.pad(a, ((4, 4), (0, 0)), mode="edge").astype("d").cumsum(axis=0)
    d = a - (s[8:] - s[:-8]) / 8
    return (d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 0.5)).astype("f")


def align(left, right, x, y):
    # Search around the predicted relative offset. Keep only the strongest
    # uninterrupted alignment. Neither interval can extend past the audio.
    a, b = x
    l = max(0, int(8 * (a - 10)))
    r = min(len(left), int(8 * (b + 10)))
    shift = round((y[0] - a) * 8)
    base = max(0, l + shift - 96)
    end = min(len(right), r + shift + 96)
    if base >= end or l >= r:
        return None
    sim = left[l:r] @ right[base:end].T
    best = 0
    out = None
    for off in range(shift - 96, shift + 97):
        diag = sim.diagonal(off + l - base)
        if len(diag) < 40:
            continue
        # Reject wrong offsets before looking at individual edges.
        if (diag > 0.6).sum() < 18:
            continue
        span, score = strongest(diag - 0.37)
        if not span or score <= best:
            continue
        start = max(l, base - off) + span[0]
        stop = max(l, base - off) + span[1]
        if stop - start < 40 or score / (stop - start) < 0.10:
            continue
        if min(stop / 8, b) - max(start / 8, a) < 0.45 * (b - a):
            continue
        best = score
        out = [start / 8, stop / 8]
    return out


def interval(scores, limit, threshold):
    span, score = strongest(scores[: limit * 2] - threshold)
    if not span or score < 2 or not 10 <= span[1] - span[0] <= 290:
        return None
    return [span[0] / 2, span[1] / 2]
