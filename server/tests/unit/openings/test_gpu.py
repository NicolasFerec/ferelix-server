"""Numerical parity for both model families. Software Vulkan is allowed only in tests."""

import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from app.services.segments import vulkan
from app.services.segments.credits import inference
from app.services.segments.openings import hybrid, network


def test_unavailable_adapter_falls_back_once(monkeypatch):
    device = Mock(side_effect=RuntimeError("adapter unavailable"))
    monkeypatch.setattr(network, "Device", device)
    cpu = network.Predictor()
    auto = network.Predictor("nvidia")
    x = np.random.default_rng(42).normal(size=(4, 33, 16)).astype("f")
    for name in ("hybrid", "short"):
        path = Path(network.__file__).with_name(name + ".npz")
        actual, _ = hybrid.load_model(auto, path)
        expected, _ = hybrid.load_model(cpu, path)
        np.testing.assert_array_equal(actual(x), expected(x))
    device.assert_called_once_with("nvidia")


def test_vulkan_matches_cpu():
    wgpu = pytest.importorskip("wgpu")
    adapters = [a for a in wgpu.gpu.enumerate_adapters_sync() if a.info["backend_type"] == "Vulkan"]
    if not adapters:
        pytest.skip("No Vulkan driver")
    adapter = next((a for a in adapters if a.info["adapter_type"] != "CPU"), adapters[0])
    context = object.__new__(vulkan.Device)
    context.name = adapter.info["device"]
    context.device = adapter.request_device_sync()
    gpu = network.Predictor("gpu")
    gpu.context = context
    cpu = network.Predictor()
    rng = np.random.default_rng(44)
    for name in ("hybrid", "short"):
        path = Path(network.__file__).with_name(name + ".npz")
        actual, _ = hybrid.load_model(gpu, path)
        expected, _ = hybrid.load_model(cpu, path)
        for t in (31, 64, 361):
            x = rng.normal(10, 1, (4, t, 16)).astype("f")
            x[:, 5:20] = x[0, 5:20]
            np.testing.assert_allclose(actual(x), expected(x), atol=2e-5, rtol=0)
            assert gpu.vendor == "gpu", "unexpected CPU fallback"
            z = network.norm(rng.normal(size=(4, t, 32)).astype("f"))
            np.testing.assert_allclose(gpu.matches(z), network.cpu_matches(z), atol=1e-6, rtol=0)

    model = json.loads(Path(inference.__file__).with_name("illustrated.json").read_text())
    times = list(range(17))
    for net in (model, model["visual"], model["illustrated"]):
        vectors = rng.random((len(times), net["n"])).tolist()
        scores = inference.GPU(net, shared=Mock(context=context)).scores(times, vectors)
        np.testing.assert_allclose(scores, inference.cpu_scores(times, vectors, net), atol=2e-5, rtol=0)
