"""Cross-episode proposals, spectral alignment and Chromaprint confirmation."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from types import SimpleNamespace

import numpy as np

from app.services.segments.skipper14 import fingerprint as fp
from app.services.segments.skipper14 import timing

from .acoustic import align, detail, interval
from .motif import build
from .network import c, features, predict
from .recurring import recurring


def load_model(path):
    with np.load(path) as a:
        return [c.asarray(a[f"arr_{i}"]) for i in range(6)], float(a["threshold"])


def read(x):
    path, start, end = x
    stream = subprocess.check_output(
        [
            os.getenv("FERELIX_FFMPEG_PATH", "ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-threads",
            "2",
            "-ss",
            str(start),
            "-i",
            path,
            "-map",
            "0:a:0",
            "-t",
            str(end - start),
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "-",
        ],
        timeout=180,
    )
    a = np.frombuffer(stream, dtype="<i2")
    if len(a) < (end - start - 1) * 8000:
        raise ValueError("incomplete audio")
    return np.pad(a[: (end - start) * 8000], (0, max(0, (end - start) * 8000 - len(a))))


def spectrum(pcm):
    a = pcm.astype("f").reshape(-1, 16, 250)
    b = np.abs(np.fft.rfft(a * np.hanning(250).astype("f"), axis=2))
    return np.log1p(np.add.reduceat(b, [1, 3, 5, 7, 9, 12, 15, 19, 24, 30, 37, 46, 57, 70, 86, 104], axis=2))


def signature(pcm, guess):
    lo, hi = (max(0, int(guess[0]) - 15), int(guess[1]) + 15) if guess else (0, len(pcm) // 8000)
    words = subprocess.check_output(
        [
            os.getenv("FERELIX_FFMPEG_PATH", "ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-i",
            "-",
            "-ac",
            "2",
            "-f",
            "chromaprint",
            "-fp_format",
            "raw",
            "-",
        ],
        input=pcm[lo * 8000 : hi * 8000].tobytes(),
        timeout=20,
    )
    pts = tuple(map(int, np.frombuffer(words, "<u4")))
    return fp.Print(pts, {v: i for i, v in enumerate(pts)}), lo


def trim_print(i, details, markers):
    start, end = markers[i]
    hits = []
    for j, other in enumerate(markers):
        if j == i or not other:
            continue
        hit = align(details[i], details[j], markers[i], other)
        if hit and start <= hit[0] < hit[1] <= end:
            hits.append(hit)
    if len(hits) >= 2 and np.max(np.ptp(hits, axis=0)) < 1:
        return np.median(hits, axis=0).tolist()
    return None


def refine(guesses, spec, pcm):
    details = [detail(a) for a in spec]
    out = [None] * 4
    aligned = [[] for _ in out]
    for i, j in combinations(range(4), 2):
        x, y = guesses[i], guesses[j]
        if x and y:
            for a, b in [(i, j), (j, i)]:
                hit = align(details[a], details[b], guesses[a], guesses[b])
                if hit:
                    aligned[a].append(hit)
    for i, hits in enumerate(aligned):
        if len(hits) >= 2:
            l, r = np.median(hits, axis=0)
            if np.ptp(np.array(hits)[:, 1]) <= 3:
                out[i] = [float(l), float(r)]
    if not all(out):
        missing = [i for i, marker in enumerate(out) if not marker]
        confirm_prints(pcm, guesses, out)
        # Fingerprints can spill into stationary background noise. Only trim
        # when independent peers agree on a shorter, contained alignment.
        for i in missing:
            if out[i]:
                trimmed = trim_print(i, details, out)
                if trimmed:
                    out[i] = trimmed
    return out


async def detect(group, model, *, capture=None, chapter_mask=None):
    if len({x["episode"] for x in group}) != 4 or len(group) != 4:
        raise ValueError("need four distinct episodes")
    if len({x["season"] for x in group}) != 1:
        raise ValueError("mixed seasons")
    weights, threshold = model
    chapters = []
    for f in group:
        ch, _ = await timing.embedded(SimpleNamespace(file_path=f["path"], duration=f["duration"]))
        part = timing.chapter(ch, f["duration"], "intro")
        chapters.append([part.start, part.end] if part else None)
    if chapter_mask is not None:
        chapter_mask.extend(bool(p) for p in chapters)
    if all(chapters):
        return chapters, [0] * 4
    maxima = [min(600, int(x["duration"] / 4)) for x in group]
    pcm = [np.zeros(0, dtype="<i2") for _ in group]
    spec = [np.empty((0, 16, 16), dtype="f") for _ in group]

    def scan(limits):
        ids = [i for i in range(4) if limits[i] * 8000 > len(pcm[i])]
        with ThreadPoolExecutor(3) as pool:
            blocks = pool.map(read, [(group[i]["path"], len(pcm[i]) // 8000, limits[i]) for i in ids])
            for i, block in zip(ids, blocks, strict=True):
                pcm[i] = np.concatenate((pcm[i], block))
                s = spectrum(block)
                spec[i] = s if not len(spec[i]) else np.concatenate((spec[i], s))
        a = np.zeros((4, max(limits) * 2, 16), "f")
        for i, s in enumerate(spec):
            a[i, : len(s)] = s.mean(1)
        return [interval(r, n, threshold) for r, n in zip(predict(features(a), weights), limits, strict=True)]

    limits = [min(180, n) for n in maxima]
    candidates = scan(limits)
    if not any(chapters) and not any(p and p[1] - p[0] >= 15 for p in candidates):
        details = [detail(a) for a in spec]
        short = recurring(details, c)
        if all(short) and build(details, short):
            if capture is not None:
                capture.extend(spec)
            return short, limits
    stable = [p for p in candidates if p and p[1] < 165 and p[1] - p[0] >= 8]
    if len(stable) < 3 or np.ptp([p[1] - p[0] for p in stable]) > 8:
        limits = maxima
    else:
        # Restrict subsequent reads to missing/outlying episodes only.
        limits = [l if p in stable else m for l, m, p in zip(limits, maxima, candidates, strict=True)]
    if any(n * 8000 > len(a) for n, a in zip(limits, pcm, strict=True)):
        candidates = scan(limits)
    found = refine(candidates, spec, pcm)
    if capture is not None:
        capture.extend(spec)
    return [ch or p for ch, p in zip(chapters, found, strict=True)], limits


def confirm_prints(pcm, guesses, out):
    # Confirm uncertain proposals using original Chromaprint comparison
    # on in-memory audio, without opening the video a second time.
    with ThreadPoolExecutor(3) as pool:
        prints = list(pool.map(signature, pcm, guesses))
    for i, j in combinations(range(4), 2):
        if out[i] and out[j]:
            continue
        match = fp.compare(prints[i][0], prints[j][0])
        if not match:
            continue
        for k, (a, b) in [(i, match[:2]), (j, match[2:])]:
            offset = prints[k][1]
            if not out[k] and b - a <= 120:
                out[k] = [offset + a, offset + b + 1.5]
    if not all(out):
        # compare() reports long matches only. Reuse the production
        # two-peer vote for short openings in the same buffered data.
        files = [SimpleNamespace(id=k, duration=len(pcm[k]) / 8000) for k in range(4)]
        votes = fp.candidates(
            files,
            {k: item[0] for k, item in enumerate(prints)},
            False,
            {k: [] for k in range(4)},
            {},
        )
        for k, part in votes.items():
            if not out[k] and part.source == "short":
                base = prints[k][1]
                out[k] = [base + part.start, base + part.end]
