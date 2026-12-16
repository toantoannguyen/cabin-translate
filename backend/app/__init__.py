"""Package init — registers pip-installed NVIDIA CUDA 12 DLLs on Windows before CTranslate2 loads."""

import os
from pathlib import Path
import sys


def register_nvidia_pip_dlls() -> None:
    """Register site-packages/nvidia/*/bin so CTranslate2 finds cuBLAS/cuDNN on RTX GPUs."""
    if sys.platform != "win32":
        return
    for site_dir in sys.path:
        nvidia_root = Path(site_dir) / "nvidia"
        if not nvidia_root.is_dir():
            continue
        for sub in ("cublas", "cudnn", "cuda_nvrtc"):
            bin_dir = nvidia_root / sub / "bin"
            if bin_dir.is_dir():
                try:
                    os.add_dll_directory(str(bin_dir))
                    bin_str = str(bin_dir)
                    if bin_str not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = bin_str + os.pathsep + os.environ.get("PATH", "")
                except Exception:
                    pass


register_nvidia_pip_dlls()
