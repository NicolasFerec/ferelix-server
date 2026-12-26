"""Validate acoustic skips against repeated images at the two transitions."""

import hashlib
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

FPS = 4
FRAMES = 26
PIXELS = 32 * 18


def hardware_modes(cuda_decode=True):
    return (True, False) if cuda_decode and os.getenv("FERELIX_INTRO_CUDA") == "1" else (False,)


def extract(path, times, cuda, *, count=FRAMES, fps=FPS):
    cmd = [os.getenv("FERELIX_FFMPEG_PATH", "ffmpeg"), "-nostdin", "-v", "error", "-filter_complex_threads", "1"]
    if cuda:
        cmd += ["-init_hw_device", "cuda=g:0"]
    paths = [path] * len(times) if isinstance(path, (str, Path)) else path
    for source, start in zip(paths, times, strict=True):
        if cuda:
            cmd += [
                "-hwaccel",
                "cuda",
                "-hwaccel_device",
                "g",
                "-hwaccel_output_format",
                "cuda",
            ]
        cmd += [
            "-threads",
            "2",
            "-ss",
            str(start),
            "-t",
            str(count / fps + 0.25),
            "-i",
            source,
        ]
    scale = (
        "scale_cuda=32:18:format=nv12,hwdownload,format=nv12,extractplanes=y"
        if cuda
        else "scale=32:18:flags=area,format=gray"
    )
    graph = (
        ";".join(
            f"[{i}:V:0]fps={fps},{scale},trim=end_frame={count},setsar=1,setpts=PTS-STARTPTS[v{i}]"
            for i in range(len(times))
        )
        + ";"
        + "".join(f"[v{i}]" for i in range(len(times)))
        + f"concat=n={len(times)}:v=1:a=0[out]"
    )
    raw = subprocess.check_output(
        [
            *cmd,
            "-filter_complex",
            graph,
            "-map",
            "[out]",
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "-",
        ],
        stderr=subprocess.DEVNULL,
        timeout=45,
    )
    return np.frombuffer(raw, "u1").reshape(len(times), count, PIXELS)


def target_path(cache, key, times):
    digest = hashlib.sha256(f"{key}:{times}".encode()).hexdigest()
    return cache / (digest + ".gray")


def sample(cache, key, path, times, cuda_decode=True):
    target = target_path(cache, key, times)
    if target.exists():
        data = target.read_bytes()
        if len(data) == 2 * FRAMES * PIXELS:
            return np.frombuffer(data, "u1").reshape(len(times), FRAMES, PIXELS), "cached"
    for cuda in hardware_modes(cuda_decode):
        try:
            frames = extract(path, times, cuda)
        except OSError, ValueError, subprocess.SubprocessError:
            continue
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
            f.write(frames.tobytes())
        Path(f.name).replace(target)
        return frames, "gpu" if cuda else "cpu"
    return None, "unavailable"


def boundary(frames, distance):
    # A match must persist for three consecutive frames in two other episodes.
    # Work in playback order at the start, in reverse order at the end.
    contrast = frames.std(1)
    cuts = np.sqrt(np.mean(np.diff(frames, axis=0) ** 2, axis=1))
    for k in range(3, FRAMES - 5):
        cut = cuts[k - 1] >= 28 and contrast[k : k + 3].mean() > 12
        fade = (
            contrast[k - 3 : k].max() < 1.5
            and contrast[k] > 1.5
            and contrast[k + 1 : k + 5].min() > 3
            and contrast[k + 1 : k + 6].max() > 9
        )
        if not (cut or fade):
            continue
        run = distance[k, :, :-2].copy()
        for d in (1, 2):
            np.maximum(run, distance[k + d, :, d : d + FRAMES - 2], out=run)
        if fade:
            if (run.min(1) < 5).sum() >= 2:
                return k
        elif ((distance[k - 3 : k].min(axis=2).mean(0) > 24) & (run.min(1) < 17)).sum() >= 2:
            return k
    return None


def transitions(images):
    # Bound GPU memory on large seasons. Keep eight reference episodes per batch.
    if len(images) > 16:
        a, b = transitions(images[:16])
        for k in range(16, len(images), 8):
            left, right = transitions([*images[:8], *images[k : k + 8]])
            a.extend(left[8:])
            b.extend(right[8:])
        return a, b
    stack = np.asarray(images, dtype="f")
    count = len(stack)
    starts = []
    ends = []
    for side, output in enumerate((starts, ends)):
        batch = stack[:, side]
        if side:
            batch = batch[:, ::-1]
        x = np.asarray(np.ascontiguousarray(batch).reshape(-1, PIXELS))
        power = (x * x).mean(1)
        dist = np.sqrt(np.maximum(0, power[:, None] + power[None, :] - 2 * (x @ x.T) / PIXELS))
        dist = dist.reshape(count, FRAMES, count, FRAMES)
        for i, seq in enumerate(batch):
            dist[i, :, i, :] = np.inf
            output.append(boundary(seq, dist[i]))
    return starts, ends


def windows(p):
    return max(0, round(p[0]) - 1), max(0, round(p[1]) - 4)


def adjust(markers, images):
    if len(images) < 3:
        return markers
    starts, ends = transitions(images)
    use_start = sum(v is not None for v in starts) >= 3
    use_end = sum(v is not None for v in ends) >= 3
    result = []
    for p, a, b in zip(markers, starts, ends, strict=True):
        l, r = p
        left, right = windows(p)
        # Corrections can only narrow a skip. Leave uncertain cuts untouched.
        if use_start and a is not None:
            v = left + a / FPS
            if l < v <= l + 5:
                l = v
        if use_end and b is not None:
            v = right + (FRAMES - b) / FPS
            if r - 3 <= v < r:
                r = v
        result.append([l, r] if r - l >= 5 else p)
    return result


def combined(cache, requests):
    # Share process startup and CUDA device creation. Isolate failures on retry.
    if (
        hardware_modes()[0]
        and len(requests) == 2
        and all(r[3] for r in requests)
        and not any(target_path(cache, k, t).exists() for k, _, t, _ in requests)
    ):
        paths = [p for _, p, t, _ in requests for _ in t]
        times = [x for _, _, t, _ in requests for x in t]
        try:
            batches = extract(paths, times, True).reshape(2, 2, FRAMES, PIXELS)
        except OSError, ValueError, subprocess.SubprocessError:
            pass
        else:
            for (key, _, t, _), batch in zip(requests, batches, strict=True):
                with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
                    f.write(batch.tobytes())
                Path(f.name).replace(target_path(cache, key, t))
            return [(b, "gpu") for b in batches]
    return [sample(cache, *r) for r in requests]


SHORT_FPS = 8


def short_images(cache, key, path, left, cuda_decode=True):
    target = target_path(cache, key, ("short", left))
    count = 10 * SHORT_FPS
    if target.exists():
        a = np.frombuffer(target.read_bytes(), "u1")
        if a.size == count * PIXELS:
            return a.reshape(count, PIXELS), "cached"
    for cuda in hardware_modes(cuda_decode):
        try:
            a = extract(path, [left], cuda, count=count, fps=SHORT_FPS)[0]
        except OSError, ValueError, subprocess.SubprocessError:
            continue
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
            f.write(a.tobytes())
        Path(f.name).replace(target)
        return a, "gpu" if cuda else "cpu"
    return None, "unavailable"


def short_edges(images, markers, offsets):
    # A title may be briefer than the music. Require independent evidence
    # for both cuts and leave ambiguous intervals untouched.
    result = list(markers)
    if len(images) < 3:
        return result
    for i, raw in enumerate(images):
        a = raw.astype("f")
        cuts = (np.diff(a, axis=0) ** 2).mean(1) > 24**2
        left, right = markers[i]
        start = offsets[i]
        votes = {}
        x = np.asarray(a)
        # Limit the reference bank even for very long seasons.
        for j, other in enumerate(images[:9]):
            if i == j:
                continue
            y = np.asarray(other, dtype="f")
            dist = (x * x).mean(1)[:, None] + (y * y).mean(1)[None, :] - 2 * (x @ y.T) / PIXELS
            for d in range(-12, 13):
                delta = dist.diagonal(d)
                base = max(0, -d)
                # The last unrelated frame and first common frame must
                # touch the same cut. Do the reverse at the trailing cut.
                jumps = np.diff((delta < 19**2).astype("i1"))
                enters = np.flatnonzero(jumps == 1) + 1
                exits = np.flatnonzero(jumps == -1) + 1
                for m in enters:
                    l = m + base
                    if (
                        not cuts[max(0, l - 2) : l].any()
                        or delta[m - 1] < 22**2
                        or abs(start + l / SHORT_FPS - left) > 2
                    ):
                        continue
                    for n in exits:
                        r = n + base
                        if (
                            n - m < 3 * SHORT_FPS
                            or not cuts[r - 1 : r + 1].any()
                            or delta[n] < 22**2
                            or abs(start + r / SHORT_FPS - right) > 2
                        ):
                            continue
                        if a[l:r].std(1).mean() >= 12 and np.quantile(delta[m:n], 0.85) < 17**2:
                            votes.setdefault((l, r), set()).add(j)
        hits = [pair for pair, peers in votes.items() if len(peers) >= 2]
        if hits and np.ptp(hits, axis=0).max() <= 2:
            l, r = np.median(hits, axis=0)
            p = [
                max(left, float(start + l / SHORT_FPS)),
                min(right, float(start + r / SHORT_FPS)),
            ]
            if p[1] - p[0] >= 3:
                result[i] = p
    return result


class Verification:
    def __init__(self, cache):
        self.cache = cache
        self.jobs = {}
        self.pool = ThreadPoolExecutor(2)
        self.stats = {}
        self.probes = []
        self.short = {}

    def queue(self, item, marker, key):
        if marker and 5 <= marker[1] - marker[0] < 8:
            i = item["episode"]
            if i not in self.short:
                left = max(0, int(marker[0] * SHORT_FPS) / SHORT_FPS - 1)
                self.short[i] = (
                    marker,
                    left,
                    self.pool.submit(short_images, self.cache, key, item["path"], left, item.get("cuda_decode", True)),
                )
        elif marker and marker[1] - marker[0] >= 8:
            i = item["episode"]
            self.jobs[i] = (marker, (key, item["path"], windows(marker), item.get("cuda_decode", True)))
            if len(self.jobs) == 4:
                self.probes = self.submit(list(self.jobs))

    def submit(self, ids):
        return [
            (
                ids[k : k + 2],
                self.pool.submit(combined, self.cache, [self.jobs[i][1] for i in ids[k : k + 2]]),
            )
            for k in range(0, len(ids), 2)
        ]

    def finish(self, results):
        ids = []
        images = []

        def collect(tasks):
            for batch, job in tasks:
                for i, (frame, source) in zip(batch, job.result(), strict=True):
                    self.stats[source] = self.stats.get(source, 0) + 1
                    if frame is not None and results[i][0] == self.jobs[i][0]:
                        ids.append(i)
                        images.append(frame)

        clips = []
        for i, (p, left, future) in self.short.items():
            frame, source = future.result()
            self.stats[source] = self.stats.get(source, 0) + 1
            if frame is not None and results[i][0] == p:
                clips.append((i, frame, p, left))
        if clips:
            keys, frames, marks, offsets = zip(*clips, strict=True)
            for i, hit in zip(keys, short_edges(frames, marks, offsets), strict=True):
                results[i] = (hit, *results[i][1:])
        if len(self.jobs) < 3:
            return results
        collect(self.probes or self.submit(list(self.jobs)))
        rest = list(self.jobs)[4:]
        if rest:
            # Only skip further reads when all four probes are usable, show
            # no recurring edge and later durations agree with the pilots.
            lengths = [p[1] - p[0] for p, _ in self.jobs.values()]
            if (
                len(images) == 4
                and np.ptp(lengths) <= 2
                and not any(k is not None for side in transitions(images) for k in side)
            ):
                self.stats["omitted"] = len(rest)
                return results
            collect(self.submit(rest))
        markers = [results[i][0] for i in ids]
        for i, marker in zip(ids, adjust(markers, images), strict=True):
            _, source, seconds = results[i]
            results[i] = (marker, source, seconds)
        return results
