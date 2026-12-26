"""Find short themes without relying on the classifier's interval proposal."""

from itertools import combinations

import numpy as np

from .acoustic import strongest
from .motif import consensus


def tracks(seq):
    # Four seconds of dynamics, sampled at every possible eighth of a second.
    return np.lib.stride_tricks.sliding_window_view(seq, 32, axis=0).reshape(len(seq) - 31, -1)


def pair(a, b, xp):
    if min(len(a), len(b)) < 40:
        return None
    # Subsample one axis only. Every five-second match contains a full window.
    x = xp.asarray(tracks(a)[::8])
    y = xp.asarray(tracks(b))
    scores = x @ y.T / 32
    scores[:10, :80] = 0
    u, v = divmod(int(scores.argmax()), len(y))
    if float(scores[u, v]) < 0.56:
        return None
    offset = v - u * 8
    l, r = max(0, -offset), max(0, offset)
    n = min(len(a) - l, len(b) - r)
    sim = (a[l : l + n] * b[r : r + n]).sum(1)
    span, score = strongest(sim - 0.39)
    if not span:
        return None
    i, j = span
    if not 40 <= j - i <= 120 or score / (j - i) < 0.14 or min(z.mean() for z in np.array_split(sim[i:j], 4)) < 0.35:
        return None
    return [[(k + i) / 8, (k + j) / 8] for k in (l, r)]


def recurring(details, xp=np):
    votes = [[] for _ in details]
    for i, j in combinations(range(len(details)), 2):
        hit = pair(details[i], details[j], xp)
        if hit:
            votes[i].append(hit[0])
            votes[j].append(hit[1])
    hits = [consensus(v) for v in votes]
    # Exclude fixed distributor idents and reject unsupported two-episode cues.
    good = [p for p in hits if p]
    if len(good) < 3 or max(p[0] for p in good) < 10:
        return [None] * len(details)
    return hits
