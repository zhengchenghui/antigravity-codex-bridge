"""Independent check runner that executes only pre-registered checks and detects snapshot drift."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from .codex_runner import build_sanitized_env, redact_text
from .config import CheckConfig, ProjectConfig
from .snapshot import scan_directory, manifest_hash
from .winjob import ManagedProcess


def _read_redacted_tail(path: Path, max_bytes: int = 2048, max_lines: int = 40) -> str:
    if max_bytes <= 0 or max_lines <= 0:
        return ""
    try:
        with path.open("rb") as stream:
            start = max(0, stream.seek(0, os.SEEK_END) - max_bytes)
            if start:
                stream.seek(start - 1)
                aligned = stream.read(1) == b"\n"
            else:
                stream.seek(0)
                aligned = True
            data = stream.read(max_bytes)
    except OSError:
        return ""
    if not aligned:
        # An incomplete first line could start inside an unrecognizable credential.
        data = data.partition(b"\n")[2]
    lines = data.decode("utf-8", errors="replace").splitlines()
    redacted = redact_text("\n".join(lines[-max_lines:]))
    return redacted.encode("utf-8")[-max_bytes:].decode("utf-8", errors="ignore")


def run_registered_checks(
    *,
    project: ProjectConfig,
    workspace_dir: Path,
    check_ids: list[str],
    logs_dir: Path,
    pre_snapshot_id: str,
    active_procs: dict[str, ManagedProcess],
    job_id: str,
    is_cancelled_cb: Any,
) -> dict[str, Any]:
    """Run registered checks sequentially in workspace_dir and detect candidate drift."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    overall = "passed"
    invalidated_drift = False

    if not check_ids:
        return {
            "status": "skipped",
            "pre_snapshot_id": pre_snapshot_id,
            "post_snapshot_id": pre_snapshot_id,
            "invalidated_drift": False,
            "checks": [],
        }

    for cid in check_ids:
        if is_cancelled_cb():
            overall = "cancelled"
            break
        chk: CheckConfig | None = project.checks.get(cid)
        if chk is None:
            results.append(
                {
                    "check_id": cid,
                    "status": "failed",
                    "exit_code": None,
                    "elapsed_s": 0.0,
                    "error": f"Check ID {cid!r} is not registered for project {project.project_id!r}.",
                }
            )
            overall = "failed"
            continue

        stdin_f = logs_dir / f"check_{cid}.stdin"
        stdout_f = logs_dir / f"check_{cid}.stdout.log"
        stderr_f = logs_dir / f"check_{cid}.stderr.log"
        stdin_f.write_text("", encoding="utf-8")

        env = build_sanitized_env()

        proc = ManagedProcess(
            argv=list(chk.argv),
            cwd=workspace_dir,
            stdin_file=stdin_f,
            stdout_file=stdout_f,
            stderr_file=stderr_f,
            env=env,
        )
        t0 = time.monotonic()
        active_procs[job_id] = proc
        try:
            proc.start()
            rc = proc.wait(timeout_seconds=chk.timeout_seconds)
            result = {
                "check_id": cid,
                "argv": chk.argv,
                "exit_code": rc,
                "elapsed_s": round(time.monotonic() - t0, 2),
                "stdout_log": str(stdout_f),
                "stderr_log": str(stderr_f),
            }
            if rc is None:
                proc.terminate_tree()
                result["status"] = "timed_out"
                overall = "timed_out" if overall == "passed" else overall
            elif rc == 0:
                result["status"] = "passed"
            else:
                result["status"] = "failed"
                overall = "failed"
            if rc != 0:
                stdout_tail = _read_redacted_tail(stdout_f)
                stderr_tail = _read_redacted_tail(stderr_f)
                combined = "\n".join(tail for tail in (stdout_tail, stderr_tail) if tail)
                result.update(
                    stdout_tail=stdout_tail,
                    stderr_tail=stderr_tail,
                    output_tail=combined.encode("utf-8")[-2500:].decode("utf-8", errors="ignore"),
                )
            results.append(result)
        finally:
            active_procs.pop(job_id, None)

    post_recs = scan_directory(workspace_dir, project.ignore_patterns)
    post_snapshot_id = manifest_hash(post_recs)
    if post_snapshot_id != pre_snapshot_id:
        invalidated_drift = True
        if overall == "passed":
            overall = "failed"

    return {
        "status": overall,
        "pre_snapshot_id": pre_snapshot_id,
        "post_snapshot_id": post_snapshot_id,
        "invalidated_drift": invalidated_drift,
        "checks": results,
    }
