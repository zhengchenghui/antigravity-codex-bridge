"""Crash-safe atomic file I/O with Windows lock retry and optional .bak mirroring."""

from __future__ import annotations

import errno
import json
import os
import random
import shutil
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

_TRANSIENT_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EPERM", None),
        getattr(errno, "EACCES", None),
        getattr(errno, "EBUSY", None),
        getattr(errno, "EAGAIN", None),
    )
    if code is not None
)


def _is_transient_lock_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if exc.errno in _TRANSIENT_ERRNOS:
        return True
    winerr = getattr(exc, "winerror", None)
    # ERROR_ACCESS_DENIED (5), ERROR_SHARING_VIOLATION (32), ERROR_LOCK_VIOLATION (33)
    return winerr in (5, 32, 33)


def replace_with_retry(src: Path, dst: Path, *, retries: int = 6) -> None:
    """Atomically replace dst with src, retrying transient Windows AV/indexer locks."""
    last_exc: OSError | None = None
    for attempt in range(max(1, retries)):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if not _is_transient_lock_error(exc) or attempt >= retries - 1:
                raise
            delay = min(0.25, 0.025 * (2**attempt) + random.uniform(0.0, 0.015))
            time.sleep(delay)
    if last_exc is not None:
        raise last_exc


def read_text_retry(path: Path, *, encoding: str = "utf-8", retries: int = 4) -> str:
    """Read text file retrying transient Windows sharing violations."""
    last_exc: OSError | None = None
    for attempt in range(max(1, retries)):
        try:
            return path.read_text(encoding=encoding)
        except OSError as exc:
            last_exc = exc
            if not _is_transient_lock_error(exc) or attempt >= retries - 1:
                raise
            time.sleep(0.02 * (2**attempt))
    if last_exc is not None:
        raise last_exc
    raise FileNotFoundError(path)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    backup_bak: bool = False,
) -> Path:
    """Write text to a unique sibling temp file, fsync, optional .bak mirror, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp_path, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            with suppress(OSError):
                os.fsync(fh.fileno())
        if backup_bak and path.is_file():
            bak_path = path.with_name(path.name + ".bak")
            bak_tmp = path.with_name(f".{bak_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            with suppress(OSError):
                shutil.copy2(path, bak_tmp)
                replace_with_retry(bak_tmp, bak_path, retries=3)
            with suppress(OSError):
                bak_tmp.unlink(missing_ok=True)
        replace_with_retry(tmp_path, path)
    except Exception:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int = 2,
    trailing_newline: bool = True,
    backup_bak: bool = False,
) -> Path:
    """Serialize data as UTF-8 JSON and write atomically."""
    payload = json.dumps(data, ensure_ascii=False, indent=indent)
    if trailing_newline:
        payload += "\n"
    return atomic_write_text(path, payload, encoding="utf-8", backup_bak=backup_bak)
