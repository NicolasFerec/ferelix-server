"""Shared Vulkan device selection and compute dispatch for local media analysis."""

import ctypes
import json
import os
import sys
import tempfile
from pathlib import Path

MANIFESTS = (Path("/etc/vulkan/icd.d/nvidia_icd.json"), Path("/usr/share/vulkan/icd.d/nvidia_icd.json"))


def configure_headless() -> None:
    # Called inside the disposable analysis worker before wgpu loads Vulkan.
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


class Device:
    def __init__(self, vendor):
        import wgpu

        vendor_id = {"nvidia": 0x10DE, "amd": 0x1002, "intel": 0x8086, "gpu": None}[vendor]
        if vendor == "gpu" and (node := os.getenv("FERELIX_ANALYSIS_RENDER_NODE")):
            vendor_id = int((Path("/sys/class/drm") / Path(node).name / "device/vendor").read_text(), 16)
        adapter = next(
            (
                a
                for a in wgpu.gpu.enumerate_adapters_sync()
                if a.info["adapter_type"] in ("IntegratedGPU", "DiscreteGPU")
                and a.info["backend_type"] == "Vulkan"
                and (vendor_id is None or a.info["vendor_id"] == vendor_id)
            ),
            None,
        )
        if adapter is None:
            raise RuntimeError(f"No physical Vulkan adapter for {vendor}")

        self.name = adapter.info["device"]
        self.device = adapter.request_device_sync()


class Kernel:
    """One reusable WGSL pipeline with a resident parameter buffer."""

    def __init__(self, context, source, params):
        import wgpu

        self.device = d = context.device
        self.params = d.create_buffer_with_data(data=params, usage=wgpu.BufferUsage.STORAGE)
        self.pipeline = d.create_compute_pipeline(
            layout="auto", compute={"module": d.create_shader_module(code=source), "entry_point": "score"}
        )
        self.layout = self.pipeline.get_bind_group_layout(0)

    def run(self, data, count, groups):
        import wgpu

        d = self.device
        inputs = d.create_buffer_with_data(data=data, usage=wgpu.BufferUsage.STORAGE)
        try:
            outputs = d.create_buffer(size=4 * count, usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_SRC)
            try:
                group = d.create_bind_group(
                    layout=self.layout,
                    entries=[
                        {"binding": i, "resource": {"buffer": buf}}
                        for i, buf in enumerate((self.params, inputs, outputs))
                    ],
                )
                enc = d.create_command_encoder()
                op = enc.begin_compute_pass()
                op.set_pipeline(self.pipeline)
                op.set_bind_group(0, group)
                op.dispatch_workgroups(*groups)
                op.end()
                d.queue.submit([enc.finish()])
                return d.queue.read_buffer(outputs).cast("f")
            finally:
                outputs.destroy()
        finally:
            inputs.destroy()
