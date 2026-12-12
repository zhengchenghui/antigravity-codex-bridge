"""Core job orchestrator: submit (bounded long-poll), status, cancel, read_result, and shutdown."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .antigravity_quota import (
    compute_burst_burn_meta,
    enrich_antigravity_snapshot_with_local_db,
    read_antigravity_quota_snapshot,
    read_antigravity_usage_analytics,
)
from .codex_runner import (
    CodexExecutableNotFound,
    _read_windows_sandbox_mode,
    build_task_prompt,
    classify_codex_failure,
    configured_reasoning_effort,
    create_codex_process,
    parse_codex_jsonl,
    parse_live_step_event,
    has_rollout_activity,
    read_recent_rate_limit_samples,
    read_rollout_context_window,
    redact_text,
    summarize_jsonl_event,
    with_reasoning_effort,
)
from .config import (
    BridgeConfig,
    CheckConfig,
    ConfigError,
    DEFAULT_IGNORE_PATTERNS,
    DEFAULT_MODEL_PRICING,
    ProjectConfig,
    REASONING_EFFORTS,
    default_config_path,
    detect_codex_access_error,
    export_portable_config,
    is_reparse_point,
    load_config,
    merge_imported_config,
    normalize_win_path,
    resolve_codex_exe,
    resolve_within_root,
    save_config,
    validate_operational_settings,
    validate_project_policy,
)
from .context_pack import collect_workspace_context_pack, inspect_workspace_git
from .db import BridgeDB, ProjectBusyError, RequestConflictError, TERMINAL_STATES, utc_now
from .snapshot import (
    ROLLBACK_MANIFEST,
    SnapshotError,
    compute_snapshot,
    create_task_dirs,
    diff_line_counts,
    load_snapshot,
    manifest_hash,
    rollback_from_backup,
    safe_apply_to_source,
    save_snapshot,
    scan_directory,
    select_entries,
)
from .verifier import run_registered_checks
from .winjob import ManagedProcess

_EFFORT_RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4}
_STORAGE_CACHE_TTL_S = 10.0


def _clamp_effort(effort: str, max_cap: str) -> str:
    cap = (max_cap or "").strip().lower()
    if cap not in _EFFORT_RANK:
        return effort
    eff = (effort or "default").strip().lower()
    if eff in _EFFORT_RANK and _EFFORT_RANK[eff] > _EFFORT_RANK[cap]:
        return cap
    return effort


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return round(s[0], 2)
    pos = (len(s) - 1) * max(0.0, min(1.0, pct))
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 2)


def _iqr_fenced_mean(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(v for v in values if v > 0 and math.isfinite(v))
    if not s:
        return None
    if len(s) < 4:
        return round(sum(s) / len(s), 1)
    q1 = s[len(s) // 4]
    q3 = s[(3 * len(s)) // 4]
    iqr = max(0.0, q3 - q1)
    lo = q1 - 1.5 * iqr
    hi = q3 + 1.5 * iqr
    clean = [v for v in s if lo <= v <= hi]
    target = clean or s
    return round(sum(target) / len(target), 1)


def _parse_telemetry(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    with suppress(ValueError, TypeError):
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    return None


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Hash request payload excluding wait_seconds for idempotency checks."""
    cleaned = {k: v for k, v in payload.items() if k != "wait_seconds" and v is not None}
    raw = json.dumps(cleaned, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_iso_epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _parse_iso_elapsed(started_at: str | None, finished_at: str | None) -> float | None:
    s_ts = _parse_iso_epoch(started_at)
    e_ts = _parse_iso_epoch(finished_at)
    if s_ts is None or e_ts is None:
        return None
    return round(max(0.0, e_ts - s_ts), 2)


def _tail_text(path: Path, max_lines: int = 120, max_bytes: int = 8192) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    out = "\n".join(lines)
    encoded = out.encode("utf-8")
    if len(encoded) > max_bytes:
        out = encoded[-max_bytes:].decode("utf-8", errors="ignore")
    return redact_text(out)


def _can_rollback(applied_at: str | None, backup_dir: str | None) -> bool:
    return bool(applied_at and backup_dir and (Path(backup_dir) / ROLLBACK_MANIFEST).is_file())


def _load_job_snapshot(path: str | None) -> dict[str, Any] | None:
    if path:
        with suppress(OSError, ValueError):
            snapshot = load_snapshot(Path(path))
            if isinstance(snapshot, dict) and all(
                isinstance(snapshot.get(key), list) for key in ("added", "modified", "deleted", "out_of_scope", "entries")
            ):
                return snapshot
    return None


def _snapshot_counts(snap: dict[str, Any] | None) -> dict[str, int] | None:
    if snap is None:
        return None
    return {key: len(snap.get(key, [])) for key in ("added", "modified", "deleted", "out_of_scope")}


def _cache_hit_rate(usage: dict[str, Any] | None) -> float | None:
    usage = usage or {}
    total = int(usage.get("input_tokens") or 0)
    return round(int(usage.get("cached_input_tokens") or 0) / total * 100, 1) if total > 0 else None


def _format_snapshot_entries(snap: dict[str, Any], root_dir: Path, max_entry_bytes: int) -> list[dict[str, Any]]:
    entries = []
    for entry in snap.get("entries", []):
        diff = entry.get("diff", "")
        diff_bytes = diff.encode("utf-8")
        additions, deletions = (entry.get("additions"), entry.get("deletions"))
        if additions is None or deletions is None:
            additions, deletions = diff_line_counts(diff)
        source_uri = None
        with suppress(ConfigError, OSError, ValueError):
            source_uri = resolve_within_root(root_dir, entry["rel_path"]).absolute().as_uri()
        entries.append({
            **{key: entry[key] for key in ("entry_id", "rel_path", "change_type", "in_scope", "is_binary")},
            "additions": additions,
            "deletions": deletions,
            "diff": diff_bytes[:max_entry_bytes].decode("utf-8", errors="ignore"),
            "truncated": len(diff_bytes) > max_entry_bytes or diff.startswith("[diff omitted:"),
            "source_uri": source_uri,
        })
    return entries


def _verification_checks(verification: dict[str, Any] | None, tail_limit: int) -> list[dict[str, Any]] | None:
    if verification is None:
        return None
    checks = []
    for check in verification.get("checks", []):
        brief = {key: check.get(key) for key in ("check_id", "status", "exit_code")}
        if brief["status"] in ("failed", "timed_out") and isinstance(check.get("output_tail"), str):
            brief["output_tail"] = check["output_tail"][-tail_limit:]
        checks.append(brief)
    return checks


def _execution_timeout(payload: dict[str, Any], name: str, default: int, minimum: int) -> float:
    value = payload.get(name)
    if value is None:
        value = default
    if type(value) not in (int, float) or value < minimum:
        raise ConfigError(f"'{name}' must be a finite number greater than or equal to {minimum}.")
    try:
        if math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise ConfigError(f"'{name}' must be a finite number greater than or equal to {minimum}.")


def _read_codex_log_growth(
    stdout_jsonl: Path, stderr_log: Path, stdout_offset: int
) -> tuple[bytes, int]:
    stdout = b""
    stderr_size = 0
    with suppress(FileNotFoundError):
        with stdout_jsonl.open("rb") as stream:
            stream.seek(stdout_offset)
            stdout = stream.read()
    with suppress(FileNotFoundError):
        stderr_size = stderr_log.stat().st_size
    return stdout, stderr_size


def _storage_subdirs(root: Path) -> list[Path]:
    with suppress(OSError):
        if root.is_dir() and not is_reparse_point(root):
            return [p for p in root.iterdir() if p.is_dir() and not is_reparse_point(p)]
    return []


def _storage_bytes(root: Path, *, skip_root_logs: bool = False) -> int:
    if is_reparse_point(root):
        return 0
    size = 0
    for current, subdirs, files in os.walk(root):
        directory = Path(current)
        subdirs[:] = [
            name for name in subdirs
            if not (skip_root_logs and directory == root and name.lower() == "logs")
            and not is_reparse_point(directory / name)
        ]
        for name in files:
            path = directory / name
            with suppress(OSError):
                if not is_reparse_point(path):
                    size += path.stat().st_size
    return size


def _storage_mtime(path: Path) -> int:
    with suppress(OSError):
        return path.stat().st_mtime_ns
    return 0


class BridgeManager:
    """Manages job lifecycle, bounded long-polling conditions, process trees, and clean shutdown."""

    def __init__(self, cfg: BridgeConfig, config_path: Path | None = None) -> None:
        self.cfg = cfg
        self.config_path = config_path or default_config_path()
        self.cfg.ensure_dirs()
        self.db = BridgeDB(cfg.db_path, cfg.locks_dir)
        self.recovered_on_boot = self.db.recover_orphaned_jobs()

        self._conditions: dict[str, asyncio.Condition] = {}
        self._cond_waiters: dict[str, int] = {}
        self._bg_tasks: dict[str, asyncio.Task[Any]] = {}
        self._active_procs: dict[str, ManagedProcess] = {}
        self._codex_jobs: set[str] = set()
        self._cancelled_jobs: set[str] = set()
        self._storage_cache: tuple[float, dict[str, int]] | None = None
        self._shutting_down = False

    def _invalidate_storage_cache(self) -> None:
        self._storage_cache = None

    def reload_config(self) -> BridgeConfig:
        """Reload configuration from disk into the live manager."""
        new_cfg = load_config(self.config_path, allow_missing_projects=True)
        new_cfg.ensure_dirs()
        self.cfg = new_cfg
        return new_cfg

    def _cond(self, job_id: str) -> asyncio.Condition:
        c = self._conditions.get(job_id)
        if c is None:
            c = asyncio.Condition()
            self._conditions[job_id] = c
        return c

    async def _notify_job(self, job_id: str) -> None:
        c = self._conditions.get(job_id)
        if c is not None:
            async with c:
                c.notify_all()

    async def _update_and_notify(self, job_id: str, **fields: Any) -> dict[str, Any]:
        row = self.db.update_job(job_id, **fields)
        await self._notify_job(job_id)
        return row

    def _clamp_wait(self, wait_seconds: int | float | None) -> float:
        if wait_seconds is None:
            return 0.0
        val = float(wait_seconds)
        if val <= 0:
            return 0.0
        return min(val, float(self.cfg.max_wait_seconds))

    def _format_job_brief(self, job: dict[str, Any]) -> dict[str, Any]:
        started = job.get("started_at")
        verif = json.loads(job["verification_json"]) if job.get("verification_json") else None
        usage = json.loads(job["usage_json"]) if job.get("usage_json") else None
        telemetry = _parse_telemetry(job.get("telemetry_json"))
        return {
            "task_id": job["task_id"],
            "job_id": job["job_id"],
            "project_id": job["project_id"],
            "round_index": job["round_index"],
            "revision": job["revision"],
            "status": job["status"],
            "phase": job["phase"],
            "phase_detail": job.get("phase_detail"),
            "step_count": job.get("step_count") or 0,
            "last_event_at": job.get("last_event_at"),
            "result_ready": job["status"] in TERMINAL_STATES,
            "error_code": job.get("error_code"),
            "error_message": job.get("error_message"),
            "retry_after_seconds": job.get("retry_after_seconds"),
            "snapshot_id": job.get("snapshot_id"),
            "verification_status": job.get("verification_status"),
            "verification_checks": _verification_checks(verif, 600),
            "usage": usage,
            "telemetry": telemetry,
            "mode": (telemetry or {}).get("mode") or "write",
            "summary": job.get("summary"),
            "model_used": job.get("model_used"),
            "reasoning_effort": job.get("reasoning_effort"),
            "elapsed_seconds": job.get("elapsed_seconds"),
            "started_at": started,
            "updated_at": job.get("updated_at"),
            "finished_at": job.get("finished_at"),
        }

    async def submit(
        self,
        payload: dict[str, Any],
        *,
        progress_cb: Callable[[int, str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        if self._shutting_down:
            return {"ok": False, "error_code": "BRIDGE_SHUTTING_DOWN", "error_message": "Bridge is shutting down."}

        request_id = payload.get("request_id")
        if not request_id or not isinstance(request_id, str):
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": "'request_id' is required."}

        model_override = payload.get("model")
        effort_override = payload.get("reasoning_effort")
        mode_raw = str(payload.get("mode") or "write").strip().lower() or "write"
        service_tier = str(payload.get("service_tier") or "").strip().lower() or None
        ephemeral = bool(payload.get("ephemeral", False))
        images_raw = payload.get("images") or []
        images: list[str] = []
        timeout_override = None
        try:
            if mode_raw not in ("write", "read_only"):
                raise ConfigError("'mode' must be 'write' or 'read_only'.")
            if service_tier is not None and service_tier not in ("priority", "fast", "flex"):
                raise ConfigError("'service_tier' must be 'priority', 'fast', or 'flex'.")
            if not isinstance(images_raw, list):
                raise ConfigError("'images' must be a list of file paths.")
            for raw_img in images_raw[:16]:
                if not isinstance(raw_img, str) or not raw_img.strip():
                    raise ConfigError("Each image path must be a non-empty string.")
                img_p = Path(os.path.abspath(raw_img.strip()))
                if not img_p.is_file() or is_reparse_point(img_p):
                    raise ConfigError(f"Image file missing or invalid: {raw_img}")
                images.append(str(img_p))
            if model_override is not None:
                if not isinstance(model_override, str):
                    raise ConfigError("'model' must be a valid model ID.")
                model_override = model_override.strip()
                if model_override and not re.fullmatch(r"[A-Za-z0-9._:/-]+", model_override):
                    raise ConfigError("'model' must be a valid model ID.")
            if effort_override not in (None, "", *REASONING_EFFORTS):
                raise ConfigError(f"'reasoning_effort' must be one of: {', '.join(REASONING_EFFORTS)}.")
            if payload.get("timeout_seconds") is not None:
                timeout_override = _execution_timeout(payload, "timeout_seconds", self.cfg.default_job_timeout_seconds, 1)
            idle_timeout_s = _execution_timeout(payload, "idle_timeout_seconds", self.cfg.idle_timeout_seconds, 0)
        except ConfigError as exc:
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": str(exc)}

        wait_s = self._clamp_wait(payload.get("wait_seconds"))
        payload_hash = _canonical_payload_hash(payload)
        is_continue = bool(payload.get("task_id"))
        task: dict[str, Any] | None = None

        if is_continue:
            task_id = str(payload["task_id"])
            task = self.db.get_task(task_id)
            if task is None:
                return {"ok": False, "error_code": "TASK_NOT_FOUND", "error_message": f"Unknown task_id: {task_id}"}
            project_id = task["project_id"]
            project = self.cfg.projects.get(project_id)
        else:
            project_id = str(payload.get("project_id") or "").strip()
            workspace_dir_arg = str(payload.get("workspace_dir") or "").strip()
            task_id = f"task_{uuid.uuid4().hex[:10]}"
            project = self.cfg.projects.get(project_id) if project_id else None
            if project is None and workspace_dir_arg:
                try:
                    project = self._resolve_or_register_workspace(workspace_dir_arg)
                    project_id = project.project_id
                except ConfigError as exc:
                    return {"ok": False, "error_code": "INVALID_WORKSPACE", "error_message": str(exc)}

        if project is None:
            return {
                "ok": False,
                "error_code": "UNKNOWN_PROJECT",
                "error_message": f"Project {project_id!r} is not registered and no valid workspace_dir was provided.",
                "registered_projects": sorted(self.cfg.projects.keys()),
            }

        cfg = self.cfg
        effective_mode = (
            "read_only"
            if ((is_continue and task is not None and task.get("baseline_hash") == "read_only") or (not is_continue and mode_raw == "read_only"))
            else "write"
        )
        base_model = project.codex_model or cfg.codex_model
        if not cfg.allow_model_override and model_override and model_override != base_model:
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "error_message": "全局策略已锁定默认模型（allow_model_override=false），禁止单次切换其他模型。",
            }
        try:
            timeout_s = timeout_override or _execution_timeout(
                payload, "timeout_seconds", project.timeout_seconds or cfg.default_job_timeout_seconds, 1
            )
        except ConfigError as exc:
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": str(exc)}
        model = model_override or project.codex_model or cfg.codex_model
        effort = effort_override or project.reasoning_effort or configured_reasoning_effort(cfg.codex_extra_args)
        effort = _clamp_effort(effort, cfg.max_reasoning_effort)

        # Validate required fields
        if is_continue:
            if not payload.get("feedback") or not payload.get("previous_job_id") or not payload.get("expected_snapshot_id"):
                return {
                    "ok": False,
                    "error_code": "INVALID_ARGUMENT",
                    "error_message": "Continuation requires 'task_id', 'previous_job_id', 'expected_snapshot_id', and 'feedback'.",
                }
        else:
            if not payload.get("goal") or not payload.get("acceptance_criteria"):
                return {
                    "ok": False,
                    "error_code": "INVALID_ARGUMENT",
                    "error_message": "New task requires 'project_id', 'goal', and 'acceptance_criteria'.",
                }

        extra_checks = payload.get("extra_check_ids") or []
        for cid in extra_checks:
            if cid not in project.checks:
                return {
                    "ok": False,
                    "error_code": "UNKNOWN_CHECK_ID",
                    "error_message": f"Check ID {cid!r} is not registered for project {project_id!r}.",
                }

        job_id = f"job_{uuid.uuid4().hex[:10]}"
        try:
            existing_job = self.db.try_acquire_project_slot(
                request_id=request_id,
                payload_hash=payload_hash,
                project_id=project_id,
                normalized_root=project.normalized_root,
                task_id=task_id,
                job_id=job_id,
            )
        except RequestConflictError as exc:
            return {"ok": False, "error_code": "REQUEST_CONFLICT", "error_message": str(exc)}
        except ProjectBusyError as exc:
            return {"ok": False, "error_code": "PROJECT_BUSY", "error_message": str(exc)}

        if existing_job is not None:
            # Idempotent hit: wait if requested and still running
            if wait_s > 0 and existing_job["status"] not in TERMINAL_STATES:
                return await self.status(
                    existing_job["job_id"],
                    after_revision=existing_job["revision"],
                    wait_seconds=wait_s,
                    progress_cb=progress_cb,
                )
            return {"ok": True, "idempotent_replay": True, **self._format_job_brief(existing_job)}

        # Slot is now held by (project.normalized_root, job_id); must release on error!
        try:
            task_dir = cfg.tasks_dir / task_id
            log_dir = task_dir / "logs" / job_id
            codex_jsonl = log_dir / "codex.jsonl"
            codex_stderr = log_dir / "codex.stderr.log"

            model_used = model or "codex-default"

            if not is_continue:
                log_dir.mkdir(parents=True, exist_ok=True)
                if effective_mode == "read_only":
                    baseline_dir = project.root_dir
                    workspace_dir = project.root_dir
                    manifest = []
                    b_hash = "read_only"
                else:
                    baseline_dir, workspace_dir, manifest, b_hash = create_task_dirs(project, task_dir)
                job = self.db.register_new_task_and_job(
                    request_id=request_id,
                    payload_hash=payload_hash,
                    task_id=task_id,
                    project_id=project_id,
                    normalized_root=project.normalized_root,
                    baseline_dir=str(baseline_dir),
                    workspace_dir=str(workspace_dir),
                    baseline_hash=b_hash,
                    baseline_manifest=manifest,
                    job_id=job_id,
                    codex_log_path=str(codex_jsonl),
                    codex_stderr_path=str(codex_stderr),
                    model_used=model_used,
                    reasoning_effort=effort,
                )
                self._invalidate_storage_cache()
                round_index = 1
                thread_id = None
            else:
                task = self.db.get_task(task_id)
                assert task is not None
                prev_job = self.db.get_job(str(payload["previous_job_id"]))
                if prev_job is None or prev_job["task_id"] != task_id:
                    raise ConfigError("previous_job_id does not belong to task_id.")
                workspace_dir = Path(task["workspace_dir"])
                if not workspace_dir.is_dir() or is_reparse_point(workspace_dir):
                    raise ConfigError(f"Task workspace directory is missing or invalid: {workspace_dir}")
                if effective_mode != "read_only":
                    # Check workspace snapshot drift against expected_snapshot_id
                    cur_recs = scan_directory(workspace_dir, project.ignore_patterns)
                    cur_snap_id = manifest_hash(cur_recs)
                    if cur_snap_id != str(payload["expected_snapshot_id"]):
                        raise SnapshotDriftError(
                            f"Workspace snapshot drifted (expected {payload['expected_snapshot_id']}, got {cur_snap_id})."
                        )
                thread_id = task.get("thread_id") or None
                existing_jobs = self.db.list_jobs_for_task(task_id)
                round_index = len(existing_jobs) + 1
                log_dir.mkdir(parents=True, exist_ok=True)
                job = self.db.register_continue_job(
                    request_id=request_id,
                    payload_hash=payload_hash,
                    task_id=task_id,
                    project_id=project_id,
                    job_id=job_id,
                    round_index=round_index,
                    codex_log_path=str(codex_jsonl),
                    codex_stderr_path=str(codex_stderr),
                    model_used=model_used,
                    reasoning_effort=effort,
                )
        except SnapshotDriftError as exc:
            self.db.release_project_slot(project.normalized_root, job_id)
            return {"ok": False, "error_code": "STALE_SNAPSHOT", "error_message": str(exc)}
        except Exception as exc:
            self.db.release_project_slot(project.normalized_root, job_id)
            return {"ok": False, "error_code": "PREPARE_FAILED", "error_message": str(exc)}

        self.db.update_job_telemetry(job_id, {"mode": effective_mode})
        bg = asyncio.create_task(
            self._run_job(
                project=project,
                task_id=task_id,
                job_id=job_id,
                payload=payload,
                is_continue=is_continue,
                thread_id=thread_id,
                cfg=cfg,
                model_override=model,
                reasoning_effort_override=effort,
                timeout_s=timeout_s,
                idle_timeout_s=idle_timeout_s,
                mode=effective_mode,
                images=tuple(images),
                service_tier=service_tier,
                ephemeral=ephemeral,
            )
        )
        self._bg_tasks[job_id] = bg

        if wait_s > 0:
            return await self.status(job_id, after_revision=None, wait_seconds=wait_s, progress_cb=progress_cb)
        return {"ok": True, **self._format_job_brief(job)}

    async def status(
        self,
        job_id: str,
        *,
        after_revision: int | None = None,
        wait_seconds: int | float | None = None,
        progress_cb: Callable[[int, str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if job is None:
            return {"ok": False, "error_code": "JOB_NOT_FOUND", "error_message": f"Unknown job_id: {job_id}"}

        wait_s = self._clamp_wait(wait_seconds)
        if wait_s > 0 and job["status"] not in TERMINAL_STATES:
            if after_revision is None or job["revision"] == after_revision:
                cond = self._cond(job_id)
                deadline = time.monotonic() + wait_s
                last_reported = (int(job.get("step_count") or 0), str(job.get("phase_detail") or ""))
                self._cond_waiters[job_id] = self._cond_waiters.get(job_id, 0) + 1
                try:
                    async with cond:
                        while True:
                            job = self.db.get_job(job_id)
                            assert job is not None
                            if job["status"] in TERMINAL_STATES:
                                break
                            if after_revision is not None and job["revision"] != after_revision:
                                break
                            cur_prog = (int(job.get("step_count") or 0), str(job.get("phase_detail") or job.get("phase") or ""))
                            if progress_cb is not None and cur_prog != last_reported:
                                last_reported = cur_prog
                                with suppress(Exception):
                                    await progress_cb(cur_prog[0], cur_prog[1])
                            rem = deadline - time.monotonic()
                            if rem <= 0:
                                break
                            try:
                                await asyncio.wait_for(cond.wait(), timeout=rem)
                            except asyncio.TimeoutError:
                                break
                finally:
                    left = self._cond_waiters.get(job_id, 1) - 1
                    if left <= 0:
                        self._cond_waiters.pop(job_id, None)
                        latest_chk = self.db.get_job(job_id)
                        if latest_chk is not None and latest_chk["status"] in TERMINAL_STATES:
                            self._conditions.pop(job_id, None)
                    else:
                        self._cond_waiters[job_id] = left

        job = self.db.get_job(job_id)
        assert job is not None
        return {"ok": True, **self._format_job_brief(job)}

    async def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if job is None:
            return {"ok": False, "error_code": "JOB_NOT_FOUND", "error_message": f"Unknown job_id: {job_id}"}
        if job["status"] in TERMINAL_STATES:
            return {"ok": True, **self._format_job_brief(job)}

        self._cancelled_jobs.add(job_id)
        await self._update_and_notify(job_id, status="cancelling", phase="cancelling")

        proc = self._active_procs.get(job_id)
        if proc is not None and job_id not in self._codex_jobs:
            exited = await asyncio.to_thread(proc.terminate_tree, 2.5)
            if not exited:
                task = self.db.get_task(job["task_id"])
                if task:
                    self.db.quarantine_project(
                        task["normalized_root"],
                        task["project_id"],
                        "PROCESS_UNCONFIRMED",
                        job_id,
                    )
                updated = await self._update_and_notify(
                    job_id,
                    status="failed",
                    phase="failed",
                    error_code="PROCESS_UNCONFIRMED",
                    error_message="Failed to confirm child process tree exit on cancel; project quarantined.",
                )
                return {"ok": False, **self._format_job_brief(updated)}

        bg = self._bg_tasks.get(job_id)
        if bg is not None and not bg.done():
            try:
                await asyncio.wait_for(asyncio.shield(bg), timeout=5.0)
            except Exception:
                pass

        latest = self.db.get_job(job_id)
        assert latest is not None
        return {"ok": True, **self._format_job_brief(latest)}

    async def read_result(
        self,
        job_id: str,
        *,
        entry_id: str | None = None,
        include_diff: bool = True,
        include_log_tail: bool = False,
        tail_lines: int = 80,
    ) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if job is None:
            return {"ok": False, "error_code": "JOB_NOT_FOUND", "error_message": f"Unknown job_id: {job_id}"}

        task = self.db.get_task(job["task_id"])
        assert task is not None
        brief = self._format_job_brief(job)
        out: dict[str, Any] = {
            "ok": True,
            **brief,
            "baseline_hash": task["baseline_hash"],
            "workspace_dir": task["workspace_dir"],
            "thread_id": task.get("thread_id"),
            "verification": json.loads(job["verification_json"]) if job.get("verification_json") else None,
        }

        snap = _load_job_snapshot(job.get("snapshot_path"))
        if snap is not None:
            if entry_id is not None:
                matched = [e for e in snap.get("entries", []) if e["entry_id"] == entry_id]
                if not matched:
                    return {
                        "ok": False,
                        "error_code": "ENTRY_NOT_FOUND",
                        "error_message": f"entry_id {entry_id!r} not found in snapshot for job {job_id}.",
                    }
                entry_obj = dict(matched[0])
                diff_bytes = entry_obj.get("diff", "").encode("utf-8")
                if len(diff_bytes) > self.cfg.max_result_bytes:
                    entry_obj["diff"] = diff_bytes[: self.cfg.max_result_bytes].decode("utf-8", errors="ignore")
                    entry_obj["truncated"] = True
                else:
                    entry_obj["truncated"] = False
                out["entry"] = entry_obj
            else:
                out["changes"] = {
                    "snapshot_id": snap["snapshot_id"],
                    "added": snap["added"],
                    "modified": snap["modified"],
                    "deleted": snap["deleted"],
                    "out_of_scope": snap["out_of_scope"],
                    "total_changed": snap["total_changed"],
                    "entries": [
                        {
                            "entry_id": e["entry_id"],
                            "rel_path": e["rel_path"],
                            "change_type": e["change_type"],
                            "is_binary": e["is_binary"],
                            "in_scope": e["in_scope"],
                            "workspace_size": e["workspace_size"],
                        }
                        for e in snap.get("entries", [])
                    ],
                }
                if include_diff:
                    combined = []
                    used = 0
                    truncated = False
                    for e in snap.get("entries", []):
                        piece = f"--- {e['entry_id']} ({e['change_type']}) {e['rel_path']} ---\n{e.get('diff', '')}\n"
                        b = piece.encode("utf-8")
                        if used + len(b) > self.cfg.max_result_bytes:
                            remaining = max(0, self.cfg.max_result_bytes - used)
                            combined.append(b[:remaining].decode("utf-8", errors="ignore"))
                            truncated = True
                            break
                        combined.append(piece)
                        used += len(b)
                    out["diff_preview"] = "".join(combined)
                    out["truncated"] = truncated

        if include_log_tail:
            out["codex_stderr_tail"] = _tail_text(Path(job["codex_stderr_path"]), max_lines=tail_lines)
            out["codex_jsonl_tail"] = _tail_text(Path(job["codex_log_path"]), max_lines=tail_lines)

        return out

    async def _wait_codex_with_progress(
        self,
        job_id: str,
        codex_proc: ManagedProcess,
        stdout_jsonl: Path,
        stderr_log: Path,
        workspace_dir: Path,
        wall_timeout_s: float,
        idle_timeout_s: float,
        *,
        initial_thread_id: str | None = None,
        mode: str = "write",
    ) -> tuple[int | None, str | None, dict[str, Any]]:
        start_t = last_activity = time.monotonic()
        stdout_offset = stderr_size = step_count = 0
        partial = b""
        last_write = float("-inf")
        last_notify = float("-inf")
        last_ctx_probe = float("-inf")
        last_rollout_probe = float("-inf")
        phase_detail = last_event_at = None
        detail_written = False
        pending = False
        ttft_s: float | None = None
        active_thread_id = initial_thread_id
        prev_rollout_sig: tuple[int, int] | None = None
        live_steps: list[dict[str, Any]] = []
        context_window: dict[str, Any] | None = None
        codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))

        while True:
            rc = codex_proc.poll()
            data, new_stderr_size = await asyncio.to_thread(
                _read_codex_log_growth, stdout_jsonl, stderr_log, stdout_offset
            )
            now = time.monotonic()
            if data or new_stderr_size > stderr_size:
                last_activity = now
            stderr_size = new_stderr_size
            step_bumped = False
            if data:
                stdout_offset += len(data)
                *lines, partial = (partial + data).split(b"\n")
                for line in lines:
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    ev_type = event.get("type")
                    if ev_type == "thread.started" and isinstance(event.get("thread_id"), str) and event["thread_id"]:
                        active_thread_id = event["thread_id"]
                    if ttft_s is None and ev_type in ("item.started", "item.completed", "turn.completed"):
                        ttft_s = round(max(0.01, now - start_t), 2)
                    detail, is_step = summarize_jsonl_event(event, workspace_dir)
                    phase_detail = detail or phase_detail
                    if is_step:
                        step_count += 1
                        step_bumped = True
                    last_event_at = utc_now()
                    pending = True
                    if ev_type in ("thread.started", "turn.started", "item.completed"):
                        step_obj = parse_live_step_event(event, elapsed_s=now - start_t)
                        if step_obj:
                            live_steps.append(step_obj)
                            if len(live_steps) > 40:
                                live_steps = live_steps[-40:]

            stop = None
            if job_id in self._cancelled_jobs or self._shutting_down:
                stop = "cancelled"
            elif rc is None:
                wall_deadline = start_t + wall_timeout_s
                idle_deadline = last_activity + idle_timeout_s if idle_timeout_s > 0 else float("inf")
                if active_thread_id and prev_rollout_sig is None and (now - last_rollout_probe) >= 1.5:
                    last_rollout_probe = now
                    _, prev_rollout_sig = await asyncio.to_thread(
                        has_rollout_activity, codex_home, active_thread_id, None
                    )
                if now >= min(wall_deadline, idle_deadline):
                    if idle_deadline < wall_deadline:
                        if active_thread_id and (now - last_rollout_probe) >= 1.0:
                            last_rollout_probe = now
                            active_now, prev_rollout_sig = await asyncio.to_thread(
                                has_rollout_activity, codex_home, active_thread_id, prev_rollout_sig
                            )
                            if active_now:
                                last_activity = now
                                idle_deadline = last_activity + idle_timeout_s
                        if now >= min(wall_deadline, idle_deadline):
                            stop = "idle" if idle_deadline < wall_deadline else "wall"
                    else:
                        stop = "wall"

            if active_thread_id and (now - last_ctx_probe) >= 4.0:
                last_ctx_probe = now
                probed_ctx = await asyncio.to_thread(read_rollout_context_window, codex_home, active_thread_id)
                if probed_ctx is not None:
                    context_window = probed_ctx

            if pending and (
                rc is not None or stop or now - last_write >= 1.0 or (phase_detail and not detail_written)
            ):
                telemetry_snap = json.dumps(
                    {
                        "mode": mode,
                        "live_steps": live_steps,
                        "ttft_s": ttft_s,
                        "context_window": context_window,
                    },
                    ensure_ascii=False,
                )
                self.db.update_job_progress(
                    job_id,
                    phase_detail=phase_detail,
                    step_count=step_count,
                    last_event_at=last_event_at,
                    telemetry_json=telemetry_snap,
                )
                pending = False
                last_write = now
                detail_written = phase_detail is not None
                if step_bumped and (now - last_notify >= 1.0):
                    last_notify = now
                    await self._notify_job(job_id)

            if rc is not None or stop:
                return rc, stop, {
                    "mode": mode,
                    "live_steps": live_steps,
                    "ttft_s": ttft_s,
                    "context_window": context_window,
                    "active_thread_id": active_thread_id,
                }
            await asyncio.sleep(0.2)

    @staticmethod
    def _build_prev_evidence(prev_job: dict[str, Any] | None) -> str | None:
        if not prev_job:
            return None
        lines: list[str] = []
        verif_raw = prev_job.get("verification_json")
        if verif_raw:
            with suppress(ValueError, TypeError):
                verif = json.loads(verif_raw)
                for chk in verif.get("checks") or []:
                    if chk.get("status") in ("failed", "timed_out"):
                        tail = redact_text(str(chk.get("output_tail") or ""))[-1000:].strip()
                        lines.append(
                            f"- 自检 `{chk.get('check_id')}` 失败（exit={chk.get('exit_code')}）：\n{tail}"
                        )
        snap = _load_job_snapshot(prev_job.get("snapshot_path"))
        if snap and snap.get("out_of_scope"):
            oos = [str(p) for p in snap["out_of_scope"][:12]]
            lines.append(f"- 上轮存在越界文件（请避免改动或说明原因）：{', '.join(oos)}")
        if not lines:
            return None
        return "\n".join(lines)[:2048]

    async def _run_job(
        self,
        *,
        project: ProjectConfig,
        task_id: str,
        job_id: str,
        payload: dict[str, Any],
        is_continue: bool,
        thread_id: str | None,
        cfg: BridgeConfig,
        model_override: str | None,
        reasoning_effort_override: str | None,
        timeout_s: float,
        idle_timeout_s: float,
        mode: str = "write",
        images: tuple[str, ...] = (),
        service_tier: str | None = None,
        ephemeral: bool = False,
    ) -> None:
        task = self.db.get_task(task_id)
        assert task is not None
        task_dir = cfg.tasks_dir / task_id
        baseline_dir = Path(task["baseline_dir"])
        workspace_dir = Path(task["workspace_dir"])
        log_dir = task_dir / "logs" / job_id
        snap_path = task_dir / "snapshots" / f"{job_id}.json"

        stdout_jsonl = log_dir / "codex.jsonl"
        stderr_log = log_dir / "codex.stderr.log"
        allowed_paths = payload.get("allowed_paths")
        forbidden_paths = payload.get("forbidden_paths")
        extra_checks = list(payload.get("extra_check_ids") or [])
        all_checks = list(dict.fromkeys([*project.required_checks, *extra_checks]))

        job_t0 = time.monotonic()
        prep_s = 0.0
        codex_s = 0.0
        verify_s = 0.0
        release_lock = True

        def _assemble_telemetry(
            *,
            live_info: dict[str, Any] | None = None,
            parsed_obj: Any = None,
        ) -> str:
            usage = getattr(parsed_obj, "usage", None) if parsed_obj is not None else None
            in_tok = int((usage or {}).get("input_tokens") or 0)
            cached_tok = int((usage or {}).get("cached_input_tokens") or 0)
            info = live_info or {}
            ctx_win = info.get("context_window")
            active_tid = (getattr(parsed_obj, "thread_id", None) if parsed_obj else None) or info.get("active_thread_id") or thread_id
            if ctx_win is None and active_tid:
                codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
                ctx_win = read_rollout_context_window(codex_home, active_tid)
            parsed_steps = getattr(parsed_obj, "live_steps", None) or []
            steps_out = (info.get("live_steps") or parsed_steps)[-40:]
            payload_obj = {
                "mode": mode,
                "phase_timings": {
                    "prep_s": round(prep_s, 2),
                    "codex_s": round(codex_s, 2),
                    "ttft_s": info.get("ttft_s"),
                    "verify_s": round(verify_s, 2),
                },
                "live_steps": steps_out,
                "tool_mix": getattr(parsed_obj, "tool_counts", None) or {},
                "warnings": (getattr(parsed_obj, "warnings", None) or [])[:20],
                "context_window": ctx_win,
                "cache_miss_anomaly": bool(in_tok >= 20_000 and cached_tok == 0),
            }
            return json.dumps(payload_obj, ensure_ascii=False)

        try:
            if job_id in self._cancelled_jobs or self._shutting_down:
                await self._update_and_notify(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    telemetry_json=_assemble_telemetry(),
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            # Optional fixed prep commands (first round write mode only)
            if not is_continue and mode != "read_only" and project.prep_commands:
                prep_t0 = time.monotonic()
                await self._update_and_notify(job_id, status="running", phase="preparing")
                for idx, cmd in enumerate(project.prep_commands):
                    p_in = log_dir / f"prep_{idx}.stdin"
                    p_out = log_dir / f"prep_{idx}.stdout.log"
                    p_err = log_dir / f"prep_{idx}.stderr.log"
                    p_in.write_text("", encoding="utf-8")
                    prep_proc = ManagedProcess(cmd, workspace_dir, p_in, p_out, p_err)
                    self._active_procs[job_id] = prep_proc
                    try:
                        prep_proc.start()
                        rc = await asyncio.to_thread(prep_proc.wait, 120.0)
                        if rc is None:
                            prep_s = time.monotonic() - prep_t0
                            await asyncio.to_thread(prep_proc.terminate_tree, 2.0)
                            await self._update_and_notify(
                                job_id,
                                status="failed",
                                phase="failed",
                                error_code="PREP_TIMED_OUT",
                                error_message=f"Prep command timed out: {cmd}",
                                telemetry_json=_assemble_telemetry(),
                                elapsed_seconds=round(time.monotonic() - job_t0, 2),
                            )
                            return
                        if rc != 0:
                            prep_s = time.monotonic() - prep_t0
                            await self._update_and_notify(
                                job_id,
                                status="failed",
                                phase="failed",
                                error_code="PREP_FAILED",
                                error_message=f"Prep command failed (exit={rc}): {_tail_text(p_err, 30, 2048)}",
                                telemetry_json=_assemble_telemetry(),
                                elapsed_seconds=round(time.monotonic() - job_t0, 2),
                            )
                            return
                    finally:
                        self._active_procs.pop(job_id, None)
                prep_s = time.monotonic() - prep_t0

            if job_id in self._cancelled_jobs or self._shutting_down:
                await self._update_and_notify(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    telemetry_json=_assemble_telemetry(),
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            # Gather workspace rules/git context on Round 1 or failed check/scope evidence on continue
            ws_context = None
            prev_evidence = None
            if not is_continue:
                ws_context = await asyncio.to_thread(
                    collect_workspace_context_pack, workspace_dir, project.checks, redactor=redact_text
                )
            elif payload.get("previous_job_id"):
                prev_job = self.db.get_job(str(payload["previous_job_id"]))
                prev_evidence = self._build_prev_evidence(prev_job)

            prompt_spec = dict(payload)
            prompt_spec["mode"] = mode
            prompt_text = build_task_prompt(
                prompt_spec,
                is_continue=is_continue,
                project_instructions=project.custom_instructions,
                workspace_context=ws_context,
                prev_evidence=prev_evidence,
            )
            codex_t0 = time.monotonic()
            codex_proc = create_codex_process(
                cfg,
                workspace_dir=workspace_dir,
                prompt_text=prompt_text,
                stdin_file=log_dir / "codex.stdin.txt",
                stdout_jsonl=stdout_jsonl,
                stderr_log=stderr_log,
                thread_id=thread_id,
                model_override=model_override,
                reasoning_effort_override=reasoning_effort_override,
                sandbox_mode="read-only" if mode == "read_only" else "workspace-write",
                images=images,
                service_tier=service_tier,
                ephemeral=ephemeral,
            )
            self._active_procs[job_id] = codex_proc
            pid = codex_proc.start()
            self._codex_jobs.add(job_id)
            await self._update_and_notify(job_id, status="running", phase="running", pid=pid)

            rc, stop, live_info = await self._wait_codex_with_progress(
                job_id,
                codex_proc,
                stdout_jsonl,
                stderr_log,
                workspace_dir,
                timeout_s,
                idle_timeout_s,
                initial_thread_id=thread_id,
                mode=mode,
            )
            codex_s = time.monotonic() - codex_t0
            if rc is None:
                exited = await asyncio.to_thread(codex_proc.terminate_tree, 2.5)
                if not exited:
                    self.db.quarantine_project(
                        project.normalized_root, project.project_id, "PROCESS_UNCONFIRMED", job_id
                    )
                    release_lock = False
                    self._codex_jobs.discard(job_id)
                    await self._update_and_notify(
                        job_id,
                        status="failed",
                        phase="failed",
                        error_code="PROCESS_UNCONFIRMED",
                        error_message="Could not confirm Codex process tree termination; project quarantined.",
                        telemetry_json=_assemble_telemetry(live_info=live_info),
                        elapsed_seconds=round(time.monotonic() - job_t0, 2),
                    )
                    return

            self._active_procs.pop(job_id, None)
            self._codex_jobs.discard(job_id)

            parsed = parse_codex_jsonl(stdout_jsonl)
            if parsed.thread_id:
                self.db.update_task(task_id, thread_id=parsed.thread_id)

            snap = None
            snap_id_val: str | None = None
            snap_path_val: str | None = None
            if mode != "read_only":
                snap = await asyncio.to_thread(
                    compute_snapshot,
                    baseline_dir,
                    workspace_dir,
                    project.ignore_patterns,
                    allowed_paths,
                    forbidden_paths,
                )
                save_snapshot(snap_path, snap)
                snap_id_val = snap["snapshot_id"]
                snap_path_val = str(snap_path)
                self.db.update_task(task_id, latest_snapshot_id=snap_id_val)

            if stop == "cancelled" or job_id in self._cancelled_jobs or self._shutting_down:
                await self._update_and_notify(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    snapshot_id=snap_id_val,
                    snapshot_path=snap_path_val,
                    usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                    telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                    summary=parsed.last_message,
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            if stop in ("idle", "wall"):
                await self._update_and_notify(
                    job_id,
                    status="timed_out",
                    phase="timed_out",
                    error_code="IDLE_TIMED_OUT" if stop == "idle" else "TIMED_OUT",
                    error_message=(
                        f"Codex emitted no output for {idle_timeout_s:g}s."
                        if stop == "idle"
                        else f"Codex exceeded {timeout_s:g}s execution deadline."
                    ),
                    snapshot_id=snap_id_val,
                    snapshot_path=snap_path_val,
                    usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                    telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                    summary=parsed.last_message,
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            if rc != 0 or not parsed.turn_completed or parsed.turn_failed_msg:
                stderr_text = stderr_log.read_text(encoding="utf-8", errors="replace")
                err_code, err_msg, retry_after = classify_codex_failure(
                    rc, parsed, stderr_text, configured_exe=cfg.codex_exe
                )
                await self._update_and_notify(
                    job_id,
                    status="failed",
                    phase="failed",
                    error_code=err_code,
                    error_message=err_msg,
                    retry_after_seconds=retry_after,
                    snapshot_id=snap_id_val,
                    snapshot_path=snap_path_val,
                    usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                    telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                    summary=parsed.last_message,
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            if mode == "read_only":
                await self._update_and_notify(
                    job_id,
                    status="completed",
                    phase="completed",
                    verification_status="skipped",
                    usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                    telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                    summary=parsed.last_message,
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            # Run independent verification checks
            assert snap is not None
            await self._update_and_notify(
                job_id,
                phase="verifying",
                snapshot_id=snap["snapshot_id"],
                snapshot_path=str(snap_path),
                usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                summary=parsed.last_message,
            )

            ver_t0 = time.monotonic()
            verif = await asyncio.to_thread(
                run_registered_checks,
                project=project,
                workspace_dir=workspace_dir,
                check_ids=all_checks,
                logs_dir=log_dir,
                pre_snapshot_id=snap["snapshot_id"],
                active_procs=self._active_procs,
                job_id=job_id,
                is_cancelled_cb=lambda: job_id in self._cancelled_jobs or self._shutting_down,
            )
            verify_s = time.monotonic() - ver_t0

            if job_id in self._cancelled_jobs or self._shutting_down:
                await self._update_and_notify(
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    verification_status="cancelled",
                    verification_json=json.dumps(verif, ensure_ascii=False),
                    telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                    elapsed_seconds=round(time.monotonic() - job_t0, 2),
                )
                return

            # Recompute snapshot if checks modified files (invalidated_drift)
            final_snap_id = verif["post_snapshot_id"]
            if verif["invalidated_drift"]:
                snap = await asyncio.to_thread(
                    compute_snapshot,
                    baseline_dir,
                    workspace_dir,
                    project.ignore_patterns,
                    allowed_paths,
                    forbidden_paths,
                )
                save_snapshot(snap_path, snap)
                final_snap_id = snap["snapshot_id"]
                self.db.update_task(task_id, latest_snapshot_id=final_snap_id)

            await self._update_and_notify(
                job_id,
                status="completed",
                phase="completed",
                snapshot_id=final_snap_id,
                snapshot_path=str(snap_path),
                verification_status=verif["status"],
                verification_json=json.dumps(verif, ensure_ascii=False),
                usage_json=json.dumps(parsed.usage) if parsed.usage else None,
                telemetry_json=_assemble_telemetry(live_info=live_info, parsed_obj=parsed),
                summary=parsed.last_message,
                elapsed_seconds=round(time.monotonic() - job_t0, 2),
            )
        except Exception as exc:
            await self._update_and_notify(
                job_id,
                status="failed",
                phase="failed",
                error_code="CODEX_NOT_FOUND" if isinstance(exc, CodexExecutableNotFound) else "INTERNAL_BRIDGE_ERROR",
                error_message=redact_text(str(exc)),
                telemetry_json=_assemble_telemetry(),
                elapsed_seconds=round(time.monotonic() - job_t0, 2),
            )
        finally:
            self._invalidate_storage_cache()
            active = self._active_procs.pop(job_id, None)
            if job_id in self._codex_jobs:
                self._codex_jobs.discard(job_id)
                if active is not None and not await asyncio.to_thread(active.terminate_tree, 2.5):
                    self.db.quarantine_project(
                        project.normalized_root, project.project_id, "PROCESS_UNCONFIRMED", job_id
                    )
                    release_lock = False
            self._cancelled_jobs.discard(job_id)
            self._bg_tasks.pop(job_id, None)
            if release_lock:
                self.db.release_project_slot(project.normalized_root, job_id)

    async def shutdown(self) -> None:
        """Stop accepting jobs, terminate all active child process trees, and wait for cleanup."""
        self._shutting_down = True
        for jid, proc in list(self._active_procs.items()):
            self._cancelled_jobs.add(jid)
            if jid not in self._codex_jobs:
                await asyncio.to_thread(proc.terminate_tree, 2.0)

        for jid, bg in list(self._bg_tasks.items()):
            if not bg.done():
                try:
                    await asyncio.wait_for(asyncio.shield(bg), timeout=4.0)
                except Exception:
                    pass

    @staticmethod
    def _discover_available_models() -> list[dict[str, Any]]:
        """Read-only parse of local Codex models_cache.json (never touches auth.json)."""
        codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        cache_path = codex_home / "models_cache.json"
        if not cache_path.exists():
            return []
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        models = raw.get("models")
        if not isinstance(models, list):
            return []
        visible = [m for m in models if isinstance(m, dict) and m.get("visibility") == "list" and m.get("slug")]
        visible.sort(key=lambda m: int(m.get("priority") or 999))
        return [
            {
                "slug": str(m["slug"]),
                "display_name": str(m.get("display_name") or m["slug"]),
                "description": str(m.get("description") or ""),
                "default_reasoning_level": str(m.get("default_reasoning_level") or "medium"),
                "efforts": [
                    str(lvl["effort"])
                    for lvl in (m.get("supported_reasoning_levels") or [])
                    if isinstance(lvl, dict) and lvl.get("effort")
                ],
            }
            for m in visible
        ]

    def _read_antigravity_quota_snapshot(self, *, now_epoch: float, force_refresh: bool = False) -> dict[str, Any]:
        """Read Antigravity quota via official `agy usage --json` CLI or local snapshots, enriched with local DB."""
        snap = read_antigravity_quota_snapshot(
            now_epoch=now_epoch,
            mirror_dir=self.cfg.data_dir / "agy_mirror",
            allow_agy_cli=True,
            force_refresh=force_refresh,
        )
        if snap.get("available"):
            snap = enrich_antigravity_snapshot_with_local_db(
                snap,
                now_epoch=now_epoch,
                cache_dir=self.cfg.data_dir,
            )
        return snap

    @staticmethod
    def _read_codex_quota_snapshot() -> dict[str, Any]:
        """Passive bounded-tail scan of official Codex CLI local rollout JSONL logs (never reads auth.json)."""
        codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        sessions_dir = codex_home / "sessions"
        try:
            if not sessions_dir.exists() or not sessions_dir.is_dir():
                return {"available": False, "reason": "未检测到本地 Codex 运行日志目录"}
        except OSError as exc:
            return {"available": False, "reason": f"无法访问本地日志目录：{exc}"}

        latest_snap, collected = read_recent_rate_limit_samples(codex_home, max_files=8)
        if not latest_snap:
            rollout_files = find_recent_rollout_files(codex_home, limit=1)
            if not rollout_files:
                return {"available": False, "reason": "本机尚未产生 Codex 对话日志，运行一次任务后即可显示"}
            return {"available": False, "reason": "近期 Codex 日志中暂未包含额度字段"}

        now_epoch = time.time()
        rl = latest_snap["rate_limits"]

        def _fmt_win(w: Any) -> dict[str, Any] | None:
            if not isinstance(w, dict):
                return None
            used = w.get("used_percent")
            used_f = round(max(0.0, min(100.0, float(used))), 1) if isinstance(used, (int, float)) else 0.0
            rem_f = round(max(0.0, min(100.0, 100.0 - used_f)), 1)
            mins = w.get("window_minutes")
            resets = w.get("resets_at")
            resets_f = float(resets) if isinstance(resets, (int, float)) else None
            is_stale = bool(resets_f is not None and resets_f <= now_epoch)
            return {
                "used_percent": used_f,
                "remaining_percent": rem_f,
                "window_minutes": int(mins) if isinstance(mins, (int, float)) else None,
                "resets_at": resets_f,
                "is_stale": is_stale,
            }

        credits_raw = rl.get("credits") or {}
        return {
            "available": True,
            "source_file": Path(str(latest_snap["source_file"])).name,
            "source_timestamp": latest_snap.get("source_timestamp") or utc_now(),
            "plan_type": rl.get("plan_type"),
            "limit_id": rl.get("limit_id"),
            "primary": _fmt_win(rl.get("primary")),
            "secondary": _fmt_win(rl.get("secondary")),
            "credits": {
                "has_credits": bool(credits_raw.get("has_credits")),
                "unlimited": bool(credits_raw.get("unlimited")),
                "balance": credits_raw.get("balance"),
            }
            if isinstance(credits_raw, dict)
            else None,
            "_raw_samples": collected,
        }

    def _enrich_codex_quota(
        self,
        codex_snap: Any,
        all_metrics: list[dict[str, Any]],
        effective_pricing: dict[str, dict[str, float]],
        fallback_model: str,
    ) -> Any:
        if not isinstance(codex_snap, dict):
            return codex_snap
        raw_samples = codex_snap.pop("_raw_samples", [])
        if not codex_snap.get("available"):
            return codex_snap

        now_epoch = time.time()
        for smp in raw_samples:
            wname = str(smp.get("window_name") or "")
            if wname in ("5h", "7d"):
                self.db.record_quota_sample(
                    "codex",
                    "default",
                    wname,
                    used_percent=smp.get("used_percent"),
                    remaining_percent=smp.get("remaining_percent"),
                    resets_at=str(int(smp["resets_at"])) if isinstance(smp.get("resets_at"), (int, float)) else None,
                    observed_at=smp.get("observed_at"),
                )

        for key, win_label, default_secs in (("primary", "5h", 18000), ("secondary", "7d", 604800)):
            w = codex_snap.get(key)
            if not isinstance(w, dict):
                continue
            used_pct = float(w.get("used_percent") or 0.0)
            rem_pct = float(w.get("remaining_percent") if w.get("remaining_percent") is not None else max(0.0, 100.0 - used_pct))
            w["remaining_percent"] = round(rem_pct, 1)
            resets_f = w.get("resets_at") if isinstance(w.get("resets_at"), (int, float)) else None
            win_secs = int(w.get("window_minutes") * 60) if isinstance(w.get("window_minutes"), (int, float)) and w["window_minutes"] > 0 else default_secs

            self.db.record_quota_sample(
                "codex",
                "default",
                win_label,
                used_percent=used_pct,
                remaining_percent=rem_pct,
                resets_at=str(int(resets_f)) if resets_f is not None else None,
                observed_at=codex_snap.get("source_timestamp") or utc_now(),
            )
            hist_rows = self.db.list_quota_samples("codex", "default", win_label, limit=60)
            curve: list[list[float]] = []
            used_pts: list[tuple[float, float]] = []
            for row in hist_rows:
                ep = _parse_iso_epoch(row.get("observed_at"))
                rem_v = row.get("remaining_percent")
                used_v = row.get("used_percent")
                if ep is not None and rem_v is not None and used_v is not None:
                    curve.append([int(ep * 1000), round(float(rem_v), 1)])
                    used_pts.append((ep, float(used_v)))
            burst = compute_burst_burn_meta(
                used_pts,
                rem_pct,
                resets_f,
                now_epoch,
                window_seconds=win_secs,
            )
            w["curve"] = curve[-24:]
            w["burn_pct_per_hour"] = burst["burn_pct_per_hour"]
            w["eta_seconds"] = burst["eta_seconds"]
            w["will_last_until_reset"] = burst["will_last_until_reset"]

            # Estimate 100%-capacity calibration from Bridge observed jobs in current active window
            if not w.get("is_stale") and used_pct >= 4.0:
                cycle_start = (resets_f - win_secs) if resets_f is not None else (now_epoch - win_secs)
                win_tok = 0
                win_cost = 0.0
                for jm in all_metrics:
                    ep = _parse_iso_epoch(jm.get("started_at"))
                    if ep is None or ep < cycle_start:
                        continue
                    u_raw = jm.get("usage_json")
                    if not u_raw:
                        continue
                    with suppress(ValueError, TypeError):
                        u_obj = json.loads(u_raw)
                        win_tok += int(u_obj.get("input_tokens") or 0) + int(u_obj.get("output_tokens") or 0)
                        c_info = self._calculate_cost(
                            str(jm.get("model_used") or fallback_model), u_obj, effective_pricing
                        )
                        win_cost += c_info["cost_usd"]
                if win_tok > 0 or win_cost > 0.0:
                    scale = 100.0 / used_pct
                    est_tok = round(win_tok * scale) if win_tok > 0 else None
                    est_usd = round(win_cost * scale, 2) if win_cost > 0.0 else None
                    rem_frac = max(0.0, min(1.0, rem_pct / 100.0))
                    w["calibration"] = {
                        "estimate_tokens": est_tok,
                        "estimate_usd": est_usd,
                        "remaining_tokens": round(est_tok * rem_frac) if est_tok is not None else None,
                        "remaining_usd": round(est_usd * rem_frac, 2) if est_usd is not None else None,
                        "confidence": "high" if used_pct >= 20.0 else ("medium" if used_pct >= 8.0 else "low"),
                    }

        # Estimate remaining Codex runs per reasoning effort
        effort_costs: dict[str, list[float]] = {e: [] for e in ("low", "medium", "high", "xhigh")}
        for jm in all_metrics:
            eff = str(jm.get("reasoning_effort") or "medium").lower()
            if eff not in effort_costs or jm.get("status") != "completed" or not jm.get("usage_json"):
                continue
            with suppress(ValueError, TypeError):
                u_obj = json.loads(jm["usage_json"])
                c_info = self._calculate_cost(str(jm.get("model_used") or fallback_model), u_obj, effective_pricing)
                if c_info["cost_usd"] > 0:
                    effort_costs[eff].append(c_info["cost_usd"])

        p_w = codex_snap.get("primary") or {}
        s_w = codex_snap.get("secondary") or {}
        rem_candidates = [
            float(w["remaining_percent"])
            for w in (p_w, s_w)
            if isinstance(w, dict) and not w.get("is_stale") and w.get("remaining_percent") is not None
        ]
        bottleneck_rem_pct = min(rem_candidates) if rem_candidates else 100.0
        cal_rem_usd = (
            (p_w.get("calibration") or {}).get("remaining_usd")
            or (s_w.get("calibration") or {}).get("remaining_usd")
        )
        heuristic_pct_per_run = {"low": 0.8, "medium": 1.8, "high": 4.0, "xhigh": 7.5}
        runs_est: dict[str, int] = {}
        calibrated_any = False
        for eff, h_pct in heuristic_pct_per_run.items():
            samples = effort_costs[eff]
            if cal_rem_usd is not None and samples:
                med_cost = _percentile(samples, 0.5) or 0.0
                if med_cost > 0:
                    runs_est[eff] = max(0, int(cal_rem_usd // med_cost))
                    calibrated_any = True
                    continue
            runs_est[eff] = max(0, int(bottleneck_rem_pct // h_pct))
        codex_snap["estimated_runs_by_effort"] = runs_est
        codex_snap["estimated_basis"] = "calibrated" if calibrated_any else "heuristic"
        return codex_snap

    def _get_effective_pricing(self, available_models: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
        effective: dict[str, dict[str, float]] = {k: dict(v) for k, v in DEFAULT_MODEL_PRICING.items()}
        default_rate = dict(effective["default"])
        for m in available_models:
            slug = str(m.get("slug") or "").strip()
            if slug and slug not in effective:
                effective[slug] = dict(default_rate)
        for mname, rates in self.cfg.model_pricing.items():
            effective[mname] = {
                "input": float(rates.get("input", default_rate["input"])),
                "cached_input": float(rates.get("cached_input", default_rate["cached_input"])),
                "output": float(rates.get("output", default_rate["output"])),
            }
        return effective

    @staticmethod
    def _calculate_cost(
        model_name: str,
        usage: dict[str, Any] | None,
        effective_pricing: dict[str, dict[str, float]],
    ) -> dict[str, float]:
        if not usage:
            return {"cost_usd": 0.0, "saved_usd": 0.0}
        rates = effective_pricing.get(model_name) or effective_pricing.get("default") or DEFAULT_MODEL_PRICING["default"]
        in_tok = int(usage.get("input_tokens") or 0)
        cached_tok = min(in_tok, int(usage.get("cached_input_tokens") or 0))
        uncached_in = max(0, in_tok - cached_tok)
        out_tok = int(usage.get("output_tokens") or 0)
        in_rate = float(rates.get("input", 0.0))
        cached_rate = float(rates.get("cached_input", 0.0))
        out_rate = float(rates.get("output", 0.0))
        cost = (uncached_in * in_rate + cached_tok * cached_rate + out_tok * out_rate) / 1_000_000.0
        saved = (cached_tok * max(0.0, in_rate - cached_rate)) / 1_000_000.0
        return {"cost_usd": round(cost, 6), "saved_usd": round(saved, 6)}

    def _backup_dirs(self, tasks: dict[str, dict[str, Any]]) -> dict[Path, dict[str, Any] | None]:
        """List backup generations and identify their owning tasks where possible."""
        root = self.cfg.backups_dir.absolute()
        refs = {Path(t["backup_dir"]).absolute(): t for t in tasks.values() if t.get("backup_dir")}
        backups = {}
        for path in _storage_subdirs(root):
            owner = tasks.get(path.name.removesuffix("--versions"))
            if path in refs or (path / ROLLBACK_MANIFEST).is_file() or owner is None:
                backups[path] = refs.get(path, owner)
            else:
                for generation in _storage_subdirs(path):
                    backups[generation] = refs.get(generation, owner)
        return backups

    def _latest_project_backups(self, tasks: list[dict[str, Any]]) -> set[Path]:
        projects: dict[str, list[dict[str, Any]]] = {}
        for task in tasks:
            projects.setdefault(task["project_id"], []).append(task)
        protected = set()
        for project_id, project_tasks in projects.items():
            fallback = None
            project = self.cfg.projects.get(project_id)
            for row in self._project_backup_history(project_id, project_tasks):
                if project and project.normalized_root != row["normalized_root"]:
                    continue
                path = self._history_backup_path(row["backup_dir"])
                manifest = self._read_backup_manifest(path) if path is not None else None
                if path is not None and manifest is not None:
                    fallback = fallback or path
                    if not row["rolled_back_at"] and self._backup_can_restore(path, manifest):
                        fallback = path
                        break
            if fallback is not None:
                protected.add(fallback)
        return protected

    def get_storage_stats(self, *, force: bool = False) -> dict[str, int]:
        now_m = time.monotonic()
        if not force and self._storage_cache is not None:
            cached_t, cached_val = self._storage_cache
            if (now_m - cached_t) <= _STORAGE_CACHE_TTL_S:
                return dict(cached_val)
        tasks = {t["task_id"]: t for t in self.db.list_tasks()}
        active = self.db.active_task_ids()
        unconfirmed_roots = {
            q["normalized_root"] for q in self.db.list_quarantine() if q["reason"] == "PROCESS_UNCONFIRMED"
        }
        sandboxes = _storage_subdirs(self.cfg.tasks_dir)
        tasks_bytes = sum(_storage_bytes(path, skip_root_logs=True) for path in sandboxes)
        logs_bytes = sum(_storage_bytes(path / "logs") for path in sandboxes)
        backups_bytes = _storage_bytes(self.cfg.backups_dir)
        stats = {
            "tasks_bytes": tasks_bytes,
            "backups_bytes": backups_bytes,
            "logs_bytes": logs_bytes,
            "total_bytes": tasks_bytes + backups_bytes + logs_bytes,
            "task_sandbox_count": len(sandboxes),
            "reclaimable_sandbox_count": sum(
                path.name in tasks and path.name not in active
                and tasks[path.name]["normalized_root"] not in unconfirmed_roots
                for path in sandboxes
            ),
            "backup_count": len(self._backup_dirs(tasks)),
        }
        self._storage_cache = (now_m, stats)
        return dict(stats)

    def _prune_storage(self, mode: str) -> dict[str, Any]:
        tasks = {t["task_id"]: t for t in self.db.list_tasks()}
        active = self.db.active_task_ids()
        sandboxes = _storage_subdirs(self.cfg.tasks_dir.absolute())
        backups = self._backup_dirs(tasks) if mode == "prune_policy" and self.cfg.max_retained_backups else {}
        protected = self._latest_project_backups(list(tasks.values())) if backups else set()
        errors = []

        def remove(path: Path, task: dict[str, Any], root: Path, *, backup: bool = False) -> bool:
            try:
                with self.db.project_write_lock(task["normalized_root"]):
                    current = self.db.get_task(task["task_id"])
                    if current is None or any(
                        job["status"] not in TERMINAL_STATES for job in self.db.list_jobs_for_task(task["task_id"])
                    ):
                        return False
                    if any(
                        q["normalized_root"] == task["normalized_root"] and q["reason"] == "PROCESS_UNCONFIRMED"
                        for q in self.db.list_quarantine()
                    ):
                        return False
                    if mode == "applied" and not current.get("applied_at"):
                        return False
                    if backup:
                        latest = self._latest_project_backups([
                            t for t in self.db.list_tasks() if t["project_id"] == task["project_id"]
                        ])
                        if any(protected_path.is_relative_to(path) for protected_path in latest):
                            return False
                    path = resolve_within_root(root, str(path.relative_to(root)))
                    shutil.rmtree(path)
                    if backup and path.parent != root:
                        with suppress(OSError):
                            path.parent.rmdir()
                    return True
            except (ProjectBusyError, FileNotFoundError):
                return False
            except (ConfigError, OSError) as exc:
                errors.append(redact_text(str(exc)))
                return False

        task_candidates = [
            path for path in sandboxes if path.name in tasks and path.name not in active
            and (mode != "applied" or tasks[path.name].get("applied_at"))
        ]
        task_budget = len(task_candidates)
        if mode == "prune_policy":
            limit = self.cfg.max_retained_tasks
            task_budget = max(0, len(sandboxes) - limit) if limit else 0
        removed_tasks = 0
        for path in sorted(task_candidates, key=lambda p: (tasks[p.name]["created_at"], _storage_mtime(p), p.name)):
            if removed_tasks >= task_budget:
                break
            removed_tasks += remove(path, tasks[path.name], self.cfg.tasks_dir.absolute())

        backup_budget = max(0, len(backups) - self.cfg.max_retained_backups)
        removed_backups = 0
        for path in sorted(backups, key=_storage_mtime):
            if removed_backups >= backup_budget:
                break
            owner = backups[path]
            if owner and owner["task_id"] not in active and path not in protected:
                removed_backups += remove(path, owner, self.cfg.backups_dir.absolute(), backup=True)
        return {"removed_tasks": removed_tasks, "removed_backups": removed_backups, "errors": errors}

    def cleanup_storage(self, mode: str = "applied") -> dict[str, Any]:
        """Remove eligible task sandboxes and enforce backup retention on request."""
        if mode not in ("applied", "all_inactive", "prune_policy"):
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": "Unknown storage cleanup mode."}
        before_bytes = self.get_storage_stats(force=True)["total_bytes"]
        result = self._prune_storage(mode)
        self._invalidate_storage_cache()
        state = self.get_dashboard_state()
        return {
            "ok": not result["errors"],
            **result,
            "freed_bytes": max(0, before_bytes - state["storage"]["total_bytes"]),
            "storage": state["storage"],
            "state": state,
        }

    async def run_health_check(self) -> dict[str, Any]:
        """Check the current runtime without changing settings or reading credentials."""
        cfg = self.cfg

        def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
            deadline = time.monotonic() + 5.0
            exe = resolve_codex_exe(cfg.codex_exe)
            if exe is None:
                raise CodexExecutableNotFound("未找到 Codex CLI。")
            return subprocess.run(
                [str(exe), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(0.01, deadline - time.monotonic()),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

        def codex_exe() -> dict[str, Any]:
            try:
                result = run_cli("--version")
            except OSError as exc:
                hint = detect_codex_access_error(cfg.codex_exe)
                return {"status": "error", "message": hint or redact_text(str(exc))[:220]}
            if result.returncode:
                hint = detect_codex_access_error(resolve_codex_exe(cfg.codex_exe))
                return {"status": "error", "message": hint or f"Codex --version 退出码为 {result.returncode}。"}
            version = redact_text(result.stdout.strip().partition("\n")[0])[:200]
            return {"status": "ok", "message": version or "Codex CLI 可运行。"}

        def codex_login() -> dict[str, Any]:
            result = run_cli("login", "status")
            output = (result.stdout + "\n" + result.stderr).lower()
            if result.returncode == 0 and re.search(r"\blogged in\b[^\r\n]*\bchatgpt\b", output):
                return {"status": "ok", "message": "Codex 已使用 ChatGPT 登录。"}
            if result.returncode == 0 and "logged in" in output and "not logged in" not in output:
                return {"status": "warn", "message": "Codex 已登录，当前方式未确认为 ChatGPT。"}
            return {"status": "error", "message": "Codex 未确认 ChatGPT 登录，请检查 codex login status。"}

        def windows_sandbox() -> dict[str, Any]:
            mode = _read_windows_sandbox_mode()
            override = re.findall(r"""windows\.sandbox\s*=\s*["']?([\w-]+)""", " ".join(cfg.codex_extra_args))
            effective_mode = override[-1] if override else mode
            status = "ok" if effective_mode in ("elevated", "unelevated") else "warn"
            if status == "ok" and cfg.ignore_user_config and not override:
                message = f"Bridge 将显式传递 Windows sandbox 模式 {effective_mode}。"
            elif status == "ok":
                message = f"Windows sandbox 模式为 {effective_mode}。"
            else:
                message = "未确认 Windows sandbox 模式，请检查 [windows] sandbox 与 ignore_user_config。"
            return {
                "status": status, "message": message, "sandbox": effective_mode,
                "ignore_user_config": cfg.ignore_user_config,
            }

        def data_dir_rw() -> dict[str, Any]:
            with tempfile.TemporaryFile(dir=cfg.data_dir) as probe:
                marker = b"codex-bridge-health"
                probe.write(marker)
                probe.seek(0)
                if probe.read() != marker:
                    raise OSError("数据目录探测文件读写不一致。")
            free_bytes = shutil.disk_usage(cfg.data_dir).free
            return {"status": "ok", "message": "数据目录可读写。", "free_bytes": free_bytes}

        def projects_integrity() -> dict[str, Any]:
            invalid = [
                pid for pid, project in sorted(cfg.projects.items())
                if not project.root_dir.is_dir() or is_reparse_point(project.root_dir)
            ]
            quarantine_count = len(self.db.list_quarantine())
            status = "error" if invalid else "warn" if quarantine_count else "ok"
            return {
                "status": status,
                "message": f"已检查 {len(cfg.projects)} 个项目，异常 {len(invalid)} 个，隔离锁 {quarantine_count} 个。",
                "invalid_projects": invalid,
                "quarantine_count": quarantine_count,
            }

        async def check(check_fn) -> dict[str, Any]:
            try:
                result = await asyncio.wait_for(asyncio.to_thread(check_fn), timeout=5.0)
            except (TimeoutError, subprocess.TimeoutExpired):
                result = {"status": "error", "message": "检查超时（5 秒）。"}
            except Exception as exc:
                result = {"status": "error", "message": redact_text(str(exc))[:250]}
            return {"check_id": check_fn.__name__, **result}

        checks = await asyncio.gather(*(check(fn) for fn in (
            codex_exe, codex_login, windows_sandbox, data_dir_rw, projects_integrity,
        )))
        severity = ("ok", "warn", "error")
        overall = max((c["status"] for c in checks), key=severity.index)
        return {"ok": True, "overall": overall, "checked_at": utc_now(), "checks": checks}

    def get_dashboard_state(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return full configuration, projects, tasks, events, quota, pricing, and stats for the MCP App UI."""
        if force_refresh:
            self._invalidate_storage_cache()
        available_models = self._discover_available_models()
        effective_pricing = self._get_effective_pricing(available_models)

        projects_list: list[dict[str, Any]] = []
        for pid, proj in sorted(self.cfg.projects.items()):
            projects_list.append(
                {
                    "project_id": pid,
                    "root_dir": str(proj.root_dir),
                    "root_exists": proj.root_dir.exists(),
                    "ignore_patterns": list(proj.ignore_patterns),
                    "prep_commands": [list(c) for c in proj.prep_commands],
                    "required_checks": list(proj.required_checks),
                    "codex_model": proj.codex_model,
                    "reasoning_effort": proj.reasoning_effort,
                    "timeout_seconds": proj.timeout_seconds,
                    "custom_instructions": proj.custom_instructions,
                    "checks": {
                        cid: {"argv": list(chk.argv), "timeout_seconds": int(chk.timeout_seconds)}
                        for cid, chk in sorted(proj.checks.items())
                    },
                }
            )

        quarantines = self.db.list_quarantine()
        quarantined_ids = {q["project_id"] for q in quarantines}
        snap_cache: dict[str | None, tuple[dict[str, int] | None, list[str]]] = {}

        def snapshot_summary(path: str | None) -> tuple[dict[str, int] | None, list[str]]:
            if path not in snap_cache:
                snap = _load_job_snapshot(path)
                files = [entry["rel_path"] for entry in (snap or {}).get("entries", [])[:10]
                         if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str)]
                snap_cache[path] = (_snapshot_counts(snap), files)
            return snap_cache[path]

        tasks_list: list[dict[str, Any]] = []
        active_count = 0

        for t in self.db.list_tasks():
            jobs = self.db.list_jobs_for_task(t["task_id"])
            last = jobs[-1] if jobs else {}
            usage = json.loads(last["usage_json"]) if last.get("usage_json") else None

            status_val = last.get("status")
            if status_val and status_val not in TERMINAL_STATES:
                active_count += 1

            snap_counts, _ = snapshot_summary(last.get("snapshot_path"))
            task_dir = self.cfg.tasks_dir / t["task_id"]
            tasks_list.append(
                {
                    "task_id": t["task_id"],
                    "project_id": t["project_id"],
                    "thread_id": t.get("thread_id"),
                    "mode": "read_only" if t.get("baseline_hash") == "read_only" else "write",
                    "rounds": len(jobs),
                    "latest_job_id": last.get("job_id"),
                    "status": status_val,
                    "phase": last.get("phase"),
                    "verification_status": last.get("verification_status"),
                    "error_code": last.get("error_code"),
                    "error_message": last.get("error_message"),
                    "summary": last.get("summary"),
                    "snapshot_id": last.get("snapshot_id"),
                    "changes_counts": snap_counts,
                    "usage": usage,
                    "cache_hit_rate": _cache_hit_rate(usage),
                    "applied_at": t.get("applied_at"),
                    "rolled_back_at": t.get("rolled_back_at"),
                    "backup_dir": t.get("backup_dir"),
                    "can_rollback": _can_rollback(t.get("applied_at"), t.get("backup_dir")),
                    "workspace_exists": task_dir.exists(),
                    "created_at": t.get("created_at"),
                    "updated_at": last.get("updated_at"),
                }
            )

        events_list: list[dict[str, Any]] = []
        fallback_model = self.cfg.codex_model or "codex-default"
        now_epoch = time.time()
        cut_5h = now_epoch - 5 * 3600
        cut_7d = now_epoch - 7 * 86400
        cut_14d = now_epoch - 14 * 86400

        def _empty_bucket() -> dict[str, Any]:
            return {
                "requests": 0,
                "completed": 0,
                "failed": 0,
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
            }

        bucket_5h = _empty_bucket()
        bucket_7d = _empty_bucket()
        bucket_prev_7d = _empty_bucket()
        bucket_all = _empty_bucket()

        def _accum(b: dict[str, Any], st: str, in_t: int, c_t: int, out_t: int, cost: float, saved: float) -> None:
            b["requests"] += 1
            if st == "completed":
                b["completed"] += 1
            elif st in ("failed", "timed_out"):
                b["failed"] += 1
            b["input_tokens"] += in_t
            b["cached_input_tokens"] += c_t
            b["output_tokens"] += out_t
            b["cost_usd"] = round(b["cost_usd"] + cost, 6)
            b["saved_usd"] = round(b["saved_usd"] + saved, 6)

        # Uncapped full-database SQL aggregation for exact Overview KPIs & analytics
        all_metrics = self.db.get_all_job_metrics_rows()
        total_in = 0
        total_cached = 0
        me_agg: dict[tuple[str, str], dict[str, Any]] = {}
        err_agg: dict[str, dict[str, Any]] = {}
        proj_strips: dict[str, list[dict[str, Any]]] = {}
        tool_mix_tot: dict[str, int] = {"edit": 0, "test": 0, "build": 0, "search": 0, "shell": 0}
        hourly_rhythm: list[dict[str, Any]] = [{"hour": h, "requests": 0, "tokens": 0, "cost_usd": 0.0} for h in range(24)]
        cache_anomaly_jobs: list[str] = []

        for jm in all_metrics:
            j_usage = None
            if jm.get("usage_json"):
                with suppress(ValueError, TypeError):
                    j_usage = json.loads(jm["usage_json"])
            j_tel = _parse_telemetry(jm.get("telemetry_json"))
            in_t = int((j_usage or {}).get("input_tokens") or 0)
            c_t = int((j_usage or {}).get("cached_input_tokens") or 0)
            out_t = int((j_usage or {}).get("output_tokens") or 0)
            total_in += in_t
            total_cached += c_t
            if in_t >= 20_000 and c_t == 0:
                cache_anomaly_jobs.append(str(jm["job_id"]))

            m_used = str(jm.get("model_used") or "").strip() or fallback_model
            r_eff = str(jm.get("reasoning_effort") or "").strip() or "default"
            elapsed = jm.get("elapsed_seconds")
            if elapsed is None:
                elapsed = _parse_iso_elapsed(jm.get("started_at"), jm.get("finished_at"))
            cost_info = self._calculate_cost(m_used, j_usage, effective_pricing)
            st_val = str(jm.get("status") or "unknown")
            started_ep = _parse_iso_epoch(jm.get("started_at"))

            _accum(bucket_all, st_val, in_t, c_t, out_t, cost_info["cost_usd"], cost_info["saved_usd"])
            if started_ep is not None:
                if started_ep >= cut_7d:
                    _accum(bucket_7d, st_val, in_t, c_t, out_t, cost_info["cost_usd"], cost_info["saved_usd"])
                    if started_ep >= cut_5h:
                        _accum(bucket_5h, st_val, in_t, c_t, out_t, cost_info["cost_usd"], cost_info["saved_usd"])
                elif started_ep >= cut_14d:
                    _accum(bucket_prev_7d, st_val, in_t, c_t, out_t, cost_info["cost_usd"], cost_info["saved_usd"])
                with suppress(Exception):
                    local_hr = datetime.fromtimestamp(started_ep).hour
                    hourly_rhythm[local_hr]["requests"] += 1
                    hourly_rhythm[local_hr]["tokens"] += in_t + out_t
                    hourly_rhythm[local_hr]["cost_usd"] = round(hourly_rhythm[local_hr]["cost_usd"] + cost_info["cost_usd"], 4)

            pid_j = str(jm.get("project_id") or "")
            if pid_j:
                strip = proj_strips.setdefault(pid_j, [])
                if len(strip) < 28:
                    strip.append({
                        "job_id": jm["job_id"],
                        "status": st_val,
                        "started_at": jm.get("started_at"),
                        "elapsed_seconds": elapsed,
                    })

            me_key = (m_used, r_eff)
            me = me_agg.get(me_key)
            if me is None:
                me = {
                    "model": m_used,
                    "effort": r_eff,
                    "requests": 0,
                    "completed": 0,
                    "failed": 0,
                    "input_tokens": 0,
                    "cached_input_tokens": 0,
                    "output_tokens": 0,
                    "total_cost_usd": 0.0,
                    "saved_usd": 0.0,
                    "latencies": [],
                    "tps_samples": [],
                    "steps_sum": 0,
                }
                me_agg[me_key] = me
            me["requests"] += 1
            if st_val == "completed":
                me["completed"] += 1
            elif st_val in ("failed", "timed_out"):
                me["failed"] += 1
            me["input_tokens"] += in_t
            me["cached_input_tokens"] += c_t
            me["output_tokens"] += out_t
            me["total_cost_usd"] += cost_info["cost_usd"]
            me["saved_usd"] += cost_info["saved_usd"]
            me["steps_sum"] += int(jm.get("step_count") or 0)
            if isinstance(elapsed, (int, float)) and elapsed > 0:
                me["latencies"].append(float(elapsed))
                if st_val == "completed" and out_t > 0:
                    me["tps_samples"].append(out_t / float(elapsed))

            ec = str(jm.get("error_code") or "").strip()
            if ec:
                ea = err_agg.get(ec)
                if ea is None:
                    err_agg[ec] = {
                        "error_code": ec,
                        "count": 1,
                        "last_seen": jm.get("finished_at") or jm.get("started_at"),
                        "sample_message": str(jm.get("error_message") or "")[:180],
                    }
                else:
                    ea["count"] += 1

            tm = (j_tel or {}).get("tool_mix")
            if isinstance(tm, dict):
                for tk in tool_mix_tot:
                    tool_mix_tot[tk] += int(tm.get(tk) or 0)

        hotspot_map: dict[str, dict[str, Any]] = {}
        for j in self.db.list_all_jobs(500):
            j_usage = json.loads(j["usage_json"]) if j.get("usage_json") else None
            verification = json.loads(j["verification_json"]) if j.get("verification_json") else None
            j_tel = _parse_telemetry(j.get("telemetry_json"))
            m_used = str(j.get("model_used") or "").strip() or fallback_model
            r_eff = str(j.get("reasoning_effort") or "").strip() or "default"
            elapsed = j.get("elapsed_seconds")
            if elapsed is None:
                elapsed = _parse_iso_elapsed(j.get("started_at"), j.get("finished_at"))
            cost_info = self._calculate_cost(m_used, j_usage, effective_pricing)

            st_val = str(j.get("status") or "unknown")
            task_dir = self.cfg.tasks_dir / j["task_id"]
            counts, changed_files = snapshot_summary(j.get("snapshot_path"))
            for rel_p in changed_files:
                hs = hotspot_map.get(rel_p)
                if hs is None:
                    hotspot_map[rel_p] = {"rel_path": rel_p, "touches": 1, "projects": {j["project_id"]}}
                else:
                    hs["touches"] += 1
                    hs["projects"].add(j["project_id"])

            events_list.append(
                {
                    "job_id": j["job_id"],
                    "task_id": j["task_id"],
                    "project_id": j["project_id"],
                    "round_index": j["round_index"],
                    "status": st_val,
                    "phase": j.get("phase"),
                    "phase_detail": j.get("phase_detail"),
                    "step_count": j.get("step_count") or 0,
                    "last_event_at": j.get("last_event_at"),
                    "has_thread": bool(j.get("task_has_thread")),
                    "verification_status": j.get("verification_status"),
                    "verification_checks": _verification_checks(verification, 1200),
                    "model_used": m_used,
                    "reasoning_effort": r_eff,
                    "elapsed_seconds": elapsed,
                    "usage": j_usage,
                    "telemetry": j_tel,
                    "mode": (j_tel or {}).get("mode") or "write",
                    "cache_hit_rate": _cache_hit_rate(j_usage),
                    "cost_usd": cost_info["cost_usd"],
                    "saved_usd": cost_info["saved_usd"],
                    "error_code": j.get("error_code"),
                    "error_message": j.get("error_message"),
                    "summary": j.get("summary"),
                    "snapshot_id": j.get("snapshot_id"),
                    "changes_counts": counts,
                    "changed_files": changed_files,
                    "applied_at": j.get("task_applied_at"),
                    "rolled_back_at": j.get("task_rolled_back_at"),
                    "backup_dir": j.get("task_backup_dir"),
                    "can_rollback": _can_rollback(j.get("task_applied_at"), j.get("task_backup_dir")),
                    "workspace_exists": task_dir.exists(),
                    "started_at": j.get("started_at"),
                    "updated_at": j.get("updated_at"),
                    "finished_at": j.get("finished_at"),
                }
            )

        def _pct_delta(cur: float, prev: float) -> float | None:
            if prev <= 0:
                return None if cur <= 0 else 100.0
            return round(((cur - prev) / prev) * 100.0, 1)

        cur_7d_tok = bucket_7d["input_tokens"] + bucket_7d["output_tokens"]
        prev_7d_tok = bucket_prev_7d["input_tokens"] + bucket_prev_7d["output_tokens"]
        cur_7d_sr = round((bucket_7d["completed"] / bucket_7d["requests"]) * 100.0, 1) if bucket_7d["requests"] > 0 else None
        prev_7d_sr = round((bucket_prev_7d["completed"] / bucket_prev_7d["requests"]) * 100.0, 1) if bucket_prev_7d["requests"] > 0 else None

        model_effort_stats = []
        for me in sorted(me_agg.values(), key=lambda x: (x["requests"], x["input_tokens"] + x["output_tokens"]), reverse=True):
            req_n = me["requests"]
            in_m = me["input_tokens"]
            model_effort_stats.append({
                "model": me["model"],
                "effort": me["effort"],
                "requests": req_n,
                "completed": me["completed"],
                "failed": me["failed"],
                "success_rate": round((me["completed"] / req_n) * 100.0, 1) if req_n > 0 else 0.0,
                "total_tokens": in_m + me["output_tokens"],
                "total_cost_usd": round(me["total_cost_usd"], 4),
                "avg_cost_usd": round(me["total_cost_usd"] / req_n, 4) if req_n > 0 else 0.0,
                "saved_usd": round(me["saved_usd"], 4),
                "cache_hit_rate": round((me["cached_input_tokens"] / in_m) * 100.0, 1) if in_m > 0 else None,
                "p50_latency_s": _percentile(me["latencies"], 0.5),
                "p90_latency_s": _percentile(me["latencies"], 0.9),
                "clean_tps": _iqr_fenced_mean(me["tps_samples"]),
                "avg_steps": round(me["steps_sum"] / req_n, 1) if req_n > 0 else 0.0,
            })

        write_tasks = [t for t in tasks_list if t["mode"] != "read_only"]
        applied_n = sum(1 for t in write_tasks if t.get("applied_at"))
        rolled_n = sum(1 for t in write_tasks if t.get("rolled_back_at"))
        first_ver_total = sum(1 for j in all_metrics if int(j.get("round_index") or 1) == 1 and j.get("verification_status") in ("passed", "failed"))
        first_ver_ok = sum(1 for j in all_metrics if int(j.get("round_index") or 1) == 1 and j.get("verification_status") == "passed")

        git_state = {
            pid: inspect_workspace_git(proj.root_dir) if proj.root_dir.is_dir() else {"is_git": False, "branch": None, "hazards": [], "warning": ""}
            for pid, proj in sorted(self.cfg.projects.items())
        }

        codex_snap = self._enrich_codex_quota(
            self._read_codex_quota_snapshot(),
            all_metrics,
            effective_pricing,
            fallback_model,
        )
        agy_snap = self._read_antigravity_quota_snapshot(
            now_epoch=now_epoch,
            force_refresh=force_refresh,
        )

        agy_cycle_start: float | None = None
        if agy_snap.get("available"):
            for grp in agy_snap.get("groups") or []:
                sec = grp.get("secondary") if isinstance(grp, dict) else None
                if isinstance(sec, dict) and isinstance(sec.get("resets_at"), (int, float)):
                    agy_cycle_start = float(sec["resets_at"]) - 7 * 86400.0
                    break
        if agy_cycle_start is None and isinstance(codex_snap, dict) and codex_snap.get("available"):
            c_sec = codex_snap.get("secondary")
            if isinstance(c_sec, dict) and isinstance(c_sec.get("resets_at"), (int, float)):
                agy_cycle_start = float(c_sec["resets_at"]) - 7 * 86400.0

        agy_usage = read_antigravity_usage_analytics(
            now_epoch=now_epoch,
            cycle_start_epoch=agy_cycle_start,
            cache_dir=self.cfg.data_dir,
        )

        overall_hit = round((total_cached / total_in) * 100, 1) if total_in > 0 else None
        codex_exe = resolve_codex_exe(self.cfg.codex_exe)
        return {
            "ok": True,
            "config_path": str(self.config_path),
            "data_dir": str(self.cfg.data_dir),
            "settings": {
                "codex_exe": str(self.cfg.codex_exe),
                "codex_exists": codex_exe is not None,
                "codex_effective_exe": str(codex_exe) if codex_exe is not None else None,
                "codex_fallback": codex_exe is not None and codex_exe != self.cfg.codex_exe.absolute(),
                "codex_model": self.cfg.codex_model,
                "reasoning_effort": configured_reasoning_effort(self.cfg.codex_extra_args),
                "codex_extra_args": list(self.cfg.codex_extra_args),
                "ignore_user_config": bool(self.cfg.ignore_user_config),
                "default_wait_seconds": int(self.cfg.default_wait_seconds),
                "max_wait_seconds": int(self.cfg.max_wait_seconds),
                "default_job_timeout_seconds": int(self.cfg.default_job_timeout_seconds),
                "max_result_bytes": int(self.cfg.max_result_bytes),
                "auto_use_active_workspace": bool(self.cfg.auto_use_active_workspace),
                "idle_timeout_seconds": self.cfg.idle_timeout_seconds,
                "max_retained_tasks": self.cfg.max_retained_tasks,
                "max_retained_backups": self.cfg.max_retained_backups,
                "sound_enabled": self.cfg.sound_enabled,
                "motion_enabled": bool(self.cfg.motion_enabled),
                "currency": str(self.cfg.currency or "USD").upper(),
                "fx_rate_cny": float(self.cfg.fx_rate_cny),
                "allow_model_override": bool(self.cfg.allow_model_override),
                "max_reasoning_effort": str(self.cfg.max_reasoning_effort or ""),
                "antigravity_plan_tier": str(self.cfg.antigravity_plan_tier or ""),
            },
            "available_models": available_models,
            "pricing": {
                "defaults": DEFAULT_MODEL_PRICING,
                "overrides": self.cfg.model_pricing,
                "effective": effective_pricing,
            },
            "quota": {
                "codex_snapshot": codex_snap,
                "antigravity_snapshot": agy_snap,
                "bridge_rolling_5h": bucket_5h,
                "bridge_rolling_7d": bucket_7d,
                "bridge_all_time": bucket_all,
            },
            "analytics": {
                "wow_deltas": {
                    "requests_pct": _pct_delta(bucket_7d["requests"], bucket_prev_7d["requests"]),
                    "tokens_pct": _pct_delta(cur_7d_tok, prev_7d_tok),
                    "cost_pct": _pct_delta(bucket_7d["cost_usd"], bucket_prev_7d["cost_usd"]),
                    "saved_pct": _pct_delta(bucket_7d["saved_usd"], bucket_prev_7d["saved_usd"]),
                    "success_pp": round(cur_7d_sr - prev_7d_sr, 1) if (cur_7d_sr is not None and prev_7d_sr is not None) else None,
                },
                "project_strips": proj_strips,
                "model_effort_stats": model_effort_stats,
                "error_taxonomy": sorted(err_agg.values(), key=lambda x: x["count"], reverse=True),
                "tool_mix": tool_mix_tot,
                "hourly_rhythm": hourly_rhythm,
                "cache_anomalies": {"count": len(cache_anomaly_jobs), "recent_job_ids": cache_anomaly_jobs[:12]},
                "delivery_roi": {
                    "total_tasks": len(write_tasks),
                    "applied_tasks": applied_n,
                    "rolled_back_tasks": rolled_n,
                    "apply_rate_pct": round((applied_n / len(write_tasks)) * 100.0, 1) if write_tasks else None,
                    "rollback_rate_pct": round((rolled_n / applied_n) * 100.0, 1) if applied_n > 0 else 0.0,
                    "first_pass_verify_rate_pct": round((first_ver_ok / first_ver_total) * 100.0, 1) if first_ver_total > 0 else None,
                    "total_saved_usd": round(bucket_all["saved_usd"], 4),
                },
                "file_hotspots": [
                    {"rel_path": h["rel_path"], "touches": h["touches"], "projects": sorted(h["projects"])}
                    for h in sorted(hotspot_map.values(), key=lambda x: x["touches"], reverse=True)[:15]
                ],
                "git_state": git_state,
                "antigravity_usage": agy_usage,
                "codex_prev_7d": {
                    "requests": int(bucket_prev_7d["requests"]),
                    "tokens": int(prev_7d_tok),
                    "cost_usd": round(bucket_prev_7d["cost_usd"], 4),
                    "saved_usd": round(bucket_prev_7d["saved_usd"], 4),
                },
            },
            "projects": projects_list,
            "quarantines": quarantines,
            "quarantined_project_ids": sorted(quarantined_ids),
            "tasks": tasks_list,
            "events": events_list,
            "storage": self.get_storage_stats(),
            "stats": {
                "project_count": len(projects_list),
                "task_count": len(tasks_list),
                "active_count": active_count,
                "quarantine_count": len(quarantines),
                "overall_cache_hit_rate": overall_hit,
            },
        }

    def save_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, and hot-reload global bridge settings."""
        codex_exe_raw = str(settings.get("codex_exe") or "").strip()
        if not codex_exe_raw:
            return {"ok": False, "error_message": "codex_exe 不能为空。"}

        try:
            operational_settings = validate_operational_settings(settings)
            default_wait = int(settings.get("default_wait_seconds", self.cfg.default_wait_seconds))
            max_wait = int(settings.get("max_wait_seconds", self.cfg.max_wait_seconds))
            job_timeout = int(settings.get("default_job_timeout_seconds", self.cfg.default_job_timeout_seconds))
            max_bytes = int(settings.get("max_result_bytes", self.cfg.max_result_bytes))
        except (ConfigError, TypeError, ValueError) as exc:
            return {"ok": False, "error_message": f"参数验证失败: {exc}"}

        if max_wait < 5 or max_wait > 55:
            return {"ok": False, "error_message": "max_wait_seconds 必须在 5～55 秒之间。"}
        if default_wait < 0 or default_wait > max_wait:
            return {"ok": False, "error_message": "default_wait_seconds 必须大于等于 0 且不超过 max_wait_seconds。"}
        if job_timeout < 10:
            return {"ok": False, "error_message": "default_job_timeout_seconds 不能小于 10 秒。"}
        if max_bytes < 4096:
            return {"ok": False, "error_message": "max_result_bytes 不能小于 4096。"}

        codex_model = str(settings.get("codex_model") or "").strip()
        if codex_model and not re.fullmatch(r"[A-Za-z0-9._:/-]+", codex_model):
            return {"ok": False, "error_message": f"模型 ID 包含非法字符: {codex_model}"}

        effort = str(settings.get("reasoning_effort") or "medium").strip().lower()
        if effort not in REASONING_EFFORTS:
            return {"ok": False, "error_message": f"不支持的 reasoning_effort: {effort}"}

        new_extra = with_reasoning_effort(self.cfg.codex_extra_args, effort)
        ignore_user_cfg = bool(settings.get("ignore_user_config", self.cfg.ignore_user_config))
        auto_use_ws = bool(settings.get("auto_use_active_workspace", self.cfg.auto_use_active_workspace))

        new_cfg = replace(
            self.cfg,
            codex_exe=Path(codex_exe_raw),
            codex_model=codex_model,
            codex_extra_args=new_extra,
            ignore_user_config=ignore_user_cfg,
            default_wait_seconds=default_wait,
            max_wait_seconds=max_wait,
            default_job_timeout_seconds=job_timeout,
            max_result_bytes=max_bytes,
            auto_use_active_workspace=auto_use_ws,
            **operational_settings,
        )
        save_config(new_cfg, self.config_path)
        self.reload_config()
        return {"ok": True, "state": self.get_dashboard_state()}

    def save_pricing(self, model_pricing: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, and hot-reload custom model pricing overrides."""
        if not isinstance(model_pricing, dict):
            return {"ok": False, "error_message": "model_pricing 必须是模型名到单价字典的映射。"}
        cleaned: dict[str, dict[str, float]] = {}
        for mname, rates in model_pricing.items():
            key = str(mname).strip()
            if not key:
                return {"ok": False, "error_message": "模型名称不能为空。"}
            if not isinstance(rates, dict):
                return {"ok": False, "error_message": f"模型 {key} 的单价配置格式无效。"}
            parsed: dict[str, float] = {}
            for field_name in ("input", "cached_input", "output"):
                try:
                    val = float(rates.get(field_name, 0.0))
                except (TypeError, ValueError):
                    return {"ok": False, "error_message": f"模型 {key} 的 {field_name} 单价必须是数字。"}
                if val < 0:
                    return {"ok": False, "error_message": f"模型 {key} 的 {field_name} 单价不能为负数。"}
                parsed[field_name] = round(val, 6)
            cleaned[key] = parsed

        new_cfg = replace(self.cfg, model_pricing=cleaned)
        save_config(new_cfg, self.config_path)
        self.reload_config()
        return {"ok": True, "state": self.get_dashboard_state()}

    def reset_pricing(self) -> dict[str, Any]:
        """Clear custom pricing overrides and restore built-in defaults."""
        return self.save_pricing({})

    def export_config(self) -> dict[str, Any]:
        """Export portable non-sensitive configuration for backup/sharing."""
        return {"ok": True, "config": export_portable_config(self.cfg)}

    def import_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Import and hot-reload portable settings onto active config."""
        try:
            next_cfg, applied, skipped = merge_imported_config(self.cfg, payload)
        except ConfigError as exc:
            return {"ok": False, "error_message": str(exc)}
        save_config(next_cfg, self.config_path)
        self.reload_config()
        return {
            "ok": True,
            "applied": applied,
            "skipped": skipped,
            "state": self.get_dashboard_state(),
        }

    def upsert_project(self, project_data: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, and hot-reload a registered local project."""
        pid = str(project_data.get("project_id") or "").strip()
        if not pid or not re.fullmatch(r"[A-Za-z0-9._-]+", pid):
            return {"ok": False, "error_message": "project_id 仅允许字母、数字、点、下划线和连字符。"}

        root_raw = str(project_data.get("root_dir") or "").strip()
        if not root_raw:
            return {"ok": False, "error_message": "root_dir 不能为空。"}
        root_dir = Path(os.path.abspath(root_raw))
        if not root_dir.exists() or not root_dir.is_dir():
            return {"ok": False, "error_message": f"项目目录不存在: {root_dir}"}
        if is_reparse_point(root_dir):
            return {"ok": False, "error_message": f"项目根目录不能是符号链接或 junction: {root_dir}"}

        ignore_raw = project_data.get("ignore_patterns")
        if ignore_raw is None:
            ignore_patterns = DEFAULT_IGNORE_PATTERNS
        else:
            ignore_patterns = tuple(str(x).strip() for x in ignore_raw if str(x).strip())

        prep_raw = project_data.get("prep_commands") or []
        prep_cmds: list[list[str]] = []
        for cmd in prep_raw:
            if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) and a for a in cmd):
                return {"ok": False, "error_message": "prep_commands 每条必须是非空字符串数组。"}
            prep_cmds.append(list(cmd))

        checks_raw = project_data.get("checks") or {}
        if not isinstance(checks_raw, dict):
            return {"ok": False, "error_message": "checks 必须是字典结构。"}
        checks: dict[str, CheckConfig] = {}
        for cid, cdata in checks_raw.items():
            cid_s = str(cid).strip()
            if not cid_s or not isinstance(cdata, dict):
                return {"ok": False, "error_message": f"无效的验收项 {cid!r}。"}
            argv = cdata.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
                return {"ok": False, "error_message": f"验收项 {cid_s!r} 的 argv 必须是非空字符串数组。"}
            timeout_s = max(5, int(cdata.get("timeout_seconds", 120)))
            checks[cid_s] = CheckConfig(check_id=cid_s, argv=list(argv), timeout_seconds=timeout_s)

        req_checks = tuple(str(x).strip() for x in (project_data.get("required_checks") or []) if str(x).strip())
        for rc in req_checks:
            if rc not in checks:
                return {"ok": False, "error_message": f"必跑验收项 {rc!r} 未在 checks 中定义。"}

        existing = self.cfg.projects.get(pid)
        policy = dict(project_data)
        if existing:
            for name in ("codex_model", "reasoning_effort", "timeout_seconds", "custom_instructions"):
                policy.setdefault(name, getattr(existing, name))
        try:
            policy = validate_project_policy(policy)
        except ConfigError as exc:
            return {"ok": False, "error_message": str(exc)}

        new_proj = ProjectConfig(
            project_id=pid,
            root_dir=root_dir,
            ignore_patterns=ignore_patterns,
            prep_commands=tuple(prep_cmds),
            required_checks=req_checks,
            checks=checks,
            **policy,
        )
        new_projects = dict(self.cfg.projects)
        new_projects[pid] = new_proj

        new_cfg = replace(self.cfg, projects=new_projects)
        save_config(new_cfg, self.config_path)
        self.reload_config()
        return {"ok": True, "project_id": pid, "state": self.get_dashboard_state()}

    def delete_project(self, project_id: str) -> dict[str, Any]:
        """Remove a project registration if it has no active running jobs."""
        if project_id not in self.cfg.projects:
            return {"ok": False, "error_message": f"未找到项目: {project_id}"}
        for t in self.db.list_tasks():
            if t["project_id"] == project_id:
                jobs = self.db.list_jobs_for_task(t["task_id"])
                if any(j["status"] not in TERMINAL_STATES for j in jobs):
                    return {"ok": False, "error_message": f"项目 {project_id} 仍有在途任务，无法删除。"}

        new_projects = {k: v for k, v in self.cfg.projects.items() if k != project_id}
        new_cfg = replace(self.cfg, projects=new_projects)
        save_config(new_cfg, self.config_path)
        self.reload_config()
        return {"ok": True, "state": self.get_dashboard_state()}

    def _suggest_project_id(self, root_dir: Path) -> str:
        norm = normalize_win_path(root_dir)
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", root_dir.name).strip("._-")
        if not base:
            base = "ws_" + hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]
        candidate = base
        idx = 2
        while candidate in self.cfg.projects:
            candidate = f"{base}_{idx}"
            idx += 1
        return candidate

    def _resolve_or_register_workspace(self, workspace_dir_raw: str) -> ProjectConfig:
        """Resolve an existing project by path or safely auto-register the active workspace."""
        root_dir = Path(os.path.abspath(workspace_dir_raw.strip()))
        if not root_dir.exists() or not root_dir.is_dir():
            raise ConfigError(f"工作区文件夹不存在或不可访问：{root_dir}")
        if is_reparse_point(root_dir):
            raise ConfigError(f"出于安全限制，不允许将符号链接或 junction 作为工作区：{root_dir}")
        if root_dir.parent == root_dir:
            raise ConfigError(f"出于安全保护，禁止将磁盘根目录直接作为工作区：{root_dir}")

        target_norm = normalize_win_path(root_dir)
        forbidden_bases = [
            os.environ.get("WINDIR") or r"C:\Windows",
            os.environ.get("ProgramFiles") or r"C:\Program Files",
            os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)",
        ]
        for raw_sys in forbidden_bases:
            if not raw_sys:
                continue
            sys_norm = normalize_win_path(Path(raw_sys))
            if target_norm == sys_norm or target_norm.startswith(sys_norm + os.sep):
                raise ConfigError(f"出于安全保护，禁止将 Windows 系统目录作为工作区：{root_dir}")

        for proj in self.cfg.projects.values():
            if proj.normalized_root == target_norm:
                return proj

        if not self.cfg.auto_use_active_workspace:
            raise ConfigError("当前已关闭「默认使用当前对话文件夹」，请前往插件设置添加该文件夹或重新开启自动跟随。")

        pid = self._suggest_project_id(root_dir)
        new_proj = ProjectConfig(
            project_id=pid,
            root_dir=root_dir,
            ignore_patterns=DEFAULT_IGNORE_PATTERNS,
        )
        new_projects = dict(self.cfg.projects)
        new_projects[pid] = new_proj
        new_cfg = replace(self.cfg, projects=new_projects)
        save_config(new_cfg, self.config_path)
        self.reload_config()
        return self.cfg.projects[pid]

    def detect_project_profile(self, root_dir: str | Path) -> dict[str, Any]:
        """Inspect project markers and suggest checks without executing them."""
        try:
            if not isinstance(root_dir, (str, Path)) or not str(root_dir).strip():
                raise ConfigError("root_dir must be a directory path.")
            root = Path(os.path.abspath(root_dir))
            if not root.is_dir() or any(is_reparse_point(path) for path in (root, *root.parents)):
                raise ConfigError(f"Project directory is missing or crosses a reparse point: {root}")
        except (ConfigError, OSError, ValueError) as exc:
            return {"ok": False, "error_message": str(exc)}

        def probe(rel_path: str, *, directory: bool = False) -> Path | None:
            with suppress(ConfigError, OSError):
                path = resolve_within_root(root, rel_path)
                exists = path.is_dir() if directory else path.is_file()
                if exists:
                    return path
            return None

        stacks: list[str] = []
        checks: list[dict[str, Any]] = []

        def suggest(check_id: str, label: str, argv: list[str], timeout: int = 120) -> None:
            checks.append({"check_id": check_id, "label": label, "argv": argv, "timeout_seconds": timeout})

        pyproject = probe("pyproject.toml")
        pytest_ini = probe("pytest.ini")
        tests_dir = probe("tests", directory=True)
        venv = probe(".venv/Scripts/python.exe")
        if pyproject or pytest_ini or tests_dir or venv:
            stacks.append("python")
            python = str(venv) if venv else "python"
            pytest_config = None
            if pyproject:
                with suppress(OSError, ValueError, AttributeError):
                    with pyproject.open("rb") as stream:
                        pytest_config = tomllib.load(stream).get("tool", {}).get("pytest")
            if pytest_ini or pytest_config is not None:
                suggest("py_pytest", "Python Pytest", [python, "-m", "pytest", "-q"])
            elif tests_dir:
                suggest("py_unittest", "Python unittest", [python, "-m", "unittest", "discover", "-s", "tests", "-v"])
            else:
                suggest("py_unittest", "Python unittest", [python, "-m", "unittest", "discover", "-v"])

        for rel_path, prefix in (("package.json", "node"), ("ui/package.json", "ui")):
            package = probe(rel_path)
            if package is None:
                continue
            if "node" not in stacks:
                stacks.append("node")
            try:
                data = json.loads(package.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            scripts = data.get("scripts") if isinstance(data, dict) else None
            if not isinstance(scripts, dict):
                continue
            npm = ["cmd.exe", "/d", "/c", "npm.cmd"]
            if prefix == "ui":
                npm += ["--prefix", "ui"]
            for script in ("test", "build", "typecheck", "lint"):
                if isinstance(scripts.get(script), str) and scripts[script].strip():
                    suggest(f"{prefix}_{script}", f"{'UI' if prefix == 'ui' else 'Node'} {script}", [*npm, "run", script])

        if probe("Cargo.toml"):
            stacks.append("rust")
            suggest("rust_test", "Cargo test", ["cargo", "test"], 300)
        if probe("go.mod"):
            stacks.append("go")
            suggest("go_test", "Go test", ["go", "test", "./..."], 300)

        return {
            "ok": True,
            "root_dir": str(root),
            "stacks": stacks,
            "venv_python": str(venv) if venv else None,
            "recommended_checks": checks,
            "recommended_ignore_preset": "strict_clean" if probe(".cache", directory=True)
            or probe("coverage", directory=True) else "standard",
            "git": inspect_workspace_git(root),
        }

    async def pick_local_folder(self, initial_dir: str | None = None) -> dict[str, Any]:
        """Launch a native OS folder picker dialog in a short-lived windowless subprocess."""
        script = (
            "import json, sys, tkinter as tk\n"
            "from tkinter import filedialog\n"
            "root = tk.Tk()\n"
            "root.withdraw()\n"
            "root.attributes('-topmost', True)\n"
            "init_dir = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None\n"
            "p = filedialog.askdirectory(initialdir=init_dir, title='选择本地项目文件夹')\n"
            "root.destroy()\n"
            "print(json.dumps({'path': p or ''}, ensure_ascii=False))\n"
        )
        args = [sys.executable, "-c", script]
        if initial_dir and os.path.isdir(initial_dir):
            args.append(initial_dir)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=flags,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=120.0)
        except Exception as exc:
            return {"ok": False, "error_message": f"无法打开系统文件夹选择窗口：{exc}"}

        if proc.returncode != 0:
            err = stderr_b.decode("utf-8", errors="replace").strip()
            return {"ok": False, "error_message": err or "系统文件夹选择窗口异常退出"}

        try:
            data = json.loads(stdout_b.decode("utf-8", errors="replace").strip() or "{}")
        except json.JSONDecodeError:
            data = {}
        selected = str(data.get("path") or "").strip()
        if not selected:
            return {"ok": True, "cancelled": True, "path": ""}

        norm_path = os.path.abspath(selected)
        return {
            "ok": True,
            "cancelled": False,
            "path": norm_path,
            "suggested_id": self._suggest_project_id(Path(norm_path)),
            "detected_profile": await asyncio.to_thread(self.detect_project_profile, norm_path),
        }

    async def submit_task_from_ui(
        self,
        project_id: str,
        goal: str,
        acceptance_criteria: str | None = None,
        *,
        allowed_paths: list[str] | None = None,
        forbidden_paths: list[str] | None = None,
        extra_check_ids: list[str] | None = None,
        repro: str | None = None,
        notes: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        timeout_seconds: int | None = None,
        request_id: str | None = None,
        mode: str = "write",
    ) -> dict[str, Any]:
        if not isinstance(goal, str) or not goal.strip():
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": "任务目标不能为空。"}
        goal = goal.strip()
        res = await self.submit({
            "request_id": request_id or f"ui_{uuid.uuid4().hex}",
            "project_id": project_id,
            "goal": goal,
            "acceptance_criteria": (acceptance_criteria or "").strip() or goal,
            "allowed_paths": allowed_paths,
            "forbidden_paths": forbidden_paths,
            "extra_check_ids": extra_check_ids,
            "repro": repro,
            "notes": notes,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "timeout_seconds": timeout_seconds,
            "mode": mode,
            "wait_seconds": 0,
        })
        if not res["ok"]:
            return res
        return {"ok": True, "job": res, "state": self.get_dashboard_state()}

    async def continue_task_from_ui(
        self, task_id: str, feedback: str, model: str | None = None, reasoning_effort: str | None = None
    ) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if task is None:
            return {"ok": False, "error_code": "TASK_NOT_FOUND", "error_message": f"未找到任务: {task_id}"}
        if not isinstance(feedback, str) or not feedback.strip():
            return {"ok": False, "error_code": "INVALID_ARGUMENT", "error_message": "修复意见不能为空。"}
        project = self.cfg.projects.get(task["project_id"])
        if project is None:
            return {"ok": False, "error_code": "UNKNOWN_PROJECT", "error_message": "任务所属项目未注册。"}
        latest = self.db.get_job(task["latest_job_id"])
        if latest is None or latest["status"] not in TERMINAL_STATES:
            return {"ok": False, "error_code": "PROJECT_BUSY", "error_message": "任务尚未结束。"}
        workspace_dir = Path(task["workspace_dir"])
        try:
            if not workspace_dir.is_dir() or is_reparse_point(workspace_dir):
                raise ConfigError("任务工作区已清理或不可访问。")
            if task.get("baseline_hash") == "read_only":
                expected_snap = "read_only"
            else:
                records = await asyncio.to_thread(scan_directory, workspace_dir, project.ignore_patterns)
                expected_snap = manifest_hash(records)
        except (ConfigError, OSError, SnapshotError) as exc:
            return {"ok": False, "error_code": "INVALID_WORKSPACE", "error_message": str(exc)}
        res = await self.submit({
            "request_id": f"ui_{uuid.uuid4().hex}",
            "task_id": task_id,
            "previous_job_id": latest["job_id"],
            "expected_snapshot_id": expected_snap,
            "feedback": feedback.strip(),
            "model": model,
            "reasoning_effort": reasoning_effort,
            "wait_seconds": 0,
        })
        if not res["ok"]:
            return res
        return {"ok": True, "job": res, "state": self.get_dashboard_state()}

    async def get_task_detail(self, task_id: str) -> dict[str, Any]:
        """Return all rounds, verification checks, and diff preview for a task."""
        task = self.db.get_task(task_id)
        if task is None:
            return {"ok": False, "error_message": f"未找到任务: {task_id}"}
        jobs = self.db.list_jobs_for_task(task_id)
        latest = jobs[-1] if jobs else None
        return await self._task_detail(task, jobs, latest, result_key="latest_result")

    async def get_job_detail(self, job_id: str) -> dict[str, Any]:
        """Inspect the snapshot and verification for a specific round."""
        job = self.db.get_job(job_id)
        if job is None:
            return {"ok": False, "error_code": "JOB_NOT_FOUND", "error_message": f"Unknown job_id: {job_id}"}
        task = self.db.get_task(job["task_id"])
        assert task is not None
        jobs = self.db.list_jobs_for_task(task["task_id"])
        detail = await self._task_detail(task, jobs, job, result_key="result")
        detail["job"] = next(round_info for round_info in detail["rounds"] if round_info["job_id"] == job_id)
        return detail

    async def _task_detail(
        self,
        task: dict[str, Any],
        jobs: list[dict[str, Any]],
        selected_job: dict[str, Any] | None,
        *,
        result_key: str,
    ) -> dict[str, Any]:
        rounds = []
        selected_snapshot = None
        for job in jobs:
            snapshot = _load_job_snapshot(job.get("snapshot_path"))
            brief = self._format_job_brief(job)
            brief["changes_counts"] = _snapshot_counts(snapshot)
            brief["cache_hit_rate"] = _cache_hit_rate(brief["usage"])
            rounds.append(brief)
            if selected_job and selected_job["job_id"] == job["job_id"]:
                selected_snapshot = snapshot

        result = await self.read_result(selected_job["job_id"], include_log_tail=True) if selected_job else None
        project = self.cfg.projects.get(task["project_id"])
        root = project.root_dir if project and project.normalized_root == task["normalized_root"] else Path(task["normalized_root"])
        return {
            "ok": True,
            "task": {
                "task_id": task["task_id"],
                "project_id": task["project_id"],
                "thread_id": task.get("thread_id"),
                "baseline_hash": task["baseline_hash"],
                "mode": "read_only" if task.get("baseline_hash") == "read_only" else "write",
                "workspace_dir": task["workspace_dir"],
                "applied_at": task.get("applied_at"),
                "rolled_back_at": task.get("rolled_back_at"),
                "can_rollback": _can_rollback(task.get("applied_at"), task.get("backup_dir")),
                "created_at": task.get("created_at"),
            },
            "rounds": rounds,
            "entries": _format_snapshot_entries(selected_snapshot or {}, root, self.cfg.max_result_bytes),
            "verification": result.get("verification") if result else None,
            result_key: result,
        }

    @contextmanager
    def _source_write_task(
        self, task_id: str
    ) -> Iterator[tuple[dict[str, Any], ProjectConfig, list[dict[str, Any]]]]:
        task = self.db.get_task(task_id)
        if task is None:
            raise SnapshotError(f"未找到任务: {task_id}")
        project = self.cfg.projects.get(task["project_id"])
        if project is None:
            raise SnapshotError(f"项目 {task['project_id']} 未在 config.json 中注册。")
        if project.normalized_root != task["normalized_root"]:
            raise SnapshotError("项目原目录已变更，无法操作该任务的源文件。")
        with self.db.project_write_lock(project.normalized_root):
            task = self.db.get_task(task_id)
            assert task is not None
            jobs = self.db.list_jobs_for_task(task_id)
            if any(job["status"] not in TERMINAL_STATES for job in jobs):
                raise SnapshotError("该任务仍有在途轮次，请等待完成或先取消。")
            yield task, project, jobs

    def apply_task(
        self,
        task_id: str,
        expected_snapshot_id: str | None = None,
        require_verified: bool = False,
        selected_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Safely apply selected files from the latest task snapshot with a rollback backup."""
        try:
            with self._source_write_task(task_id) as (task, project, jobs):
                if task.get("baseline_hash") == "read_only":
                    raise SnapshotError("只读分析任务不包含可回写的代码改动。")
                latest_job = jobs[-1] if jobs else {}
                if not latest_job.get("snapshot_path"):
                    raise SnapshotError("未找到可回写的快照文件。")
                if require_verified and (
                    latest_job["status"] != "completed"
                    or latest_job.get("verification_status") in ("failed", "timed_out")
                ):
                    raise SnapshotError("最新轮次未完成或自检失败，无法回写。")

                snap = load_snapshot(Path(latest_job["snapshot_path"]))
                if expected_snapshot_id is not None and (
                    expected_snapshot_id != latest_job.get("snapshot_id") or expected_snapshot_id != snap.get("snapshot_id")
                ):
                    raise SnapshotError("快照 ID 与最新轮次不一致，请重新审核最新快照。")
                if require_verified:
                    entries = select_entries(snap.get("entries", []), selected_paths)
                    if any(not entry["in_scope"] for entry in entries):
                        raise SnapshotError("所选改动超出任务范围，无法回写。")

                # Preserve a Wave 1 backup before replacing the legacy task pointer.
                if task.get("backup_dir"):
                    history = self.db.list_apply_history(project.project_id, limit=-1)
                    if not any(row["backup_dir"] == task["backup_dir"] for row in history):
                        legacy = self._legacy_apply_history(task)
                        if legacy:
                            self.db.record_apply_history(**legacy)

                backup_parent = self.cfg.backups_dir / task_id
                if (backup_parent / ROLLBACK_MANIFEST).is_file() or task.get("backup_dir") == str(backup_parent):
                    backup_parent = self.cfg.backups_dir / f"{task_id}--versions"
                backup_dir = resolve_within_root(self.cfg.backups_dir, f"{backup_parent.name}/{uuid.uuid4().hex}")
                res = safe_apply_to_source(
                    project=project,
                    baseline_manifest=json.loads(task["baseline_manifest_json"]),
                    workspace_dir=Path(task["workspace_dir"]),
                    snapshot=snap,
                    backup_dir=backup_dir,
                    selected_paths=selected_paths,
                )
                try:
                    res["history_id"] = self.db.record_apply_history(
                        project_id=project.project_id,
                        normalized_root=project.normalized_root,
                        task_id=task_id,
                        job_id=latest_job["job_id"],
                        snapshot_id=snap["snapshot_id"],
                        backup_dir=str(backup_dir),
                        applied_files=res["applied_paths"],
                        partial=res["partial"],
                        summary=latest_job.get("summary"),
                        update_task=True,
                    )
                except sqlite3.Error:
                    rollback_from_backup(project, backup_dir)
                    raise
        except (SnapshotError, ProjectBusyError, OSError, ValueError, sqlite3.Error) as exc:
            return {"ok": False, "error_message": str(exc)}
        if self.cfg.max_retained_tasks or self.cfg.max_retained_backups:
            with suppress(OSError):
                self._prune_storage("prune_policy")
        self._invalidate_storage_cache()
        return {"ok": True, "apply_result": res, "state": self.get_dashboard_state()}

    def _history_backup_path(self, backup_dir: str) -> Path | None:
        root = self.cfg.backups_dir.absolute()
        with suppress(ConfigError, OSError, ValueError):
            path = resolve_within_root(root, str(Path(backup_dir).absolute().relative_to(root)))
            manifest = resolve_within_root(path, ROLLBACK_MANIFEST)
            if manifest.is_file():
                return path
        return None

    @staticmethod
    def _read_backup_manifest(path: Path) -> dict[str, Any] | None:
        with suppress(OSError, ValueError):
            manifest = load_snapshot(path / ROLLBACK_MANIFEST)
            if isinstance(manifest, dict) and manifest.get("snapshot_id") and manifest.get("applied_at"):
                entries = manifest.get("entries")
                restored = manifest.get("rolled_back_paths", [])
                if (isinstance(entries, list)
                    and all(isinstance(e, dict) and isinstance(e.get("rel_path"), str) for e in entries)
                    and isinstance(restored, list) and all(isinstance(rel, str) for rel in restored)):
                    return manifest
        return None

    @staticmethod
    def _backup_can_restore(path: Path, manifest: dict[str, Any]) -> bool:
        restored = set(manifest.get("rolled_back_paths", []))
        pending = [entry for entry in manifest["entries"] if entry["rel_path"] not in restored]
        if not pending:
            return not manifest["entries"]
        with suppress(ConfigError, OSError, ValueError):
            return all(
                not entry.get("had_original") or resolve_within_root(path, f"files/{entry['rel_path']}").is_file()
                for entry in pending
            )
        return False

    def _legacy_apply_history(self, task: dict[str, Any]) -> dict[str, Any] | None:
        backup_dir = task.get("backup_dir")
        if not backup_dir or not (task.get("applied_at") or task.get("rolled_back_at")):
            return None
        path = self._history_backup_path(backup_dir)
        manifest = (self._read_backup_manifest(path) if path is not None else None) or {}
        snapshot_id = manifest.get("snapshot_id") or task.get("latest_snapshot_id") or ""
        job = next((j for j in reversed(self.db.list_jobs_for_task(task["task_id"])) if j.get("snapshot_id") == snapshot_id), {})
        return {
            "history_id": f"legacy_{task['task_id']}",
            "project_id": task["project_id"],
            "normalized_root": task["normalized_root"],
            "task_id": task["task_id"],
            "job_id": job.get("job_id"),
            "snapshot_id": snapshot_id,
            "backup_dir": backup_dir,
            "applied_files": [entry["rel_path"] for entry in manifest.get("entries", [])],
            "partial": bool(manifest.get("partial")),
            "summary": job.get("summary"),
            "applied_at": task.get("applied_at") or manifest.get("applied_at") or task["rolled_back_at"],
            "rolled_back_at": task.get("rolled_back_at"),
        }

    def _project_backup_history(self, project_id: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        records = self.db.list_apply_history(project_id, limit=-1)
        recorded_backups = {row["backup_dir"] for row in records}
        for task in tasks:
            if task["project_id"] == project_id and task.get("backup_dir") not in recorded_backups:
                if legacy := self._legacy_apply_history(task):
                    records.append(legacy)
        return sorted(records, key=lambda row: _parse_iso_epoch(row["applied_at"]) or 0, reverse=True)

    def list_project_backups(self, project_id: str, limit: int = 50) -> dict[str, Any]:
        if type(limit) is not int or limit < 0:
            return {"ok": False, "error_message": "limit must be a non-negative integer."}
        project = self.cfg.projects.get(project_id)
        backups = self._project_backup_history(project_id, self.db.list_tasks())[:limit]
        for row in backups:
            path = self._history_backup_path(row["backup_dir"])
            manifest = self._read_backup_manifest(path) if path is not None else None
            restored = (manifest or {}).get("rolled_back_paths", [])
            remaining = [rel for rel in row["applied_files"] if rel not in restored] if not row["rolled_back_at"] else []
            row.update(
                available=manifest is not None,
                can_rollback=bool(
                    project and project.normalized_root == row["normalized_root"] and not row["rolled_back_at"]
                    and path is not None and manifest is not None and self._backup_can_restore(path, manifest)
                ),
                rolled_back_paths=row["applied_files"] if row["rolled_back_at"] else restored,
                remaining_paths=remaining,
            )
        return {"ok": True, "project_id": project_id, "backups": backups}

    def _rollback_history(
        self, project: ProjectConfig, row: dict[str, Any], force: bool, selected_paths: list[str] | None
    ) -> dict[str, Any]:
        if project.normalized_root != row["normalized_root"]:
            raise SnapshotError("项目原目录已变更，无法操作该恢复点。")
        path = self._history_backup_path(row["backup_dir"])
        if row["rolled_back_at"] or path is None:
            raise SnapshotError("该恢复点没有可用的回退备份。")

        if self.db.get_apply_history(row["history_id"]) is None:
            self.db.record_apply_history(**row)
        res = rollback_from_backup(project, path, force=force, selected_paths=selected_paths)
        res["history_id"] = row["history_id"]
        if not res["remaining_paths"]:
            self.db.mark_apply_history_rolled_back(row["history_id"], update_task=True)
        return res

    def rollback_task(
        self, task_id: str, force: bool = False, selected_paths: list[str] | None = None
    ) -> dict[str, Any]:
        """Restore the last applied source state from this task's backup."""
        try:
            with self._source_write_task(task_id) as (task, project, _):
                if not task.get("applied_at") or not task.get("backup_dir"):
                    raise SnapshotError("该任务没有可用的回退备份。")
                history = self._project_backup_history(project.project_id, [task])
                row = next((row for row in history if row["backup_dir"] == task["backup_dir"]), None)
                if row is None:
                    raise SnapshotError("该任务没有可用的回退备份。")
                res = self._rollback_history(project, row, force, selected_paths)
        except (SnapshotError, ProjectBusyError, OSError, sqlite3.Error) as exc:
            return {"ok": False, "error_message": str(exc)}
        self._invalidate_storage_cache()
        return {"ok": True, "rollback_result": res, "state": self.get_dashboard_state()}

    def rollback_by_history(
        self, history_id: str, force: bool = False, selected_paths: list[str] | None = None
    ) -> dict[str, Any]:
        try:
            row = self.db.get_apply_history(history_id)
            if row is None and not history_id.startswith("legacy_"):
                raise SnapshotError(f"未找到恢复点: {history_id}")
            task_id = row["task_id"] if row else history_id.removeprefix("legacy_")
            with self._source_write_task(task_id) as (task, project, _):
                history = self._project_backup_history(project.project_id, [task])
                row = next((row for row in history if row["history_id"] == history_id), None)
                if row is None:
                    raise SnapshotError(f"未找到恢复点: {history_id}")
                res = self._rollback_history(project, row, force, selected_paths)
        except (SnapshotError, ProjectBusyError, OSError, sqlite3.Error) as exc:
            return {"ok": False, "error_message": str(exc)}
        self._invalidate_storage_cache()
        return {"ok": True, "rollback_result": res, "state": self.get_dashboard_state()}

    def discard_task(self, task_id: str) -> dict[str, Any]:
        """Delete task sandbox directories if no active job is running."""
        task = self.db.get_task(task_id)
        if task is None:
            return {"ok": False, "error_message": f"未找到任务: {task_id}"}
        jobs = self.db.list_jobs_for_task(task_id)
        if any(j["status"] not in TERMINAL_STATES for j in jobs):
            return {"ok": False, "error_message": "任务仍在运行中，请先取消后再丢弃副本。"}
        task_dir = self.cfg.tasks_dir / task_id
        if task_dir.exists():
            shutil.rmtree(task_dir)
        self._invalidate_storage_cache()
        return {"ok": True, "state": self.get_dashboard_state()}

    def clear_quarantine(self, project_id: str) -> dict[str, Any]:
        """Clear quarantine lock for a project."""
        removed = self.db.clear_quarantine(project_id)
        return {"ok": True, "removed": removed, "state": self.get_dashboard_state()}


class SnapshotDriftError(RuntimeError):
    """Raised when workspace snapshot differs from expected_snapshot_id."""
