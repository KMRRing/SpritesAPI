"""Forge's installer, in Python so it can reason: which Python this is, whether the package index can be
reached through this network, and what pip needs to be told. Install-Forge.bat makes the venv and then
runs this inside it.

    python doctor.py check      say what would happen, install nothing
    python doctor.py install    install torch (CUDA) and the rest into the current environment
"""
from __future__ import annotations

import os
import platform
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

SUPPORTED = ((3, 10), (3, 11), (3, 12))                        # torch ships wheels for these
TORCH_INDEX = os.environ.get("FORGE_TORCH_INDEX") or "https://download.pytorch.org/whl/cu124"
HOSTS = ("download.pytorch.org", "pypi.org", "files.pythonhosted.org")
HERE = os.path.dirname(os.path.abspath(__file__))


def python_ok(version: tuple = sys.version_info[:2]) -> str:
    """Empty when this Python can run torch, otherwise what to do."""
    if version in SUPPORTED:
        return ""
    have = ".".join(map(str, version))
    return (f"This is Python {have}. PyTorch has no wheels for it — it needs 3.10, 3.11 or 3.12. Install "
            f"Python 3.12 from python.org (tick 'Add python.exe to PATH' and keep the 'py launcher' ticked), "
            f"then double-click Install-Forge again; it will find 3.12 on its own.")


def probe(url: str = TORCH_INDEX + "/torch/", timeout: int = 20) -> tuple:
    """(reachable, needs_trust, detail): can this network fetch the index, and does pip have to be told to
    stop verifying certificates to do it (a corporate proxy that re-signs HTTPS)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return True, False, f"{url} answered {r.status}"
    except urllib.error.HTTPError as e:
        return e.code < 500, False, f"{url} answered {e.code}"
    except Exception as e:                                     # noqa: BLE001
        text = str(e)
        if "CERTIFICATE_VERIFY_FAILED" in text:
            try:
                unverified = ssl.create_default_context()
                unverified.check_hostname = False
                unverified.verify_mode = ssl.CERT_NONE
                with urllib.request.urlopen(url, timeout=timeout, context=unverified) as r:
                    return True, True, f"{url} answered {r.status} once certificates were not verified — a proxy re-signs HTTPS here"
            except Exception as e2:                            # noqa: BLE001
                return False, True, f"{url}: {e2}"
        return False, False, f"{url}: {text}"


def pip(args: list, trust: bool) -> int:
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    if trust:
        for host in HOSTS:
            cmd += ["--trusted-host", host]
    cmd += args
    print("  " + " ".join(cmd[3:]), flush=True)
    return subprocess.call(cmd)


def report() -> tuple:
    print(f"Python {platform.python_version()} at {sys.executable}")
    why = python_ok()
    if why:
        print("\n" + why)
        return False, False
    ok, trust, detail = probe()
    print(("  index: " if ok else "  cannot reach the index: ") + detail)
    if not ok:
        print("\nThe package index cannot be reached from this network. If a proxy is in the way, pip needs its "
              "settings (HTTPS_PROXY) or a network that lets Python out; the browser working is not the same "
              "thing, as SpritesAPI's launcher found.")
        return False, False
    if trust:
        print("  pip will be told not to verify certificates for the package hosts (the same switch SpritesAPI "
              "needed on this laptop).")
    return True, trust


def main(argv=None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    mode = argv[0] if argv else "check"
    ok, trust = report()
    if not ok:
        return 2
    if mode != "install":
        print("\nReady. Run with 'install' to install.")
        return 0
    print("\nPyTorch with CUDA (a few GB) …", flush=True)
    if pip(["torch", "torchvision", "--index-url", TORCH_INDEX], trust):
        print("\nPyTorch did not install. If this machine has no NVIDIA GPU, run:  python doctor.py install-cpu")
        return 1
    print("\nThe rest …", flush=True)
    if pip(["-r", os.path.join(HERE, "requirements.txt")], trust):
        return 1
    return verify()


def install_cpu() -> int:
    ok, trust = report()
    if not ok:
        return 2
    if pip(["torch", "torchvision", "--index-url", "https://download.pytorch.org/whl/cpu"], trust):
        return 1
    if pip(["-r", os.path.join(HERE, "requirements.txt")], trust):
        return 1
    return verify()


def verify() -> int:
    try:
        import torch
    except ImportError as e:
        print(f"torch did not import: {e}")
        return 1
    if torch.cuda.is_available():
        print(f"\nCUDA: {torch.cuda.get_device_name(0)}, "
              f"{torch.cuda.get_device_properties(0).total_memory / 2 ** 30:.1f} GB")
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        print("\nApple Silicon GPU through Metal.")
    else:
        print("\nNo GPU seen: Forge will run on the CPU, which takes minutes a sprite. Fine for checking the "
              "plumbing, not for ninety units.")
    print("Done. Double-click Start-Forge next. The first start downloads the models (about 10 GB), once.")
    return 0


if __name__ == "__main__":
    raise SystemExit(install_cpu() if sys.argv[1:] == ["install-cpu"] else main())
