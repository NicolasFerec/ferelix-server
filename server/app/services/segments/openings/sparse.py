"""Sparse picture anchors for openings with changing music."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np


def keyframes(path, stop):
    r = subprocess.run(
        [
            os.getenv("FERELIX_FFMPEG_PATH", "ffmpeg"),
            "-nostdin",
            "-hide_banner",
            "-filter_threads",
            "1",
            "-threads",
            "2",
            "-skip_frame",
            "nokey",
            "-t",
            str(stop),
            "-i",
            path,
            "-map",
            "0:V:0",
            "-vf",
            "scale=32:18:flags=area,format=gray,showinfo",
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=60,
    )
    t = np.array([float(v) for v in re.findall(rb"pts_time:([0-9.e+-]+)", r.stderr)])
    x = np.frombuffer(r.stdout, "u1").reshape(-1, 576).astype("f")
    if len(x) != len(t):
        raise ValueError("missing frame timestamps")
    keep = np.flatnonzero(t >= 12)
    keep = keep[t[keep].argsort()]
    return t[keep], x[keep]


def anchors(track):
    t, x = track
    out = []
    for i in range(len(t) - 3):
        v = x[i : i + 3]
        dt = t[i : i + 4] - t[i]
        if (
            5 <= dt[-1] <= 15
            and dt[2] >= 4
            and 0.5 <= dt[3] - dt[2] <= 3
            and min(np.diff(dt)) > 0.4
            and v.std(1).min() > 5
            and np.abs(np.diff(v, axis=0)).mean(1).min() > 15
        ):
            out.append((float(t[i]), dt, v, x[i + 3]))
    return out


def matching(a, b):
    if np.max(abs(a[1] - b[1])) > 0.18 or np.mean((a[3] - b[3]) ** 2) < 20**2:
        return False
    return np.max(np.mean((a[2] - b[2]) ** 2, axis=1)) < 13**2


def vote(group, seeds=None):
    result = []
    # Once pilots agree, compare new episodes only against the pilot bank.
    references = group if seeds is None else group[:seeds]
    for i, clips in enumerate(group):
        hits = []
        for a in clips:
            peers = sum(any(matching(a, b) for b in other) for j, other in enumerate(references) if i != j)
            if peers >= 2:
                # Leave half a second before the first differing keyframe.
                hits.append([a[0], float(a[0] + a[1][-1] - 0.5)])
        result.append(hits[0] if len(hits) == 1 else None)
    if sum(bool(p) for p in result) < 3:
        return [None] * len(group)
    return result


def cached_track(item, target):
    if target and target.exists():
        with np.load(target, allow_pickle=False) as z:
            return z["t"], z["x"].astype("f")
    t, x = keyframes(item["path"], min(300, int(item["duration"] / 4)))
    if target:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
            np.savez(f, t=t, x=x.astype("u1"))
        Path(f.name).replace(target)
    return t, x


def scan(item, target=None):
    try:
        return anchors(cached_track(item, target))
    except OSError, ValueError, subprocess.SubprocessError:
        return None
