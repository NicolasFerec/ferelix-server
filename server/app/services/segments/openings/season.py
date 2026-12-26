"""Season-level detection and reuse of confirmed signatures."""

import asyncio
import hashlib
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.services.segments.skipper14 import timing

from .acoustic import align, detail, interval
from .edges import fade_end, fade_start, prefix_matches, prelude, refine_edges, with_lead
from .hybrid import detect, load_model, read, spectrum
from .motif import Motif, build, consensus
from .network import Predictor
from .recovery import Recovery, common_theme, recovery_limit
from .recurring import recurring
from .sparse import scan, vote
from .variants import recover
from .visual import Verification


def specialize(spec, markers, model):
    # A neural proposal alone is never sufficient for a short skip.
    weights, threshold = model
    signals = [detail(a) for a in spec]
    t = max(map(len, spec))
    a = np.zeros((4, t, 16), "f")
    for i, x in enumerate(spec):
        a[i, : len(x)] = x.mean(1)
    probs = weights(a)
    guesses = [p or interval(r, len(x) // 2, threshold) for p, r, x in zip(markers, probs, spec, strict=True)]
    result = markers.copy()
    for i, p in enumerate(guesses):
        if result[i] or not p or not 5 <= p[1] - p[0] <= 18:
            continue
        hits = []
        for j, q in enumerate(guesses):
            if i == j or not q or abs((q[1] - q[0]) - (p[1] - p[0])) > 5:
                continue
            hit = align(signals[i], signals[j], p, q)
            if hit and 5 <= hit[1] - hit[0] <= 18:
                hits.append(hit)
        result[i] = consensus(hits)
    return result


def learn(spec, markers, short, locked):
    if not spec:
        return markers, None
    if not all(markers):
        markers = specialize(spec, markers, short)
    details = [detail(a) for a in spec]
    if not any(markers):
        markers = recurring(details)
    markers, lead = refine_edges(details, markers, locked)
    motif = build(details, markers)
    if motif:
        motif.lead = lead
        cuts = [fade_start(a, p) for a, p in zip(spec, markers, strict=True)]
        cuts = [x for x in cuts if x]
        if not lead and len(cuts) >= 3 and np.ptp(cuts) <= 0.75:
            motif.prelude = min(cuts) - 1
        for i, p in enumerate(markers):
            if not p:
                markers[i] = motif.locate(details[i], include_lead=False)
    lengths = [p[1] - p[0] for p in markers if p]
    return [
        p
        if lock or not p
        else prelude(
            raw,
            with_lead(s, fade_end(raw, p, lengths), lead),
            motif.prelude if motif else 0,
        )
        for raw, s, p, lock in zip(spec, details, markers, locked, strict=True)
    ], motif


def late_opening(ep, motif, spec, *, buffered=None):
    # Only a long, confirmed template justifies reading beyond ten minutes.
    used = len(spec) // 2
    stop = min(1200, int(ep["duration"] / 3))
    width = max(map(len, motif.clips))
    if used < 600 or width < 15 * 8 or stop <= used:
        return None, used
    start = max(0, used - (width + 7) // 8 - 2)
    # Stop reading once a complete, unambiguous theme is found.
    mid = min(stop, used + 300)
    samples = read((ep["path"], used, mid))
    if buffered is not None:
        buffered.append(samples[: (recovery_limit(ep) - used) * 8000])
    extra = spectrum(samples)
    raw = np.concatenate((spec[start * 2 :], extra))
    seq = detail(raw)
    hit = prelude(raw, motif.locate(seq, allow_edits=False), motif.prelude)
    if hit:
        return [v + start for v in hit], mid
    if mid < stop:
        tail = spectrum(read((ep["path"], mid, stop)))
        raw = np.concatenate((raw, tail))
        hit = prelude(raw, motif.locate(detail(raw), allow_edits=False), motif.prelude)
    return ([v + start for v in hit] if hit else None), stop


def complete(ep, motif, p, n):
    # A truncated pilot must match the complete theme at the original start.
    left = max(0, int(p[0]) - 3)
    right = min(int(ep["duration"]), left + int(max(map(len, motif.clips)) / 8) + 8)
    if right <= n:
        return None, 0
    hit = motif.locate(detail(spectrum(read((ep["path"], left, right)))), allow_edits=False)
    if hit and abs(left + hit[0] - p[0]) <= 2 and left + hit[1] > p[1]:
        return [left + t for t in hit], right - left
    return None, right - left


def rescue_template(group, spec, marks, limits, locked):
    # Two full pilots and a third cut off at the scan horizon can form
    # a season template. Extend only the truncated episode, using buffered audio.
    if not spec:
        return None
    ids = [i for i, p in enumerate(marks) if p and p[1] < limits[i] - 2]
    if len(ids) != 2:
        return None
    widths = [marks[i][1] - marks[i][0] for i in ids]
    if min(widths) < 15 or abs(widths[0] - widths[1]) > 1.5:
        return None
    clips = tuple(detail(spec[i])[round(marks[i][0] * 8) : round(marks[i][1] * 8)] for i in ids)
    pair = Motif(tuple(marks[i][0] for i in ids), clips)
    for i, p in enumerate(marks):
        if not p or locked[i] or i in ids or p[1] - p[0] < min(widths) * 0.65:
            continue
        n = limits[i]
        end = min(int(group[i]["duration"]), int(p[0] + max(widths)) + 5)
        if end <= n:
            continue
        extra = spectrum(read((group[i]["path"], n, end)))
        spec[i] = np.concatenate((spec[i], extra))
        limits[i] = end
        sequences = [detail(s) for s in spec]
        hit = pair.locate(sequences[i], allow_edits=False)
        if hit and abs(hit[0] - p[0]) <= 1.5 and hit[1] > p[1]:
            trial = marks.copy()
            trial[i] = hit
            motif = build(sequences, trial)
            if motif:
                marks[i] = hit
                return motif
    return None


def search(ep, motif, recovery):
    limit = min(600, int(ep["duration"] / 4))
    a, b = motif.window(limit)

    def block(l, r):
        return read((ep["path"], l, r))

    if b - a < 10:
        a, b = 0, limit
    audio = block(a, b)
    spec = spectrum(audio)
    p = prelude(spec, motif.locate(detail(spec)), motif.prelude)
    if p:
        return [v + a for v in p], b - a
    if a or b < limit:
        # Retain the already decoded region on a late / early opening.
        chunks = ([block(0, a)] if a else []) + [audio] + ([block(b, limit)] if b < limit else [])
        audio = np.concatenate(chunks)
        spec = spectrum(audio)
        p = prelude(spec, motif.locate(detail(spec)), motif.prelude)
        if p:
            return p, limit
    buffered = [audio]
    hit, scanned = late_opening(ep, motif, spec, buffered=buffered)
    if not hit and len(recovery.audio) < 3:
        recovery.audio[ep["episode"]] = audio if len(buffered) == 1 else np.concatenate(buffered)
    return hit, scanned


async def named(ep):
    chapters, _ = await timing.embedded(SimpleNamespace(file_path=ep["path"], duration=ep["duration"]))
    p = timing.chapter(chapters, ep["duration"], "intro")
    return [p.start, p.end] if p else None


def cache_key(group, revision):
    sources = []
    for e in group:
        path = Path(e["path"])
        stat = path.stat()
        sources.append((
            e["season"],
            e["episode"],
            str(path),
            e["duration"],
            stat.st_size,
            stat.st_mtime_ns,
        ))
    return hashlib.sha256(json.dumps([revision, sources]).encode()).hexdigest()


def save_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
    Path(f.name).replace(path)


class Detector:
    def __init__(self, cache, vendor=None):
        predictor = Predictor(vendor)
        self.cache = Path(cache)
        self.cache.mkdir(exist_ok=True, parents=True)
        self.explicit = set()
        self.base = load_model(predictor, Path(__file__).with_name("hybrid.npz"))
        self.short = load_model(predictor, Path(__file__).with_name("short.npz"))
        self.revision = hashlib.sha256(
            b"season-v8"
            + Path(__file__).with_name("hybrid.npz").read_bytes()
            + Path(__file__).with_name("short.npz").read_bytes()
        ).hexdigest()

    async def pilots(self, group):
        key = cache_key(group, self.revision)
        template_path = self.cache / (key + ".npz")
        marker_path = self.cache / (key + ".json")
        if marker_path.exists():
            markers, has_motif, locked = json.loads(marker_path.read_text())
            self.explicit.update(x["episode"] for x, v in zip(group, locked, strict=True) if v)
            theme = Motif.load(template_path, key) if template_path.exists() else None
            if theme:
                self.recovery.themes.append(theme)
            if not has_motif or theme:
                return markers, theme if has_motif else None, [0] * 4
        markers, limits, locked, spec, pcm = await detect(group, self.base)
        markers, motif = learn(spec, markers, self.short, locked)
        if not motif:
            motif = rescue_template(group, spec, markers, limits, locked)
        if motif:
            for i, p in enumerate(markers):
                if not p:
                    markers[i], limits[i] = late_opening(group[i], motif, spec[i])
                elif not locked[i] and p[1] >= limits[i] - 2:
                    hit, n = complete(group[i], motif, p, limits[i])
                    markers[i] = hit or p
                    limits[i] += n
        if not motif and spec:
            for e, p, a in zip(group, markers, spec, strict=True):
                if not p and len(a) >= 1200 and len(self.unmatched) < 4:
                    self.unmatched[e["episode"]] = a
        extend_ident(group, markers, locked, spec, limits)
        self.recovery.remember(group, markers, pcm)
        if theme := motif or common_theme(spec, markers):
            theme.save(template_path, key)
            self.recovery.themes.append(theme)
        self.explicit.update(x["episode"] for x, v in zip(group, locked, strict=True) if v)
        save_json(marker_path, [markers, motif is not None, locked])
        return markers, motif, limits

    def cached_search(self, item, motif):
        digest = hashlib.sha256(repr((motif.offsets, motif.lead, motif.prelude)).encode())
        for clip in motif.clips:
            digest.update(clip.tobytes())
        target = self.cache / (cache_key([item], self.revision + digest.hexdigest()) + ".hit")
        if target.exists():
            return json.loads(target.read_text()), 0
        marker, n = search(item, motif, self.recovery)
        save_json(target, marker)
        return marker, n

    async def season(self, episodes):
        self.explicit = set()
        self.unmatched = {}
        self.recovery = Recovery()
        if len({x["season"] for x in episodes}) != 1 or not episodes[0]["season"]:
            raise ValueError("expected one season")
        if len({x["episode"] for x in episodes}) != len(episodes):
            raise ValueError("duplicate episode")
        episodes = sorted(episodes, key=lambda e: e["episode"])
        target = self.cache / (cache_key(episodes, self.revision) + ".season")
        if target.exists():
            cached = json.loads(target.read_text())
            self.video = {"season_cache": len(cached)}
            return {int(i): (p, source, 0) for i, (p, source) in cached.items()}
        verifier = Verification(self.cache)
        try:
            result = await self.analyze(episodes, verifier)
            if (
                not any(r[0] for r in result.values())
                and len(episodes) >= 4
                and any(r[1] == "pilot" for r in result.values())
            ):
                self.keyframes(episodes, verifier, result)
            if sum(bool(r[0]) for r in result.values()) >= 3:
                for e in episodes:
                    i = e["episode"]
                    p, source, _ = result[i]
                    if (
                        p
                        and i not in self.explicit
                        and i not in verifier.jobs
                        and source not in ("chapter", "keyframes")
                    ):
                        verifier.queue(e, p, cache_key([e], self.revision))
            result = verifier.finish(result)
            self.recovery.rescue(episodes, result)
            if any(not v[0] for v in result.values()):
                recover(
                    episodes,
                    result,
                    verifier,
                    {e["episode"]: cache_key([e], self.revision) for e in episodes},
                )
            if "unavailable" not in verifier.stats:
                save_json(target, {i: (p, source) for i, (p, source, _) in result.items()})
            return result
        finally:
            verifier.pool.shutdown(wait=True, cancel_futures=True)
            self.video = verifier.stats

    async def analyze(self, episodes, verifier):
        # A series premiere may have a unique opening.
        ordered = sorted(episodes, key=lambda e: (e["episode"] == 1, e["episode"]))
        result = {}
        pending = []
        if len(ordered) < 4:
            return {e["episode"]: (await named(e), "chapters only", 0) for e in ordered}
        marks, motif, seconds = await self.pilots(ordered[:4])
        for e, p, n in zip(ordered[:4], marks, seconds, strict=True):
            result[e["episode"]] = (p, "pilot", n)
        first_motif = motif
        if sum(bool(p) for p in marks) >= 3:
            for e, p in zip(ordered[:4], marks, strict=True):
                if p and e["episode"] not in self.explicit:
                    verifier.queue(e, p, cache_key([e], self.revision))
        index = 4
        while index < len(ordered):
            batch = ordered[index : index + 4]
            index += len(batch)
            if motif is None and any(marks) and len(batch) == 4:
                # The pilots disagree, or all their markers came from chapters.
                # Preserve the full detector even when only some have chapters.
                marks, motif, seconds = await self.pilots(batch)
                for e, p, n in zip(batch, marks, seconds, strict=True):
                    result[e["episode"]] = (p, "fallback", n)
                pending = []
                continue
            await self.match_batch(batch, motif, result, pending)
            if len(pending) >= (4 if motif or any(marks) else 8):
                group = pending[:4] if motif else pending[-4:]
                unresolved = pending[4:] if motif else pending[:-4]
                marks, replacement, seconds = await self.pilots(group)
                motif = replacement or motif
                for item, p, n in zip(group, marks, seconds, strict=True):
                    i = item["episode"]
                    result[i] = (p, "retry", result[i][2] + n)
                pending = []
                if motif:
                    for e in unresolved:
                        i = e["episode"]
                        p, n = self.cached_search(e, motif)
                        result[i] = (
                            p,
                            "signature" if p else "unconfirmed",
                            result[i][2] + n,
                        )
                        if not p:
                            pending.append(e)
        if motif and not first_motif:
            self.revisit(ordered, motif, result)
        return result

    def keyframes(self, episodes, verifier, result):
        def indexed(e):
            return scan(e, self.cache / (cache_key([e], self.revision) + ".frames"))

        ordered = episodes[1:5] if len(episodes) > 4 else episodes
        with ThreadPoolExecutor(3) as pool:
            groups = list(pool.map(indexed, ordered))
            if None in groups:
                verifier.stats["unavailable"] = 1
            elif any(vote(groups)):
                rest = [e for e in episodes if e not in ordered]
                more = list(pool.map(indexed, rest))
                if None in more:
                    verifier.stats["unavailable"] = 1
                hits = vote(groups + [v or [] for v in more], seeds=len(groups))
                for e, p in zip(ordered + rest, hits, strict=True):
                    if p:
                        i = e["episode"]
                        result[i] = (p, "keyframes", result[i][2])

    async def match_batch(self, batch, motif, result, pending):
        explicit = await asyncio.gather(*(named(e) for e in batch))
        missing = []
        for e, p in zip(batch, explicit, strict=True):
            if p:
                result[e["episode"]] = (p, "chapter", 0)
            else:
                missing.append(e)
        if motif and missing:
            with ThreadPoolExecutor(3) as pool:
                jobs = [pool.submit(self.cached_search, e, motif) for e in missing]
                for e, job in zip(missing, jobs, strict=True):
                    p, n = job.result()
                    result[e["episode"]] = (
                        p,
                        "signature" if p else "unconfirmed",
                        n,
                    )
                    if not p:
                        pending.append(e)
        else:
            for e in missing:
                result[e["episode"]] = (None, "deferred", 0)
                pending.append(e)

    def revisit(self, ordered, motif, result):
        # A later group can supply the template that the pilots lacked.
        for e in ordered[:4]:
            i = e["episode"]
            p, _, n = result[i]
            if i in self.explicit or (p and p[1] < n - 2):
                continue
            if p:
                hit, extra = complete(e, motif, p, n)
            elif i in self.unmatched:
                spec = self.unmatched[i]
                hit = prelude(spec, motif.locate(detail(spec)), motif.prelude)
                extra = 0
                if not hit:
                    hit, stop = late_opening(e, motif, spec)
                    extra = stop - len(spec) // 2
            else:
                hit, extra = self.cached_search(e, motif)
            if hit:
                result[i] = (hit, "recovered", n + extra)
            else:
                result[i] = (p, result[i][1], n + extra)


def extend_ident(group, markers, locked, spec, limits):
    # A long opening chapter can omit a recurring studio ident at time zero.
    early = [i for i, p in enumerate(markers) if locked[i] and 0 <= p[0] <= 10 and p[1] - p[0] >= 45]
    if len(early) >= 3 and any(markers[i][0] > 0 for i in early):
        width = max(4, int(np.ceil(max(markers[i][0] for i in early))))
        if spec:
            clips = [spec[i][: 2 * width] for i in early]
        else:
            with ThreadPoolExecutor(3) as pool:
                clips = [spectrum(a) for a in pool.map(read, [(group[i]["path"], 0, width) for i in early])]
            for i in early:
                limits[i] = width
        for i, confirmed in zip(early, prefix_matches(clips), strict=True):
            if confirmed:
                markers[i] = [0.0, markers[i][1]]
