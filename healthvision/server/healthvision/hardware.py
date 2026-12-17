"""GPU / CPU / RAM / disk tespiti ve donanima uygun calisma profili."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess

import psutil

from .config import DATA, ROOT


def gpu_info() -> dict | None:
    """nvidia-smi ile NVIDIA GPU durumu (surucu eskiyse de calisir)."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
        if not out:
            return None
        f = [x.strip() for x in out[0].split(",")]
        num = lambda x: int(float(x)) if x.replace(".", "").isdigit() else None  # noqa: E731
        return {"name": f[0], "driver": f[1], "vram_total_mb": num(f[2]), "vram_used_mb": num(f[3]),
                "vram_free_mb": num(f[4]), "util_pct": num(f[5]), "temp_c": num(f[6])}
    except (OSError, subprocess.SubprocessError, IndexError):
        return None


def snapshot() -> dict:
    vm = psutil.virtual_memory()
    du = psutil.disk_usage(str(DATA if DATA.exists() else ROOT))
    return {
        "os": platform.platform(),
        "cpu": {"name": platform.processor(), "cores": psutil.cpu_count(logical=False),
                "threads": psutil.cpu_count(), "util_pct": psutil.cpu_percent()},
        "ram": {"total_gb": round(vm.total / 2**30, 1), "free_gb": round(vm.available / 2**30, 1), "used_pct": vm.percent},
        "disk": {"total_gb": round(du.total / 2**30), "free_gb": round(du.free / 2**30)},
        "gpu": gpu_info(),
    }


def torch_device() -> str:
    """torch CUDA gercekten calisiyorsa 'cuda', degilse 'cpu'. HV_DEVICE ile zorlanabilir."""
    forced = os.environ.get("HV_DEVICE")
    if forced:
        return forced
    try:
        import torch

        if torch.cuda.is_available():
            torch.zeros(1, device="cuda")
            return "cuda"
    except Exception:  # surucu / kutuphane uyumsuz: CPU ile devam
        pass
    return "cpu"
