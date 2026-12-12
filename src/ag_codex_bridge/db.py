"""SQLite WAL state store, request idempotency, cross-process project locks, and crash recovery."""

from __future__ import annotations

import ctypes
import hashlib
import json
import msvcrt
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

TERMINAL_STATES = frozenset({"completed", "failed", "timed_out", "cancelled"})
_TERMINAL_PARAMS = tuple(sorted(TERMINAL_STATES))
_TERMINAL_PLACEHOLDERS = ", ".join("?" for _ in _TERMINAL_PARAMS)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_pid_alive(pid: int) -> bool | None:
    """Return True if PID is alive, False if confirmed dead, or None if indeterminate."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        ERROR_INVALID_PARAMETER = 87
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                if err == ERROR_ACCESS_DENIED:
                    return True
                if err == ERROR_INVALID_PARAMETER:
                    return False
                return None
            try:
                exit_code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not ok:
                    return None
                return exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


class ProjectBusyError(RuntimeError):
    """Raised when another active job holds the project write slot."""


class RequestConflictError(RuntimeError):
    """Raised when the same request_id is reused with a different payload."""


class BridgeDB:
    """Transactional state store for tasks, jobs, idempotent requests, locks, and quarantine."""

    def __init__(self, db_path: Path, locks_dir: Path) -> None:
        self.db_path = db_path
        self.locks_dir = locks_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        self._held_lock_files: dict[str, Any] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    normalized_root TEXT NOT NULL,
                    baseline_dir TEXT NOT NULL,
                    workspace_dir TEXT NOT NULL,
                    baseline_hash TEXT NOT NULL,
                    baseline_manifest_json TEXT NOT NULL,
                    thread_id TEXT,
                    latest_snapshot_id TEXT,
                    latest_job_id TEXT,
                    applied_at TEXT,
                    rolled_back_at TEXT,
                    backup_dir TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    project_id TEXT NOT NULL,
                    round_index INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    error_code TEXT,
                    error_message TEXT,
                    retry_after_seconds INTEGER,
                    snapshot_id TEXT,
                    snapshot_path TEXT,
                    verification_status TEXT,
                    verification_json TEXT,
                    usage_json TEXT,
                    codex_log_path TEXT,
                    codex_stderr_path TEXT,
                    summary TEXT,
                    pid INTEGER,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY,
                    payload_hash TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS project_locks (
                    normalized_root TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    holder_pid INTEGER NOT NULL,
                    acquired_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quarantine (
                    normalized_root TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    job_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS apply_history (
                    history_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    normalized_root TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    job_id TEXT,
                    snapshot_id TEXT NOT NULL,
                    backup_dir TEXT NOT NULL,
                    applied_files_json TEXT NOT NULL,
                    partial INTEGER NOT NULL DEFAULT 0,
                    summary TEXT,
                    applied_at TEXT NOT NULL,
                    rolled_back_at TEXT
                );

                CREATE INDEX IF NOT EXISTS apply_history_project_time
                    ON apply_history (project_id, applied_at DESC);

                CREATE TABLE IF NOT EXISTS quota_samples (
                    sample_id TEXT PRIMARY KEY,
                    engine TEXT NOT NULL,
                    pool_key TEXT NOT NULL,
                    window_name TEXT NOT NULL,
                    used_percent REAL,
                    remaining_percent REAL,
                    resets_at TEXT,
                    observed_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS quota_samples_lookup
                    ON quota_samples (engine, pool_key, window_name, observed_at DESC);
                """
            )
        with self._immediate_tx() as conn:
            task_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks);")}
            if "rolled_back_at" not in task_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN rolled_back_at TEXT;")
            if "backup_dir" not in task_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN backup_dir TEXT;")
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs);")}
            if "model_used" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN model_used TEXT;")
            if "reasoning_effort" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN reasoning_effort TEXT;")
            if "elapsed_seconds" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN elapsed_seconds REAL;")
            if "phase_detail" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN phase_detail TEXT;")
            if "step_count" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN step_count INTEGER DEFAULT 0;")
            if "last_event_at" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN last_event_at TEXT;")
            if "telemetry_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN telemetry_json TEXT;")

    @contextmanager
    def _immediate_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _lock_file_path(self, normalized_root: str) -> Path:
        digest = hashlib.sha256(normalized_root.encode("utf-8")).hexdigest()[:24]
        return self.locks_dir / f"{digest}.lock"

    def _acquire_os_lock(self, normalized_root: str) -> None:
        if normalized_root in self._held_lock_files:
            raise ProjectBusyError(f"Project lock already held in current process: {normalized_root}")
        lock_path = self._lock_file_path(normalized_root)
        f = open(lock_path, "a+b")
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            f.close()
            raise ProjectBusyError(f"Another bridge process holds lock for {normalized_root}") from exc
        self._held_lock_files[normalized_root] = f

    def _release_os_lock(self, normalized_root: str) -> None:
        f = self._held_lock_files.pop(normalized_root, None)
        if f is None:
            return
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            f.close()

    @contextmanager
    def project_write_lock(self, normalized_root: str) -> Iterator[None]:
        """Serialize direct source changes with bridge jobs and other source writes."""
        self._acquire_os_lock(normalized_root)
        try:
            yield
        finally:
            self._release_os_lock(normalized_root)

    def try_acquire_project_slot(
        self,
        *,
        request_id: str,
        payload_hash: str,
        project_id: str,
        normalized_root: str,
        task_id: str,
        job_id: str,
    ) -> dict[str, Any] | None:
        """Atomically check idempotency, quarantine, and acquire the project write slot.

        Returns an existing job dict if request_id was already registered with identical payload.
        Returns None when a new slot was acquired for (task_id, job_id).
        """
        with self._immediate_tx() as conn:
            req = conn.execute(
                "SELECT payload_hash, task_id, job_id FROM requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if req is not None:
                if req["payload_hash"] != payload_hash:
                    raise RequestConflictError(
                        f"request_id {request_id!r} already exists with a different payload."
                    )
                existing_job = conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ?",
                    (req["job_id"],),
                ).fetchone()
                return dict(existing_job)

            q = conn.execute(
                "SELECT reason, job_id FROM quarantine WHERE normalized_root = ?",
                (normalized_root,),
            ).fetchone()
            if q is not None:
                raise ProjectBusyError(
                    f"Project {project_id!r} is quarantined ({q['reason']}; job={q['job_id']}). "
                    "Inspect workspace and run cli_apply clear-quarantine."
                )

            existing_lock = conn.execute(
                "SELECT job_id, holder_pid FROM project_locks WHERE normalized_root = ?",
                (normalized_root,),
            ).fetchone()
            if existing_lock is not None:
                raise ProjectBusyError(
                    f"Project {project_id!r} is busy (job={existing_lock['job_id']}, pid={existing_lock['holder_pid']})."
                )

        # Acquire OS-level cross-process file lock before committing DB lock
        self._acquire_os_lock(normalized_root)
        try:
            with self._immediate_tx() as conn:
                # Re-check under transaction
                existing_lock = conn.execute(
                    "SELECT job_id FROM project_locks WHERE normalized_root = ?",
                    (normalized_root,),
                ).fetchone()
                if existing_lock is not None:
                    raise ProjectBusyError(f"Project {project_id!r} is busy (job={existing_lock['job_id']}).")

                now = utc_now()
                conn.execute(
                    """
                    INSERT INTO project_locks (normalized_root, project_id, job_id, holder_pid, acquired_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (normalized_root, project_id, job_id, os.getpid(), now),
                )
        except Exception:
            self._release_os_lock(normalized_root)
            raise
        return None

    def register_new_task_and_job(
        self,
        *,
        request_id: str,
        payload_hash: str,
        task_id: str,
        project_id: str,
        normalized_root: str,
        baseline_dir: str,
        workspace_dir: str,
        baseline_hash: str,
        baseline_manifest: dict[str, Any],
        job_id: str,
        codex_log_path: str,
        codex_stderr_path: str,
        model_used: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, project_id, normalized_root, baseline_dir, workspace_dir,
                    baseline_hash, baseline_manifest_json, latest_job_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    project_id,
                    normalized_root,
                    baseline_dir,
                    workspace_dir,
                    baseline_hash,
                    json.dumps(baseline_manifest, ensure_ascii=False),
                    job_id,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, task_id, project_id, round_index, status, phase, revision,
                    codex_log_path, codex_stderr_path, model_used, reasoning_effort,
                    started_at, updated_at
                ) VALUES (?, ?, ?, 1, 'accepted', 'accepted', 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    task_id,
                    project_id,
                    codex_log_path,
                    codex_stderr_path,
                    model_used,
                    reasoning_effort,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO requests (request_id, payload_hash, task_id, job_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (request_id, payload_hash, task_id, job_id, now),
            )
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row)

    def register_continue_job(
        self,
        *,
        request_id: str,
        payload_hash: str,
        task_id: str,
        project_id: str,
        job_id: str,
        round_index: int,
        codex_log_path: str,
        codex_stderr_path: str,
        model_used: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, task_id, project_id, round_index, status, phase, revision,
                    codex_log_path, codex_stderr_path, model_used, reasoning_effort,
                    started_at, updated_at
                ) VALUES (?, ?, ?, ?, 'accepted', 'accepted', 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    task_id,
                    project_id,
                    round_index,
                    codex_log_path,
                    codex_stderr_path,
                    model_used,
                    reasoning_effort,
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE tasks SET latest_job_id = ? WHERE task_id = ?",
                (job_id, task_id),
            )
            conn.execute(
                """
                INSERT INTO requests (request_id, payload_hash, task_id, job_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (request_id, payload_hash, task_id, job_id, now),
            )
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row)

    def release_project_slot(self, normalized_root: str, job_id: str) -> None:
        with self._immediate_tx() as conn:
            conn.execute(
                "DELETE FROM project_locks WHERE normalized_root = ? AND job_id = ?",
                (normalized_root, job_id),
            )
        self._release_os_lock(normalized_root)

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any]:
        if not fields:
            row = self.get_job(job_id)
            if row is None:
                raise KeyError(job_id)
            return row
        with self._immediate_tx() as conn:
            cur = conn.execute("SELECT status, revision FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if cur is None:
                raise KeyError(job_id)
            # Terminal state is write-once (except updating verification/snapshot before completion)
            if cur["status"] in TERMINAL_STATES and "status" in fields and fields["status"] != cur["status"]:
                row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                return dict(row)

            fields["revision"] = int(cur["revision"]) + 1
            fields["updated_at"] = utc_now()
            if fields.get("status") in TERMINAL_STATES and "finished_at" not in fields:
                fields["finished_at"] = fields["updated_at"]

            cols = ", ".join(f"{k} = ?" for k in fields)
            vals = list(fields.values()) + [job_id]
            conn.execute(f"UPDATE jobs SET {cols} WHERE job_id = ?", vals)
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row)

    def update_job_progress(
        self,
        job_id: str,
        *,
        phase_detail: str | None = None,
        step_count: int | None = None,
        last_event_at: str | None = None,
        telemetry_json: str | None = None,
    ) -> None:
        """Update display progress without advancing the lifecycle revision."""
        with closing(self._connect()) as conn:
            conn.execute(
                f"""
                UPDATE jobs
                SET phase_detail = COALESCE(?, phase_detail),
                    step_count = COALESCE(?, step_count),
                    last_event_at = COALESCE(?, last_event_at),
                    telemetry_json = COALESCE(?, telemetry_json),
                    updated_at = ?
                WHERE job_id = ? AND status NOT IN ({_TERMINAL_PLACEHOLDERS})
                """,
                (phase_detail, step_count, last_event_at, telemetry_json, utc_now(), job_id, *_TERMINAL_PARAMS),
            )

    def update_job_telemetry(self, job_id: str, telemetry: dict[str, Any]) -> None:
        """Persist final or intermediate structured telemetry JSON for a job."""
        payload = json.dumps(telemetry, ensure_ascii=False)
        with self._immediate_tx() as conn:
            conn.execute(
                "UPDATE jobs SET telemetry_json = ?, updated_at = ? WHERE job_id = ?",
                (payload, utc_now(), job_id),
            )

    def record_quota_sample(
        self,
        engine: str,
        pool_key: str,
        window_name: str,
        *,
        used_percent: float | None,
        remaining_percent: float | None,
        resets_at: str | None = None,
        observed_at: str | None = None,
    ) -> bool:
        """Append a historical quota sample when readings change or time advances."""
        obs = (observed_at or utc_now()).strip()
        used_v = round(float(used_percent), 2) if used_percent is not None else None
        rem_v = round(float(remaining_percent), 2) if remaining_percent is not None else None
        with self._immediate_tx() as conn:
            latest = conn.execute(
                """
                SELECT used_percent, remaining_percent, resets_at, observed_at
                FROM quota_samples
                WHERE engine = ? AND pool_key = ? AND window_name = ?
                ORDER BY observed_at DESC, rowid DESC
                LIMIT 1
                """,
                (engine, pool_key, window_name),
            ).fetchone()
            if latest is not None:
                if str(latest["observed_at"]) == obs:
                    return False
                same_vals = (
                    latest["used_percent"] == used_v
                    and latest["remaining_percent"] == rem_v
                    and (latest["resets_at"] or "") == (resets_at or "")
                )
                if same_vals:
                    try:
                        prev_ts = datetime.fromisoformat(str(latest["observed_at"]).replace("Z", "+00:00")).timestamp()
                        cur_ts = datetime.fromisoformat(obs.replace("Z", "+00:00")).timestamp()
                        if abs(cur_ts - prev_ts) < 60.0:
                            return False
                    except ValueError:
                        return False
            sample_id = f"qs_{uuid.uuid4().hex}"
            conn.execute(
                """
                INSERT INTO quota_samples (
                    sample_id, engine, pool_key, window_name,
                    used_percent, remaining_percent, resets_at, observed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sample_id, engine, pool_key, window_name, used_v, rem_v, resets_at, obs),
            )
            conn.execute(
                """
                DELETE FROM quota_samples
                WHERE sample_id IN (
                    SELECT sample_id FROM quota_samples
                    WHERE engine = ? AND pool_key = ? AND window_name = ?
                    ORDER BY observed_at DESC, rowid DESC
                    LIMIT -1 OFFSET 1000
                )
                """,
                (engine, pool_key, window_name),
            )
            return True

    def list_quota_samples(
        self,
        engine: str,
        pool_key: str | None = None,
        window_name: str | None = None,
        *,
        limit: int = 200,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return historical quota samples sorted chronologically ascending."""
        clauses = ["engine = ?"]
        params: list[Any] = [engine]
        if pool_key is not None:
            clauses.append("pool_key = ?")
            params.append(pool_key)
        if window_name is not None:
            clauses.append("window_name = ?")
            params.append(window_name)
        if since is not None:
            clauses.append("observed_at >= ?")
            params.append(since)
        where_sql = " AND ".join(clauses)
        params.append(int(limit))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM quota_samples
                WHERE {where_sql}
                ORDER BY observed_at DESC, rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        with self._immediate_tx() as conn:
            cols = ", ".join(f"{k} = ?" for k in fields)
            vals = list(fields.values()) + [task_id]
            conn.execute(f"UPDATE tasks SET {cols} WHERE task_id = ?", vals)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            return dict(row) if row else None

    def record_apply_history(
        self,
        *,
        project_id: str,
        normalized_root: str,
        task_id: str,
        snapshot_id: str,
        backup_dir: str,
        applied_files: list[str],
        job_id: str | None = None,
        partial: bool = False,
        summary: str | None = None,
        history_id: str | None = None,
        applied_at: str | None = None,
        rolled_back_at: str | None = None,
        update_task: bool = False,
    ) -> str:
        history_id = history_id or f"apply_{uuid.uuid4().hex}"
        applied_at = applied_at or utc_now()
        with self._immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO apply_history (
                    history_id, project_id, normalized_root, task_id, job_id, snapshot_id,
                    backup_dir, applied_files_json, partial, summary, applied_at, rolled_back_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (history_id, project_id, normalized_root, task_id, job_id, snapshot_id,
                 backup_dir, json.dumps(applied_files, ensure_ascii=False), partial, summary, applied_at, rolled_back_at),
            )
            if update_task:
                conn.execute(
                    "UPDATE tasks SET applied_at = ?, rolled_back_at = NULL, backup_dir = ? WHERE task_id = ?",
                    (applied_at, backup_dir, task_id),
                )
        return history_id

    @staticmethod
    def _apply_history_row(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["applied_files"] = json.loads(result.pop("applied_files_json"))
        result["partial"] = bool(result["partial"])
        return result

    def list_apply_history(self, project_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM apply_history WHERE project_id = ? ORDER BY applied_at DESC, rowid DESC LIMIT ?",
                (project_id, limit),
            )
            return [self._apply_history_row(row) for row in rows]

    def get_apply_history(self, history_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM apply_history WHERE history_id = ?", (history_id,)).fetchone()
            return self._apply_history_row(row) if row else None

    def mark_apply_history_rolled_back(self, history_id: str, *, update_task: bool = False) -> None:
        with self._immediate_tx() as conn:
            row = conn.execute(
                """
                UPDATE apply_history SET rolled_back_at = COALESCE(rolled_back_at, ?) WHERE history_id = ?
                RETURNING task_id, backup_dir, rolled_back_at
                """,
                (utc_now(), history_id),
            ).fetchone()
            if row is not None and update_task:
                conn.execute(
                    """
                    UPDATE tasks SET applied_at = NULL, rolled_back_at = ?
                    WHERE task_id = ? AND backup_dir = ?
                    """,
                    (row["rolled_back_at"], row["task_id"], row["backup_dir"]),
                )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? ORDER BY round_index ASC",
                (task_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_tasks(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC").fetchall()
            return [dict(r) for r in rows]

    def active_task_ids(self) -> set[str]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT DISTINCT task_id FROM jobs WHERE status NOT IN ({_TERMINAL_PLACEHOLDERS})",
                _TERMINAL_PARAMS,
            )
            return {r["task_id"] for r in rows}

    def list_all_jobs(self, limit: int = 500) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT
                    j.*,
                    t.applied_at AS task_applied_at,
                    t.rolled_back_at AS task_rolled_back_at,
                    t.backup_dir AS task_backup_dir,
                    t.workspace_dir AS task_workspace_dir,
                    t.thread_id AS task_thread_id,
                    CASE WHEN t.thread_id IS NOT NULL AND t.thread_id != '' THEN 1 ELSE 0 END AS task_has_thread
                FROM jobs j
                LEFT JOIN tasks t ON j.task_id = t.task_id
                ORDER BY j.started_at DESC, j.rowid DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_all_job_metrics_rows(self) -> list[dict[str, Any]]:
        """Return uncapped job telemetry rows for exact overview analytics."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT
                    j.job_id,
                    j.task_id,
                    j.project_id,
                    j.round_index,
                    j.status,
                    j.phase,
                    j.error_code,
                    j.error_message,
                    j.verification_status,
                    j.verification_json,
                    j.usage_json,
                    j.telemetry_json,
                    j.summary,
                    j.model_used,
                    j.reasoning_effort,
                    j.elapsed_seconds,
                    j.step_count,
                    j.started_at,
                    j.updated_at,
                    j.finished_at,
                    t.applied_at AS task_applied_at,
                    t.rolled_back_at AS task_rolled_back_at
                FROM jobs j
                LEFT JOIN tasks t ON j.task_id = t.task_id
                ORDER BY j.started_at DESC, j.rowid DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def quarantine_project(self, normalized_root: str, project_id: str, reason: str, job_id: str | None = None) -> None:
        with self._immediate_tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO quarantine (normalized_root, project_id, reason, job_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (normalized_root, project_id, reason, job_id, utc_now()),
            )

    def list_quarantine(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM quarantine ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def clear_quarantine(self, project_id: str) -> int:
        with self._immediate_tx() as conn:
            cur = conn.execute("DELETE FROM quarantine WHERE project_id = ?", (project_id,))
            return cur.rowcount

    def recover_orphaned_jobs(self) -> list[dict[str, Any]]:
        """Recover interrupted in-flight jobs on startup by marking failed and quarantining projects."""
        recovered: list[dict[str, Any]] = []
        with self._immediate_tx() as conn:
            rows = conn.execute(
                """
                SELECT j.*, t.normalized_root
                FROM jobs j
                JOIN tasks t ON j.task_id = t.task_id
                WHERE j.status NOT IN ('completed', 'failed', 'timed_out', 'cancelled')
                """
            ).fetchall()
            now = utc_now()
            for r in rows:
                norm_root = r["normalized_root"]
                # Only recover if no other live bridge process currently holds the OS lock
                try:
                    self._acquire_os_lock(norm_root)
                except ProjectBusyError:
                    continue
                try:
                    pid_val = r["pid"]
                    confirmed_dead = isinstance(pid_val, int) and pid_val > 0 and _is_pid_alive(pid_val) is False
                    err_msg = (
                        "Bridge restarted while job was in flight; recorded Codex PID confirmed exited."
                        if confirmed_dead
                        else "Bridge restarted while job was in flight; workspace preserved for inspection."
                    )
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed',
                            phase = 'failed',
                            revision = revision + 1,
                            error_code = 'BRIDGE_RESTARTED_INTERRUPTED',
                            error_message = ?,
                            updated_at = ?,
                            finished_at = ?
                        WHERE job_id = ?
                        """,
                        (err_msg, now, now, r["job_id"]),
                    )
                    conn.execute(
                        "DELETE FROM project_locks WHERE normalized_root = ? AND job_id = ?",
                        (norm_root, r["job_id"]),
                    )
                    if not confirmed_dead:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO quarantine (normalized_root, project_id, reason, job_id, created_at)
                            VALUES (?, ?, 'BRIDGE_RESTARTED_INTERRUPTED', ?, ?)
                            """,
                            (norm_root, r["project_id"], r["job_id"], now),
                        )
                    recovered.append({
                        "job_id": r["job_id"],
                        "project_id": r["project_id"],
                        "quarantined": not confirmed_dead,
                    })
                finally:
                    self._release_os_lock(norm_root)
        return recovered
