"""Cross-episode features and dense classifier. Four distinct episodes per input."""

import sys
from itertools import combinations
from pathlib import Path

import numpy as np

from ..vulkan import Device, Kernel

PAIRS = tuple(combinations(range(4), 2))


def cpu_matches(z):
    t = z.shape[1]
    padded = np.pad(z, ((0, 0), (4, 4), (0, 0)))
    a = np.concatenate([padded[:, k : k + t] for k in range(9)], axis=2)
    result = []
    for i, j in PAIRS:
        scores = a[i] @ a[j].T / 9
        result.append((scores.max(axis=1), scores.max(axis=0)))
    return result


def norm(x):
    return x / np.sqrt((x * x).sum(-1, keepdims=True) + 1e-5)


def mean(x, w):
    z = np.pad(x, ((0, 0), (w, w), (0, 0)), mode="edge")
    z = np.cumsum(np.pad(z, ((0, 0), (1, 0), (0, 0))), axis=1)
    return (z[:, 2 * w + 1 :] - z[:, : -2 * w - 1]) / (2 * w + 1)


def features(A, matches=cpu_matches):
    x = np.asarray(A, dtype="f")
    loud = x.mean(2, keepdims=True)
    u = x - loud
    d = x - mean(x, 4)
    z = norm(np.concatenate((d, (u - mean(u, 18)) * 0.65), axis=2))

    q = [[] for _ in range(4)]
    for (i, j), (left, right) in zip(PAIRS, matches(z), strict=True):
        q[i].append(left)
        q[j].append(right)
    r = np.stack([np.stack(v, axis=-1) for v in q])
    y = np.concatenate(
        [
            r.min(2, keepdims=True),
            r.mean(2, keepdims=True),
            r.max(2, keepdims=True),
            loud,
            np.abs(d).mean(2, keepdims=True),
            u.std(2, keepdims=True),
            u[:, :, 0:3].mean(2, keepdims=True),
            u[:, :, -3:].mean(2, keepdims=True),
        ],
        2,
    )
    return np.concatenate([y, mean(y, 3), mean(y, 10), mean(y, 25)], axis=2)


def predict(X, p):
    mu, sd, w, b, v, d = p
    out = 1 / (1 + np.exp(-(np.tanh((X - mu) / sd @ w + b) @ v + d)))
    return out[:, :, 0]


class Predictor:
    """Lazy device shared by the two opening classifiers within a season."""

    def __init__(self, vendor=None):
        self.vendor = vendor
        self.context = None
        self.alignment = None

    def matches(self, z):
        if self.alignment is None:
            self.alignment = Kernel(
                self.context, Path(__file__).with_name("align.wgsl").read_text(), np.asarray(PAIRS, dtype="u4")
            )
        t = z.shape[1]
        tiles = (t + 15) // 16
        data = np.pad(z, ((0, 0), (4, 4), (0, 0)))
        output = self.alignment.run(data, 12 * tiles * tiles * 16, (tiles, tiles, 6))
        values = np.frombuffer(output, "f").reshape(6, 2, tiles, tiles * 16).max(axis=2)[:, :, :t]
        if not np.isfinite(values).all() or np.max(np.abs(values)) > 1.001:
            raise ArithmeticError("Invalid GPU alignment")
        return values

    def classifier(self, weights):
        kernel = None

        def classify(a):
            nonlocal kernel
            if self.vendor:
                try:
                    if self.context is None:
                        self.context = Device(self.vendor)
                    if kernel is None:
                        params = np.concatenate([v.ravel() for v in weights]).astype("f")
                        kernel = Kernel(self.context, Path(__file__).with_name("scores.wgsl").read_text(), params)
                    x = np.ascontiguousarray(features(a, self.matches), dtype="f")
                    count = x.shape[0] * x.shape[1]
                    output = kernel.run(x, count, (count,))
                    y = np.frombuffer(output, "f").reshape(x.shape[:2])
                    if not np.all((y >= 0) & (y <= 1)):
                        raise ArithmeticError("Invalid GPU prediction")
                    return y
                except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - optional wgpu raises backend-specific exceptions
                    print(f"GPU inference failed ({exc}), using CPU", file=sys.stderr)
                    self.vendor = None
            return predict(features(a), weights)

        return classify
