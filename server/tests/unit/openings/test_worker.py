import json
import os
import shutil
import wave
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from app.models import MediaFile
from app.models.segments import AnalysisConfig
from app.services.segments import engine, queue
from app.services.segments.credits import vulkan
from app.services.transcoding.hardware import HardwareDevice


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg")
async def test_real_cpu_worker(tmp_path, monkeypatch):
    if not await engine.chromaprint_available():
        pytest.skip("FFmpeg lacks Chromaprint")
    rng = np.random.default_rng(42)
    # A sequence of changing frequencies inserted at different offsets.
    phase = np.repeat(rng.uniform(100, 2400, 100), 1600)
    theme = np.sin(np.cumsum(phase * (2 * np.pi / 8000))) * 12000
    files = []
    for i in range(4):
        path = tmp_path / f"clip {i}.wav"
        samples = rng.normal(0, 500, 160 * 8000)
        start = (5 + i * 3) * 8000
        samples[start : start + len(theme)] = theme
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(samples.astype("<i2").tobytes())
        files.append(MediaFile(id=i, file_path=str(path), duration=160))
    fallback = AsyncMock(side_effect=AssertionError("unexpected classic fallback"))
    monkeypatch.setattr(engine, "analyze_openings", fallback)
    results = await engine.analyze(files, "intro", "s1", None, {i: i + 1 for i in range(4)})
    for i, result in results.items():
        (marker,) = result.segments
        assert marker.automatic and marker.kind == "intro"
        assert abs(marker.start_ms - (5 + i * 3) * 1000) < 3000
        assert abs(marker.end_ms - (25 + i * 3) * 1000) < 3000


async def test_empty_predictions_are_final_but_broken_workers_fall_back(monkeypatch):
    files = [MediaFile(id=i, file_path=str(i), duration=600) for i in range(4)]
    fallback = AsyncMock(return_value={})
    worker = AsyncMock(side_effect=[[None] * 4, [[1, 601]] * 4, RuntimeError()])
    monkeypatch.setattr(engine, "analyze_openings", fallback)
    monkeypatch.setattr(engine, "_worker", worker)
    args = (files, "intro", "season", None, {i: i + 1 for i in range(4)})
    results = await engine.analyze(*args)
    assert len(results) == 4 and all(not r.segments for r in results.values())
    fallback.assert_not_called()
    await engine.analyze(*args)
    await engine.analyze(*args)
    assert fallback.await_count == 2


def test_headless_icd_is_private_and_respects_user_overrides(tmp_path, monkeypatch):
    manifest = tmp_path / "driver.json"
    original = json.dumps({"ICD": {"library_path": "libGLX_nvidia.so.0", "api_version": "1.3.0"}})
    manifest.write_text(original)
    monkeypatch.setattr(vulkan, "MANIFESTS", [manifest])
    monkeypatch.setattr(vulkan.sys, "platform", "linux")
    monkeypatch.setattr(vulkan.tempfile, "tempdir", str(tmp_path))
    load = Mock(side_effect=[OSError(), object()])
    monkeypatch.setattr(vulkan.ctypes, "CDLL", load)
    for k in ("VK_DRIVER_FILES", "VK_ADD_DRIVER_FILES", "VK_ICD_FILENAMES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VK_ICD_FILENAMES", "custom")
    vulkan.configure_headless()
    load.assert_not_called()
    monkeypatch.delenv("VK_ICD_FILENAMES")
    vulkan.configure_headless()
    copied = Path(os.environ.pop("VK_DRIVER_FILES"))
    assert json.loads(copied.read_text())["ICD"] == {"library_path": "libEGL_nvidia.so.0", "api_version": "1.3.0"}
    assert manifest.read_text() == original


def test_intros_respect_device_policy_and_reservations(monkeypatch):
    intel = HardwareDevice("qsv:0", "qsv", "Intel")
    nvidia = HardwareDevice("nvidia:0", "nvidia", "NVIDIA")
    scheduler = Mock(jobs=[], failed={}, readings={})
    scheduler.hardware.devices = [intel, nvidia]
    scheduler.hardware.selected_device = "auto"
    scheduler.policy.devices = {}
    monkeypatch.setattr(queue, "get_transcoder", lambda: Mock(scheduler=scheduler))
    assert queue.gpu(AnalysisConfig(), "credits") == intel
    assert queue.gpu(AnalysisConfig(), "intro") == nvidia
    assert queue.gpu(AnalysisConfig(acceleration="cpu"), "intro") is None
    monkeypatch.setattr(queue, "reserved", {nvidia.physical_id})
    assert queue.gpu(AnalysisConfig(), "intro") is None
