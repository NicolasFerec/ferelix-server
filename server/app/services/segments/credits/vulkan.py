"""Use NVIDIA's headless EGL entry point when a container omits GLX."""

import ctypes
import json
import os
import sys
import tempfile
from pathlib import Path

MANIFESTS = (Path("/etc/vulkan/icd.d/nvidia_icd.json"), Path("/usr/share/vulkan/icd.d/nvidia_icd.json"))


def configure_headless() -> None:
    # Called inside the disposable credits worker before wgpu loads Vulkan.
    if sys.platform != "linux" or any(
        k in os.environ for k in ("VK_DRIVER_FILES", "VK_ICD_FILENAMES", "VK_ADD_DRIVER_FILES")
    ):
        return
    try:
        ctypes.CDLL("libGLX_nvidia.so.0")
        return
    except OSError:
        pass
    for manifest in MANIFESTS:
        try:
            data = json.loads(manifest.read_text())
            if data["ICD"]["library_path"] != "libGLX_nvidia.so.0":
                continue
            ctypes.CDLL("libEGL_nvidia.so.0")
            data["ICD"]["library_path"] = "libEGL_nvidia.so.0"
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as copy:
                json.dump(data, copy)
            os.environ["VK_DRIVER_FILES"] = copy.name
            return
        except OSError, ValueError, KeyError, TypeError:
            continue
