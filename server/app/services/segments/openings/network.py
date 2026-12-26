"""Cross-episode features and dense classifier. Four distinct episodes per input."""

import os
from importlib import import_module
from typing import Any

import numpy as np


def backend() -> Any:
    if os.getenv("FERELIX_INTRO_CUDA") == "1":
        try:
            cuda = import_module("cupy")
            if cuda.cuda.runtime.getDeviceCount():
                return cuda
        except ImportError, OSError, RuntimeError:
            pass
    return np


c = backend()


def norm(x):
    return x / c.sqrt((x * x).sum(-1, keepdims=True) + 1e-5)


def mean(x, w):
    z = c.pad(x, ((0, 0), (w, w), (0, 0)), mode="edge")
    z = c.cumsum(c.pad(z, ((0, 0), (1, 0), (0, 0))), axis=1)
    return (z[:, 2 * w + 1 :] - z[:, : -2 * w - 1]) / (2 * w + 1)


def features(A):
    x = c.asarray(A, dtype="f")
    _, t, _ = x.shape
    loud = x.mean(2, keepdims=True)
    u = x - loud
    d = x - mean(x, 4)
    z = norm(c.concatenate((d, (u - mean(u, 18)) * 0.65), axis=2))

    def ctx(w):
        a = c.pad(z, ((0, 0), (w, w), (0, 0)))
        return c.concatenate([a[:, k : k + t] for k in range(w * 2 + 1)], axis=2)

    a = ctx(4)
    idx = c.asarray([0, 0, 0, 1, 1, 2])
    jdx = c.asarray([1, 2, 3, 2, 3, 3])
    mat = a[idx] @ a[jdx].transpose(0, 2, 1) / 9
    # strongest alignment in each of the other three episodes
    i, j = [0, 0, 0, 1, 1, 2], [1, 2, 3, 2, 3, 3]
    q = [[] for _ in range(4)]
    for f, (b, e) in enumerate(zip(i, j)):
        q[b].append(mat[f].max(axis=1))
        q[e].append(mat[f].max(axis=0))
    r = c.stack([c.stack(v, axis=-1) for v in q])
    y = c.concatenate(
        [
            r.min(2, keepdims=True),
            r.mean(2, keepdims=True),
            r.max(2, keepdims=True),
            loud,
            c.abs(d).mean(2, keepdims=True),
            u.std(2, keepdims=True),
            u[:, :, 0:3].mean(2, keepdims=True),
            u[:, :, -3:].mean(2, keepdims=True),
        ],
        2,
    )
    return c.concatenate([y, mean(y, 3), mean(y, 10), mean(y, 25)], axis=2)


def predict(X, p):
    mu, sd, w, b, v, d = p
    out = 1 / (1 + c.exp(-(c.tanh((X - mu) / sd @ w + b) @ v + d)))
    return (out if c is np else c.asnumpy(out))[:, :, 0]
