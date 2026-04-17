# -*- coding: utf-8 -*-
import sys
from pathlib import Path

from bootstrap import DEPENDENCY_GROUPS, find_missing_dependencies, install_missing_dependencies


def main() -> int:
    base_dir = Path(__file__).resolve().parent
    print("=" * 60)
    print("Squad Webhook Showcase dependency bootstrap")
    print(f"Workdir : {base_dir}")
    print(f"Python  : {sys.executable}")
    print("=" * 60)

    groups = ("core", "tray")
    print("Required groups:", ", ".join(groups))
    print("Required packages:")
    for group in groups:
        print(f"  [{group}] " + ", ".join(DEPENDENCY_GROUPS[group].keys()))

    missing = find_missing_dependencies(*groups)
    if not missing:
        print("No missing packages detected.")
        return 0

    print("Missing packages:")
    for package_name, _ in missing:
        print(f"  - {package_name}")
    print("-" * 60)

    try:
        install_missing_dependencies(*groups)
    except Exception as exc:
        print("-" * 60)
        print(f"Dependency installation failed: {exc}")
        return 1

    print("-" * 60)
    print("Dependency installation finished successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
