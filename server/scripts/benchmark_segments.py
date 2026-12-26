"""Offline evaluation on independently annotated files. Never touches the catalogue."""

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path
from time import perf_counter
from typing import TypedDict

from app.models import MediaFile
from app.models.segments import Analysis
from app.services.segments import engine
from app.services.transcoding.hardware import HardwareDevice
from scripts.v9 import detector as queue
from scripts.v9 import video


class Proposal(TypedDict):
    bounds: list[int]
    inside_ms: int
    outside_ms: int
    unsafe: bool
    correct: bool


def score(expected, observed):
    # A true positive must lie inside one contiguous annotated interval.
    # A marker that bridges a scene is unsafe even if its endpoints look correct.
    unmatched = {tuple(pair) for pair in expected}
    offsets = []
    proposals: list[Proposal] = []
    fragments = 0
    matched = set()
    for start, end in observed:
        if start >= end:
            raise ValueError("Invalid prediction")
        inside = sum(max(0, min(b, end) - max(a, start)) for a, b in expected)
        reference = next(((a, b) for a, b in expected if a <= start < end <= b), None)
        accepted = False
        if reference is not None:
            a, b = reference
            fragments += int(reference in matched)
            matched.add(reference)
            if reference in unmatched and end - start >= (b - a) * 0.8:
                unmatched.remove(reference)
                offsets.append([start - a, b - end])
                accepted = True
        proposals.append({
            "bounds": [start, end],
            "inside_ms": inside,
            "outside_ms": end - start - inside,
            "unsafe": reference is None,
            "correct": accepted,
        })
    # Count covered seconds once even for overlapping external proposals.
    covered = 0
    last = 0
    for start, end in sorted(observed):
        start = max(last, start)
        covered += sum(max(0, min(b, end) - max(a, start)) for a, b in expected)
        last = max(last, end)
    return {
        "expected": len(expected),
        "predicted": len(observed),
        "correct": len(offsets),
        "unsafe": sum(p["unsafe"] for p in proposals),
        "fragments": fragments,
        "reference_ms": sum(b - a for a, b in expected),
        "covered_ms": covered,
        "outside_ms": sum(p["outside_ms"] for p in proposals),
        "inside_ms": sum(p["inside_ms"] for p in proposals),
        "proposals": proposals,
        "offsets_ms": offsets,
    }


def summary(results):
    totals = {
        key: sum(r[key] for r in results)
        for key in [
            "expected",
            "predicted",
            "correct",
            "unsafe",
            "fragments",
            "reference_ms",
            "covered_ms",
            "inside_ms",
            "outside_ms",
        ]
    }
    proposed = totals["inside_ms"] + totals["outside_ms"]
    totals["duration_precision"] = totals["inside_ms"] / proposed if proposed else None
    totals["duration_coverage"] = totals["covered_ms"] / totals["reference_ms"] if totals["reference_ms"] else None
    for key, denominator in [("precision", "predicted"), ("coverage", "expected")]:
        n = totals[denominator]
        totals[key] = totals["correct"] / n if n else None
    return totals


async def native_rows(entries, device):
    groups = defaultdict(list)
    rows = []
    for number, entry in enumerate(entries):
        group = entry.get("season") or ""
        groups[group, None if group else number].append(number)
        rows.append((entry, Analysis(segments=[]), Analysis(segments=[]), 0.0, 0.0, device))
    for (season, _), indices in groups.items():
        indices.sort(key=lambda i: entries[i].get("episode", 0))
        files = [MediaFile(id=i, file_path=entries[i]["path"], duration=entries[i]["duration"]) for i in indices]
        episodes = {i: entries[i].get("episode", i) for i in indices}
        if season:
            start = perf_counter()
            openings = await engine.analyze(files, "intro", season, device, episodes)
            per_episode = (perf_counter() - start) / len(files)
        start = perf_counter()
        endings = await engine.analyze(files, "credits", season, device, episodes)
        elapsed = (perf_counter() - start) / len(files)
        for file in files:
            i = file.id
            entry, intro, end, _, _, _ = rows[i]
            if season:
                if openings[i].error:
                    raise RuntimeError(f"Entry {i} intro: {openings[i].error}")
                intro.segments = [part.model_dump() for part in openings[i].segments]
            result = endings[i]
            if result.error:
                raise RuntimeError(f"Entry {i} credits: {result.error}")
            end.segments = [part.model_dump() for part in result.segments]
            rows[i] = (entry, intro, end, per_episode if season else 0.0, elapsed, device)
    return rows


async def v9_rows(entries, device, calibrate):
    rows = []
    groups = defaultdict(list)
    endings = defaultdict(list)
    sources = {}
    for number, entry in enumerate(entries):
        start = perf_counter()
        path = entry["path"]
        duration = entry["duration"]
        season = entry.get("season")
        episode = entry.get("episode", 0)
        row = Analysis(file_id=number, episode=episode, segments=[])
        if season:
            refs = [r for r in groups[season] if r.episode != episode]
            refs.sort(key=lambda r: (r.episode not in (2, 3, 4), abs(r.episode - episode)))
            sources[number] = MediaFile(file_path=path, duration=duration)
            references = refs[:12]
            intro_device = device
            if calibrate and len(references) >= 2:
                intro_device = await video.choose(path, max(0, duration - 60), device, entry["codec"], entry["height"])
            await queue.intro(row, sources[number], references, sources, intro_device)
            groups[season].append(row)
        intro_seconds = perf_counter() - start
        decoder = device
        tail: list[video.Preview] = []
        regions = await video.plan(path, duration, not season, tail)
        if calibrate:
            decoder = None
            if regions or season:
                decoder = await video.choose(path, max(0, duration - 60), device, entry["codec"], entry["height"])
        try:
            parts = await video.credits(path, duration, not season, decoder, regions=regions)
        except RuntimeError, TimeoutError:
            if not calibrate or not decoder:
                raise
            decoder = None
            parts = await video.credits(path, duration, not season, regions=regions)
        end = Analysis(
            file_id=number,
            episode=episode,
            season=season or "",
            kind="credits",
            segments=[p.model_dump() for p in parts],
        )
        if season:
            peers = [r for r in endings[season] if r.episode != episode and r.fingerprint]
            peers.sort(key=lambda r: (r.episode not in (2, 3, 4), abs(r.episode - episode)))
            await queue.fallback(end, sources[number], peers[:12], sources, decoder, tail)
            endings[season].append(end)
        rows.append((entry, row, end, intro_seconds, perf_counter() - start - intro_seconds, decoder))
    return rows


async def evaluate(entries, device, *, calibrate=False, legacy=False):
    rows = await v9_rows(entries, device, calibrate) if legacy else await native_rows(entries, device)
    metrics = defaultdict(list)
    details = []
    for entry, row, end, t1, t2, decoder in rows:
        record = {"path": entry["path"], "intro_s": t1, "credits_s": t2, "decoder": decoder.id if decoder else "cpu"}
        for kind, items in [("intro", row.segments), ("credits", end.segments)]:
            if kind not in entry:
                continue
            expected = [tuple(pair) for pair in entry[kind]]
            for subset in ["all", "automatic"]:
                observed = [(s["start_ms"], s["end_ms"]) for s in items if subset == "all" or s["automatic"]]
                key = f"{kind}_{subset}"
                result = score(expected, observed)
                record[key] = result | {"bounds": observed}
                metrics[key].append(result)
            for reference in ("plex", "intro_skipper"):
                if kind in entry.get(reference, {}):
                    metrics[f"{kind}_{reference}"].append(score(expected, entry[reference][kind]))
        details.append(record)
    return {"metrics": {k: summary(v) for k, v in metrics.items()}, "files": details}


def parity(reference, report):
    """Compare every ordered interval, including verified absences, without scoring tolerance."""

    def index(data):
        result = {}
        for record in data["files"]:
            for kind in ("intro", "credits"):
                if (field := f"{kind}_all") not in record:
                    continue
                key = record["path"], kind
                if key in result:
                    raise ValueError(f"Duplicate measurement: {key}")
                result[key] = [list(pair) for pair in record[field]["bounds"]]
        return result

    expected, actual = index(reference), index(report)
    if not expected:
        raise ValueError("Empty reference report")
    keys = expected.keys() | actual.keys()
    differences = [
        {"path": key[0], "kind": key[1], "expected": expected.get(key), "actual": actual.get(key)}
        for key in sorted(keys)
        if expected.get(key) != actual.get(key)
    ]
    return {"compared": len(keys), "identical": len(keys) - len(differences), "differences": differences}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--reference", type=Path, help="Require exact bounds from a previous benchmark JSON report")
    parser.add_argument("--gpu", choices=["vaapi", "nvidia", "amf", "qsv"])
    parser.add_argument("--v9", action="store_true", help="Run the archived Python detector")
    parser.add_argument("--calibrate", action="store_true", help="Include CPU/GPU selection and fallback")
    parser.add_argument("--path", help="DRM render node")
    parser.add_argument("--index", type=int, default=0)
    args = parser.parse_args()
    if args.calibrate and not (args.gpu and args.v9):
        parser.error("--calibrate requires --v9 --gpu")
    device = HardwareDevice(args.gpu, args.gpu, args.gpu, path=args.path, index=args.index) if args.gpu else None
    entries = json.loads(args.manifest.read_text())
    start = perf_counter()
    report = asyncio.run(evaluate(entries, device, calibrate=args.calibrate, legacy=args.v9))
    report["elapsed_s"] = perf_counter() - start
    if sys.platform == "linux":
        import resource

        child = resource.getrusage(resource.RUSAGE_CHILDREN)
        report["max_child_rss_kib"] = child.ru_maxrss
        report["child_disk_input_bytes"] = child.ru_inblock * 512
        report["process_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if args.reference:
        report["parity"] = parity(json.loads(args.reference.read_text()), report)
    print(json.dumps(report, indent=2))
    if args.reference and report["parity"]["differences"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
