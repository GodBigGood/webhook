# -*- coding: utf-8 -*-
import importlib
import subprocess
import sys
from threading import Lock


DEPENDENCY_GROUPS: dict[str, dict[str, str]] = {
    "core": {
        "fastapi": "fastapi",
        "uvicorn": "uvicorn",
        "httpx": "httpx",
        "openpyxl": "openpyxl",
        "python-multipart": "multipart",
    },
    "tray": {
        "pystray": "pystray",
        "pillow": "PIL",
    },
}


_BOOTSTRAP_LOCK = Lock()
_VERIFIED_GROUPS: set[str] = set()


def _collect_packages(*groups: str) -> dict[str, str]:
    requested_groups = groups or ("core",)
    packages: dict[str, str] = {}
    for group in requested_groups:
        if group not in DEPENDENCY_GROUPS:
            raise ValueError(f"Unknown dependency group: {group}")
        packages.update(DEPENDENCY_GROUPS[group])
    return packages


def find_missing_dependencies(*groups: str) -> list[tuple[str, str]]:
    missing: list[tuple[str, str]] = []
    for package_name, module_name in _collect_packages(*groups).items():
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing.append((package_name, module_name))
    return missing


def install_missing_dependencies(*groups: str):
    missing = find_missing_dependencies(*groups)
    total = len(missing)
    if total == 0:
        print("All required packages are already installed.")
        return

    for index, (package_name, module_name) in enumerate(missing, start=1):
        print(f"[{index}/{total}] Installing {package_name} ...")
        subprocess.check_call(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                package_name,
            ]
        )
        importlib.import_module(module_name)
        print(f"[{index}/{total}] Installed {package_name}")


def verify_runtime_dependencies(*groups: str):
    requested_groups = groups or ("core",)

    with _BOOTSTRAP_LOCK:
        unresolved_groups = [group for group in requested_groups if group not in _VERIFIED_GROUPS]
        if not unresolved_groups:
            return

        missing = find_missing_dependencies(*unresolved_groups)
        if missing:
            package_names = ", ".join(package_name for package_name, _ in missing)
            raise RuntimeError(
                "Missing runtime dependencies: "
                f"{package_names}. Please run start_silent.vbs first."
            )

        _VERIFIED_GROUPS.update(unresolved_groups)
