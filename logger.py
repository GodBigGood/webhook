# -*- coding: utf-8 -*-
from __future__ import annotations

from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from threading import Lock
from typing import Any

LOG_QUEUE_LIMIT = 1000
log_queue: deque[str] = deque(maxlen=LOG_QUEUE_LIMIT)

BASE_DIR = Path(__file__).resolve().parent
_LOG_LOCK = Lock()
_LOG_DIR: Path | None = None
_LOG_DIR_ERROR = ""
_LOG_DIR_WARNING_EMITTED = False

_SENSITIVE_KEYS = {
    "authorization",
    "x-squad-signature",
    "signature",
    "password",
    "pwd",
    "api_sk",
    "api_key",
    "token",
    "encrypted_body",
}


def _week_bounds(current: datetime | None = None) -> tuple[datetime, datetime]:
    now = current or datetime.now()
    start = now - timedelta(days=now.weekday())
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=6)
    return start, end


def _candidate_log_dirs() -> list[Path]:
    candidates: list[Path] = []
    env_path = os.environ.get("SQUAD_LOG_DIR", "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())
    candidates.extend(
        [
            BASE_DIR / "log",
            Path.cwd() / "log",
            Path.home() / "squad_webhook_showcase_logs",
            Path(tempfile.gettempdir()) / "squad_webhook_showcase" / "log",
        ]
    )

    deduplicated: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate.resolve(strict=False)).lower()
        if key not in seen:
            seen.add(key)
            deduplicated.append(candidate)
    return deduplicated


def _probe_log_dir(candidate: Path):
    candidate.mkdir(parents=True, exist_ok=True)
    probe = candidate / ".write_test"
    with probe.open("a", encoding="utf-8", newline="\n"):
        pass
    try:
        probe.unlink(missing_ok=True)
    except Exception:
        pass


def _resolve_log_dir() -> Path:
    global _LOG_DIR, _LOG_DIR_ERROR

    if _LOG_DIR is not None:
        return _LOG_DIR

    with _LOG_LOCK:
        if _LOG_DIR is not None:
            return _LOG_DIR

        errors: list[str] = []
        for candidate in _candidate_log_dirs():
            try:
                _probe_log_dir(candidate)
                _LOG_DIR = candidate
                _LOG_DIR_ERROR = "; ".join(errors)
                return _LOG_DIR
            except Exception as exc:
                errors.append(f"{candidate}: {exc}")

        fallback = Path(tempfile.gettempdir()) / "squad_webhook_showcase" / "log"
        _probe_log_dir(fallback)
        _LOG_DIR = fallback
        _LOG_DIR_ERROR = "; ".join(errors)
        return _LOG_DIR


def get_log_file_path(current: datetime | None = None) -> Path:
    start, end = _week_bounds(current)
    filename = f"squad_webhook_showcase_{start.strftime('%Y-%m-%d')}_{end.strftime('%Y-%m-%d')}.log"
    path = _resolve_log_dir() / filename
    path.touch(exist_ok=True)
    return path


def _format_log_lines(message: str, timestamp: str) -> list[str]:
    lines = message.splitlines() or [message]
    return [f"[{timestamp}] {line}" if line else f"[{timestamp}]" for line in lines]


def _emit_warning_once():
    global _LOG_DIR_WARNING_EMITTED
    if _LOG_DIR_WARNING_EMITTED or not _LOG_DIR_ERROR:
        return
    _LOG_DIR_WARNING_EMITTED = True
    warning = f"[LOGGER] fallback log dir in use; previous candidates failed: {_LOG_DIR_ERROR}"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_queue.append(f"[{timestamp}] {warning}")
    try:
        sys.stderr.write(warning + "\n")
    except Exception:
        pass


def _mask_string(value: str) -> str:
    if not value:
        return value
    masked = value
    masked = re.sub(r"(?i)(Bearer\s+)[^\s]+", r"\1***", masked)
    masked = re.sub(r"(?i)(pwd=)[^&\s]+", r"\1***", masked)
    masked = re.sub(r"(?i)(api_sk['\"]?\s*[:=]\s*['\"]?)[^'\",\s]+", r"\1***", masked)
    masked = re.sub(r"(?i)(password['\"]?\s*[:=]\s*['\"]?)[^'\",\s]+", r"\1***", masked)
    masked = re.sub(r"(?i)(x-squad-signature['\"]?\s*[:=]\s*['\"]?)[^'\",\s]+", r"\1***", masked)
    masked = re.sub(r"\b\d{10,18}\b", lambda m: f"{m.group(0)[:2]}***{m.group(0)[-2:]}", masked)
    return masked


def _mask_value(key: str, value: Any) -> Any:
    lowered = key.lower()
    if lowered in _SENSITIVE_KEYS:
        return "***"
    if lowered in {"customer_identifier", "customer_code"}:
        text = str(value or "")
        return text[:3] + "***" if len(text) > 3 else "***"
    if lowered in {"business_name", "sender_name", "customer_name", "company"}:
        text = str(value or "").strip()
        return text[:2] + "***" if text else text
    if lowered in {"virtual_account_number", "virtual_account", "beneficiary_account", "account_no", "bank_account"}:
        text = re.sub(r"\D", "", str(value or ""))
        if len(text) >= 4:
            return text[:2] + "***" + text[-2:]
        return "***" if text else value
    if isinstance(value, str):
        return _mask_string(value)
    return sanitize_data(value)


def sanitize_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _mask_value(str(key), item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_data(item) for item in value)
    if isinstance(value, str):
        return _mask_string(value)
    return deepcopy(value)


def log(msg: str, extra: str = ""):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = msg if not extra else f"{msg} | {extra}"
    message = _mask_string(message)
    lines = _format_log_lines(message, timestamp)
    log_queue.extend(lines)

    try:
        _emit_warning_once()
        with get_log_file_path().open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    except Exception as exc:
        fallback_line = f"[{timestamp}] [LOGGER] write failed: {exc}"
        log_queue.append(fallback_line)
        try:
            sys.stderr.write(fallback_line + "\n")
        except Exception:
            pass


def log_json(title: str, payload: Any):
    sanitized = sanitize_data(payload)
    try:
        formatted = json.dumps(sanitized, indent=2, ensure_ascii=False, default=str)
    except TypeError:
        formatted = json.dumps(str(sanitized), indent=2, ensure_ascii=False)
    log(f"{title}\n{formatted}")


def read_recent_logs(limit: int = LOG_QUEUE_LIMIT) -> str:
    try:
        with get_log_file_path().open("r", encoding="utf-8") as handle:
            recent_lines = deque(handle, maxlen=limit)
        return "".join(recent_lines).rstrip()
    except Exception:
        return "\n".join(log_queue)
