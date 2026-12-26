"""Batch both RGB classifiers. The optional WGPU path keeps model weights resident."""

import os
import sys
from array import array
from itertools import chain
from math import isfinite
from pathlib import Path

from ..vulkan import Device, Kernel
from .detector import features, probability


def cpu_scores(times, vectors, model):
    return (
        [probability(row, model["temporal"]) for row in features(times, vectors)],
        [probability(row, model["frame"]) for row in vectors],
    )


def pack(net, n):
    if (
        len(net["mean"]) != n
        or len(net["scale"]) != n
        or len(net["weights"]) != 16
        or len(net["bias"]) != 16
        or len(net["output"]) != 16
        or any(len(row) != n for row in net["weights"])
        or any(v <= 0 for v in net["scale"])
    ):
        raise ValueError("Expected 16 hidden units and matching RGB features")
    return [
        *net["mean"],
        *net["scale"],
        *chain.from_iterable(net["weights"]),
        *net["bias"],
        *net["output"],
        net["offset"],
    ]


class GPU:
    def __init__(self, model, vendor="gpu", shared=None):
        self.model = model
        self.n = model["n"]
        weights = array("f", pack(model["temporal"], 2 * self.n) + pack(model["frame"], self.n))
        self.context = shared.context if shared else Device(vendor)
        self.name = self.context.name
        source = Path(__file__).with_name("scores.wgsl").read_text().replace("FEATURE_COUNT", str(self.n))
        self.kernel = Kernel(self.context, source, weights)

    def scores(self, times, vectors):
        if not times:
            if vectors:
                raise ValueError("Unmatched input")
            return [], []
        if any(len(x) != self.n for x in vectors):
            raise ValueError("Invalid feature vector")
        data = array("f", chain.from_iterable(features(times, vectors)))
        y = self.kernel.run(data, 2 * len(times), (len(times),)).tolist()
        if not all(isfinite(x) and 0 <= x <= 1 for x in y):
            raise ArithmeticError("Invalid GPU prediction")
        return y[::2], y[1::2]


def classify(times, vectors, model, backend="cpu"):
    if isinstance(backend, Predictor):
        if backend.model is not model:
            raise ValueError("Predictor loaded with another model")
        return backend.scores(times, vectors)
    engine = Predictor(model, backend)
    result = engine.scores(times, vectors)
    if engine.accelerator:
        print(f"Vulkan inference on {engine.accelerator.name}", file=sys.stderr)
    return result


class Predictor:
    """Reusable per-worker classifier. Keep both sets of weights on one device."""

    def __init__(self, model, backend, *, shared=None):
        self.backend = backend
        self._specialist = None
        self.model = model
        self.visual = model.get("visual")
        if self.visual and not 0 <= model["audio_weight"] <= 1:
            raise ValueError("Invalid audio weight")
        self.accelerator = None
        self.other = None
        if backend == "cpu":
            return
        vendor = os.getenv("FERELIX_ANALYSIS_VENDOR", "gpu") if backend == "auto" else backend
        try:
            self.accelerator = GPU(model, vendor, shared=shared)
            if self.visual:
                self.other = GPU(self.visual, vendor, shared=self.accelerator)
        except Exception as exc:
            if backend != "auto":
                raise
            print(f"GPU unavailable ({exc}), using CPU", file=sys.stderr)
            self.accelerator = self.other = None
        self.auto = backend == "auto"

    def specialist(self):
        """Share the adapter and upload optional illustrated weights only once."""
        if "illustrated" not in self.model:
            return self
        if self._specialist is None:
            self._specialist = Predictor(
                self.model["illustrated"],
                self.backend if self.accelerator else "cpu",
                shared=self.accelerator,
            )
        return self._specialist

    def scores(self, times, vectors):
        def run(net, gpu, v):
            if gpu is None:
                return cpu_scores(times, v, net)
            return gpu.scores(times, v)

        try:
            if self.visual and vectors and all(len(row) == self.visual["n"] for row in vectors):
                return run(self.visual, self.other, vectors)
            a = run(self.model, self.accelerator, vectors)
            if not self.visual:
                return a
            b = run(self.visual, self.other, [row[: self.visual["n"]] for row in vectors])
            w = self.model["audio_weight"]
            return tuple([w * u + (1 - w) * v for u, v in zip(x, y, strict=True)] for x, y in zip(a, b, strict=True))
        except Exception as exc:
            if not self.accelerator or not self.auto:
                raise
            print(f"GPU inference failed ({exc}), using CPU", file=sys.stderr)
            self.accelerator = self.other = None
            return self.scores(times, vectors)
