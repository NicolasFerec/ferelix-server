"""Learn and locate a recurring opening using several distinct episode templates."""

import tempfile
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import numpy as np

from .edges import repair, with_lead


@dataclass
class Motif:
    offsets: tuple[float, ...]
    clips: tuple[np.ndarray, ...]
    lead: float = 0
    prelude: float = 0

    def window(self, limit):
        # Allow variation in the length of the cold open. Widen on a miss.
        start = max(0, int(min(self.offsets)) - 60)
        end = max(t + len(a) / 8 for t, a in zip(self.offsets, self.clips, strict=True))
        return min(start, limit), min(limit, int(end) + 60)

    def locate(self, seq, *, include_lead=True, allow_edits=True):
        votes = []
        for clip in self.clips:
            n = len(clip)
            if len(seq) < n:
                continue
            # Average cosine similarity of high-pass log spectra at each delay.
            scores = np.asarray(sum(np.correlate(seq[:, k], clip[:, k], "valid") for k in range(clip.shape[1]))) / n
            start = int(scores.argmax())
            if scores[start] < 0.43:
                continue
            sim = (seq[start : start + n] * clip).sum(1)
            if min(a.mean() for a in np.array_split(sim, 4)) < 0.22:
                continue
            # Repeated cues at different positions are ambiguous.
            scores[max(0, start - 12) : start + 13] = 0
            if scores.max() > 0.85 * sim.mean():
                continue
            votes.append((start / 8, (start + n) / 8))
        marker = consensus(votes)
        if marker is None and allow_edits:
            marker = repair(seq, self.clips)
        return with_lead(seq, marker, self.lead) if include_lead else marker

    def save(self, path, key):
        path = Path(path)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            np.savez_compressed(
                tmp,
                *self.clips,
                offsets=self.offsets,
                prelude=self.prelude,
                lead=self.lead,
                key=key,
            )
        Path(tmp.name).replace(path)

    @classmethod
    def load(cls, path, key):
        with np.load(path, allow_pickle=False) as z:
            if str(z["key"]) != key:
                return None
            offsets = tuple(map(float, z["offsets"]))
            return cls(
                offsets,
                tuple(z[f"arr_{i}"] for i in range(len(offsets))),
                float(z["lead"]),
                float(z["prelude"]),
            )


def consensus(votes):
    if len(votes) < 2:
        return None
    if np.ptp(votes, axis=0).max() > 1.5:
        return None
    return [float(v) for v in np.median(votes, axis=0)]


def build(details, markers):
    starts = []
    clips = []
    for seq, p in zip(details, markers, strict=True):
        if not p or not 5 <= p[1] - p[0] <= 140:
            continue
        clip = seq[round(p[0] * 8) : round(p[1] * 8)]
        if len(clip) < 40 or np.std(clip, axis=0).mean() < 0.08:
            continue
        starts.append(p[0])
        clips.append(clip.copy())
    # Do not publish a template unless at least three pilots agree acoustically.
    edges = set()
    for i, j in combinations(range(len(clips)), 2):
        a, b = clips[i], clips[j]
        if abs(len(a) - len(b)) > 12:
            continue
        short, long = sorted((a, b), key=len)
        core = short[6:-6]
        sim = np.asarray(sum(np.correlate(long[:, k], core[:, k], "valid") for k in range(short.shape[1]))) / len(core)
        if sim.max() >= 0.44:
            edges.add((i, j))
    for ids in combinations(range(len(clips)), 3):
        if all(pair in edges for pair in combinations(ids, 2)):
            return Motif(tuple(starts[i] for i in ids), tuple(clips[i] for i in ids))
    return None
