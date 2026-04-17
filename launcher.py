# -*- coding: utf-8 -*-
"""Squad Webhook Showcase launcher."""
import sys
import subprocess
import threading
import webbrowser
import os
from pathlib import Path

from bootstrap import verify_runtime_dependencies

verify_runtime_dependencies("core", "tray")

from config import APP_HOST, APP_NAME, APP_PORT, RUNTIME_LABEL
from logger import get_log_file_path

import pystray
from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).parent

_proc: subprocess.Popen | None = None
_log_fh = None
_lock = threading.Lock()


def _start_server():
    global _proc
    with _lock:
        if _proc and _proc.poll() is None:
            return
        python_exe = Path(sys.executable).with_name("python.exe")
        if not python_exe.exists():
            python_exe = Path(sys.executable)
        log_path = get_log_file_path()
        log_file = open(log_path, "a", encoding="utf-8", buffering=1, newline="\n")
        global _log_fh
        _log_fh = log_file
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        _proc = subprocess.Popen(
            [str(python_exe), "-m", "uvicorn", "webhook_squad:app", "--host", APP_HOST, "--port", str(APP_PORT)],
            cwd=str(BASE_DIR),
            stdout=log_file,
            stderr=log_file,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


def _stop_server():
    global _proc, _log_fh
    with _lock:
        if _proc and _proc.poll() is None:
            _proc.terminate()
            try:
                _proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None
        if _log_fh:
            try:
                _log_fh.close()
            except Exception:
                pass
            _log_fh = None


def _make_icon(color: str) -> Image.Image:
    img = Image.new("RGB", (64, 64), color=color)
    draw = ImageDraw.Draw(img)
    draw.ellipse([8, 8, 56, 56], fill="white")
    draw.text((20, 18), "S", fill=color)
    return img


def _title() -> str:
    return f"{APP_NAME} - {RUNTIME_LABEL}"


def _open_log(icon, item):
    webbrowser.open(f"http://localhost:{APP_PORT}/log")


def _restart(icon, item):
    _stop_server()
    _start_server()


def _quit(icon, item):
    _stop_server()
    icon.stop()


def main():
    _start_server()
    color = "#2f6fed"
    icon = pystray.Icon(
        "squad_webhook_showcase",
        _make_icon(color),
        _title(),
        menu=pystray.Menu(
            pystray.MenuItem("查看日志", _open_log),
            pystray.MenuItem("重启服务", _restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", _quit),
        ),
    )
    icon.run()


if __name__ == "__main__":
    main()
