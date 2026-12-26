"""Production detectors. Compare openings by season and classify endings independently."""

import asyncio
import json
import logging
import math
import os
import signal
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from app.models import MediaFile
from app.models.segments import MediaSegment
from app.services.scan_workers import BACKGROUND_PREFIX
from app.services.transcoding.hardware import HardwareDevice

from .extract import ffmpeg
from .skipper14.engine import Result
from .skipper14.engine import analyze as analyze_openings

__all__ = ["Result", "analyze", "chromaprint_available"]


async def chromaprint_available() -> bool:
    try:
        return b"fp_format" in await ffmpeg(["-h", "muxer=chromaprint"])
    except OSError, RuntimeError, TimeoutError:
        return False


async def _worker(
    module: str, device: HardwareDevice | None, *args: str, payload: bytes | None = None, timeout: int = 600
):
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1", TMPDIR=tmp, TEMP=tmp, TMP=tmp)
        env["FERELIX_INTRO_CUDA"] = "1" if device and device.type == "nvidia" else "0"
        env.pop("FERELIX_ANALYSIS_VENDOR", None)
        env.pop("FERELIX_ANALYSIS_RENDER_NODE", None)
        if device:
            vendors = {"nvidia": "nvidia", "amf": "amd", "qsv": "intel"}
            env["FERELIX_ANALYSIS_VENDOR"] = vendors.get(device.type, "gpu")
            if device.type == "vaapi" and device.path:
                env["FERELIX_ANALYSIS_RENDER_NODE"] = device.path
        if device and device.type == "nvidia" and device.index is not None:
            env["CUDA_VISIBLE_DEVICES"] = str(device.index)
        proc = await asyncio.create_subprocess_exec(
            *BACKGROUND_PREFIX,
            sys.executable,
            "-m",
            f"app.services.segments.{module}.worker",
            *args,
            stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
            cwd=Path(__file__).parents[3],
            env=env,
            start_new_session=os.name == "posix",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(timeout):
                output, _ = await proc.communicate(payload)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        killer = await asyncio.create_subprocess_exec("taskkill", "/F", "/T", "/PID", str(proc.pid))
                        await killer.wait()
                await proc.communicate()
        if proc.returncode:
            raise RuntimeError("Segment analysis failed")
        return json.loads(output)


async def _ending(file: MediaFile, film: bool, device: HardwareDevice | None) -> Result:
    duration = file.duration
    if not duration or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid duration")
    intervals = await _worker(
        "credits",
        device,
        str(await asyncio.to_thread(Path(file.file_path).resolve)),
        str(duration),
        "film" if film else "episode",
        device.type if device else "cpu",
    )
    segments = []
    previous = 0
    for start, end in intervals:
        a, b = round(start * 1000), round(end * 1000)
        if not previous <= a < b <= round(duration * 1000):
            raise ValueError("Invalid interval")
        segments.append(MediaSegment(kind="credits", start_ms=a, end_ms=b, automatic=True))
        previous = b
    return Result(segments)


def _manifest(files, season, numbers, device=None):
    decoders = device.decoders if device and device.type == "nvidia" else set()
    return json.dumps([
        {
            "path": str(Path(f.file_path).absolute()),
            "duration": f.duration,
            "season": season,
            "episode": n,
            "cuda_decode": not decoders or not f.codec or f.codec.lower() in decoders,
        }
        for f, n in zip(files, numbers, strict=True)
    ]).encode()


async def _openings(files, season, device, episodes):
    numbers = [episodes.get(f.id) for f in files] if episodes else []
    if (
        not season
        or len(numbers) < 4
        or None in numbers
        or len(set(numbers)) != len(files)
        or any(not f.duration or not math.isfinite(f.duration) or f.duration < 60 for f in files)
    ):
        return await analyze_openings(files, "intro", season, None, episodes)

    payload = await asyncio.to_thread(_manifest, files, season, numbers, device)
    for target in [device, None] if device else [None]:
        try:
            markers = await _worker("openings", target, payload=payload, timeout=max(600, len(files) * 90))
            results = {}
            for file, marker in zip(files, markers, strict=True):
                segments = []
                if marker is not None:
                    start, end = marker
                    a, b = round(start * 1000), round(end * 1000)
                    if not 0 <= a < b <= round(file.duration * 1000):
                        raise ValueError("Invalid opening interval")
                    segments.append(MediaSegment(kind="intro", start_ms=a, end_ms=b, automatic=True))
                results[file.id] = Result(segments)
            return results
        except (ValueError, RuntimeError, OSError, TimeoutError, OverflowError, TypeError) as exc:
            logging.getLogger(__name__).warning(
                "Opening worker failed (%s), retrying with %s", type(exc).__name__, "CPU" if target else "Chromaprint"
            )
    return await analyze_openings(files, "intro", season, None, episodes)


async def analyze(
    files: list[MediaFile],
    kind: str,
    season: str,
    device: HardwareDevice | None,
    episodes: dict[int, int] | None = None,
) -> dict[int, Result]:
    if kind == "intro":
        results = await _openings(files, season, device, episodes)
        for result in results.values():
            for segment in result.segments:
                segment.automatic = True
        return results
    if not files or kind != "credits":
        raise ValueError("Invalid group")
    results = {}
    for file in files:
        try:
            results[file.id] = await _ending(file, not season, device)
        except (ValueError, RuntimeError, OSError, TimeoutError, OverflowError, TypeError) as exc:
            results[file.id] = Result([], f"Credits analysis failed ({type(exc).__name__})")
    return results
