"""Conservative audio fallbacks for episodes without an opening."""

import subprocess
from itertools import combinations

import numpy as np

from app.services.segments.skipper14 import fingerprint as fp

from .acoustic import detail, strongest
from .edges import anchor
from .hybrid import read, signature, spectrum
from .motif import Motif, consensus


def common_theme(spec, marks):
    """Align three pilots by their music, even when the predicted cuts differ."""
    ids = [i for i, p in enumerate(marks) if p and 20 <= p[1] - p[0] <= 140]
    if len(ids) < 3 or not spec:
        return None
    tracks = {i: detail(spec[i]) for i in ids}
    best = None
    for group in combinations(ids, 3):
        # Search near each proposal, allowing missing bars on either side.
        windows = []
        for i in group:
            a, b = marks[i]
            lo = max(0, round((a - 12) * 8))
            windows.append((lo, tracks[i][lo : round((b + 12) * 8)]))
        mid = round(sum(marks[group[0]]) * 4) - windows[0][0]
        seed = windows[0][1][mid - 48 : mid + 48]
        offsets = [anchor(x, seed) for _, x in windows]
        if None in offsets:
            continue
        left = min(offsets)
        right = min(len(x) - k for (_, x), k in zip(windows, offsets, strict=True))
        aligned = [x[k - left : k + right] for (_, x), k in zip(windows, offsets, strict=True)]
        similarity = np.mean([(x * y).sum(1) for x, y in combinations(aligned, 2)], axis=0)
        span, _ = strongest(similarity - 0.39)
        if not span:
            continue
        a, b = span
        if not a <= left < b or not 160 <= b - a <= 1120:
            continue
        if min(x.mean() for x in np.array_split(similarity[a:b], 4)) < 0.45:
            continue
        starts = tuple((lo + k - left + a) / 8 for (lo, _), k in zip(windows, offsets, strict=True))
        if any(
            min(t + (b - a) / 8, marks[i][1]) - max(t, marks[i][0]) < 0.65 * (marks[i][1] - marks[i][0])
            for i, t in zip(group, starts, strict=True)
        ):
            continue
        if best is None or b - a > len(best.clips[0]):
            best = Motif(starts, tuple(x[a:b].copy() for x in aligned))
    return best


def fingerprint_vote(target, references):
    """Require a substantial, continuous match with two different episodes."""
    votes = []
    words = np.asarray(target.points, dtype=np.uint32)
    for ref in references:
        match = fp.compare_aligned(target, ref)
        if not match:
            continue
        a, b, c, d = match
        if d - c < max(18, 0.75 * len(ref.points) * fp.STEP):
            continue
        # Reject stitched matches across a dialogue scene or a silent tail.
        i, j, n = (round(v / fp.STEP) for v in (a, c, b - a))
        x = words[i : i + n]
        y = np.asarray(ref.points[j : j + n], dtype=np.uint32)
        if len(x) != n or len(y) != n:
            continue
        # A repeated cue (for example a recap) has no unique skip position.
        candidates = np.lib.stride_tricks.sliding_window_view(words, n)
        stride = max(1, n // 32)
        scores = np.bitwise_count(candidates[:, ::stride] ^ y[::stride]).mean(1)
        if np.any((scores < 7) & (np.abs(np.arange(len(scores)) - i) > 12)):
            continue
        distances = np.bitwise_count(x ^ y)
        if max(part.mean() for part in np.array_split(distances, 8)) <= 7:
            votes.append((a, b))
    marker = consensus(votes)
    if marker and marker[0] <= 5:
        marker[0] = 0
    return marker


def recovery_limit(episode):
    # Allow a theme starting near the ten-minute mark to finish.
    return min(740, int(episode["duration"] / 3))


class Recovery:
    def __init__(self):
        self.themes = []
        self.audio = {}
        self.clips = {}

    def remember(self, group, marks, pcm):
        if not pcm:
            return
        for ep, p, samples in zip(group, marks, pcm, strict=True):
            if p and 20 <= p[1] - p[0] <= 120 and p[1] * 8000 <= len(samples) and len(self.clips) < 4:
                self.clips[ep["episode"]] = samples[round(p[0] * 8000) : round(p[1] * 8000)].copy()

    def reference_prints(self, episodes, results):
        # Chapters and cached pilots have no decoded samples. Read just their
        # marked intervals if the buffered clips cannot supply two votes.
        refs = {e["episode"]: self.clips[e["episode"]] for e in episodes if e["episode"] in self.clips}
        if len(refs) < 2:
            for e in episodes:
                i = e["episode"]
                p = results[i][0]
                if i in refs:
                    continue
                start = int(p[0])
                try:
                    samples = read((e["path"], start, int(np.ceil(p[1]))))
                except OSError, ValueError, subprocess.SubprocessError:
                    continue
                refs[i] = samples[round((p[0] - start) * 8000) : round((p[1] - start) * 8000)]
                if len(refs) >= 4:
                    break
        return [signature(x, None)[0] for x in refs.values()]

    def take_audio(self, episode):
        limit = recovery_limit(episode)
        samples = self.audio.pop(episode["episode"], None)
        if samples is None:
            return read((episode["path"], 0, limit))
        buffered = len(samples) // 8000
        if buffered < limit:
            return np.concatenate((samples, read((episode["path"], buffered, limit))))
        return samples[: limit * 8000]

    def rescue(self, episodes, results):
        missing = [e for e in episodes if not results[e["episode"]][0]]
        if not missing or len(missing) > len(episodes) / 3 or len(episodes) - len(missing) < 3:
            return
        references = [e for e in episodes if (p := results[e["episode"]][0]) and 20 <= p[1] - p[0] <= 120]
        if not self.themes and len(references) < 2:
            return
        prints = None
        for e in missing:
            i = e["episode"]
            try:
                samples = self.take_audio(e)
                hits = []
                if self.themes:
                    seq = detail(spectrum(samples))
                    hits = [p for theme in self.themes if (p := theme.locate(seq, allow_edits=False))]
                if hits:
                    marker = hits[0] if len(hits) == 1 else consensus(hits)
                    source = "alternate"
                else:
                    if prints is None:
                        prints = self.reference_prints(references, results)
                    if len(prints) < 2:
                        continue
                    marker = fingerprint_vote(signature(samples, None)[0], prints)
                    source = "chromaprint"
                if marker:
                    results[i] = (marker, source, results[i][2])
            except OSError, ValueError, subprocess.SubprocessError:
                # Optional recovery must not invalidate previously verified markers.
                continue
