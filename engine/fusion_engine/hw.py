"""Hardware probe and performance profiles.

The best-source flow is mostly signal processing and runs well on a laptop CPU.
Profiles only change chunk sizes and which heavy (AI) stages are practical.
"""

from __future__ import annotations

import os
import platform
import shutil
from dataclasses import asdict, dataclass

import psutil


@dataclass
class HardwareInfo:
    os: str
    cpu: str
    physical_cores: int
    logical_cores: int
    ram_gb: float
    gpu: str | None
    gpu_kind: str | None  # "cuda", "mps", or None
    free_disk_gb: float


@dataclass
class Profile:
    name: str
    block_seconds: float
    threads: int
    ai_restoration_full_film: bool
    note: str


def _gpu() -> tuple[str | None, str | None]:
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            return torch.cuda.get_device_name(0), "cuda"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "Apple GPU (Metal)", "mps"
    except Exception:  # torch is optional
        pass
    if shutil.which("nvidia-smi"):
        return "NVIDIA GPU (driver found, PyTorch CUDA not installed)", None
    return None, None


def probe(work_dir: str | None = None) -> HardwareInfo:
    gpu, kind = _gpu()
    disk_path = work_dir or os.getcwd()
    try:
        free = shutil.disk_usage(disk_path).free / 1e9
    except OSError:
        free = 0.0
    return HardwareInfo(
        os=f"{platform.system()} {platform.release()}",
        cpu=platform.processor() or platform.machine(),
        physical_cores=psutil.cpu_count(logical=False) or 1,
        logical_cores=psutil.cpu_count(logical=True) or 1,
        ram_gb=round(psutil.virtual_memory().total / 1e9, 1),
        gpu=gpu,
        gpu_kind=kind,
        free_disk_gb=round(free, 1),
    )


def choose_profile(info: HardwareInfo, requested: str = "auto") -> Profile:
    name = requested
    if name == "auto":
        if os.environ.get("FUSION_SERVER") == "1":
            name = "server"
        elif info.gpu_kind:
            name = "local_gpu"
        else:
            name = "laptop_cpu"
    threads = max(1, info.physical_cores)
    if name == "laptop_cpu":
        block = 8.0 if info.ram_gb < 12 else 15.0
        return Profile(name, block, threads, False,
                       "CPU only: main flow is fine; AI restoration is practical as a preview.")
    if name == "local_gpu":
        return Profile(name, 20.0, threads, True, "GPU found: AI restoration can run on the full film.")
    return Profile("server", 30.0, threads, info.gpu_kind is not None, "Server profile.")


def report(work_dir: str | None = None) -> dict:
    info = probe(work_dir)
    prof = choose_profile(info)
    warnings = []
    if info.ram_gb < 8:
        warnings.append("Less than 8 GB RAM: use the fast preset and close other apps.")
    if info.free_disk_gb < 100:
        warnings.append(f"Only {info.free_disk_gb} GB free disk; about 100 GB per film is recommended.")
    return {"hardware": asdict(info), "profile": asdict(prof), "warnings": warnings}
