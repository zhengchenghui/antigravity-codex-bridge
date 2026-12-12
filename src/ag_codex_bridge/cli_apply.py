"""Explicit user CLI to inspect, apply, roll back, discard, or unquarantine tasks."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .config import load_config
from .db import BridgeDB
from .manager import BridgeManager


def cmd_list(cfg_path: Path | None) -> int:
    cfg = load_config(cfg_path)
    cfg.ensure_dirs()
    db = BridgeDB(cfg.db_path, cfg.locks_dir)
    tasks = db.list_tasks()
    quarantines = db.list_quarantine()

    if quarantines:
        print("== Quarantined Projects ==")
        for q in quarantines:
            print(f"  - {q['project_id']} | reason={q['reason']} | job={q['job_id']} | at={q['created_at']}")
        print()

    if not tasks:
        print("No tasks recorded.")
        return 0

    print("== Tasks ==")
    for t in tasks:
        jobs = db.list_jobs_for_task(t["task_id"])
        last = jobs[-1] if jobs else {}
        print(
            f"  - {t['task_id']} | project={t['project_id']} | status={last.get('status')} "
            f"| verify={last.get('verification_status')} | applied={t.get('applied_at') or 'no'} "
            f"| snapshot={t.get('latest_snapshot_id')}"
        )
    return 0


def cmd_apply(task_id: str, cfg_path: Path | None) -> int:
    manager = BridgeManager(load_config(cfg_path), config_path=cfg_path)
    res = manager.apply_task(task_id)
    if not res["ok"]:
        print(f"Apply aborted: {res['error_message']}", file=sys.stderr)
        return 2
    print(json.dumps(res["apply_result"], ensure_ascii=False, indent=2))
    return 0


def cmd_rollback(task_id: str, cfg_path: Path | None, force: bool = False) -> int:
    manager = BridgeManager(load_config(cfg_path), config_path=cfg_path)
    res = manager.rollback_task(task_id, force=force)
    if not res["ok"]:
        print(f"Rollback aborted: {res['error_message']}", file=sys.stderr)
        return 2
    print(json.dumps(res["rollback_result"], ensure_ascii=False, indent=2))
    return 0


def cmd_discard(task_id: str, cfg_path: Path | None) -> int:
    cfg = load_config(cfg_path)
    db = BridgeDB(cfg.db_path, cfg.locks_dir)
    task = db.get_task(task_id)
    if task is None:
        print(f"Error: task {task_id!r} not found.", file=sys.stderr)
        return 1
    jobs = db.list_jobs_for_task(task_id)
    if any(j["status"] not in ("completed", "failed", "timed_out", "cancelled") for j in jobs):
        print("Error: task still has an active job; cancel it first.", file=sys.stderr)
        return 1
    task_dir = cfg.tasks_dir / task_id
    if task_dir.exists():
        shutil.rmtree(task_dir)
    print(f"Discarded task workspace files for {task_id}.")
    return 0


def cmd_clear_quarantine(project_id: str, cfg_path: Path | None) -> int:
    cfg = load_config(cfg_path)
    db = BridgeDB(cfg.db_path, cfg.locks_dir)
    removed = db.clear_quarantine(project_id)
    print(f"Cleared {removed} quarantine entry(s) for project {project_id!r}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ag-codex-apply", description="Safe Mode-A apply and rollback CLI.")
    parser.add_argument("--config", type=Path, default=None, help="Optional config.json override.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List tasks and quarantined projects.")
    p_apply = sub.add_parser("apply", help="Safely apply latest task snapshot to source directory.")
    p_apply.add_argument("task_id")

    p_rollback = sub.add_parser("rollback", help="Undo the last apply from its rollback backup.")
    p_rollback.add_argument("task_id")
    p_rollback.add_argument("--force", action="store_true", help="Overwrite edits made after apply.")

    p_discard = sub.add_parser("discard", help="Delete task sandbox directories.")
    p_discard.add_argument("task_id")

    p_cq = sub.add_parser("clear-quarantine", help="Clear quarantine lock for a project.")
    p_cq.add_argument("project_id")

    args = parser.parse_args(argv)
    if args.command == "list":
        return cmd_list(args.config)
    if args.command == "apply":
        return cmd_apply(args.task_id, args.config)
    if args.command == "rollback":
        return cmd_rollback(args.task_id, args.config, force=args.force)
    if args.command == "discard":
        return cmd_discard(args.task_id, args.config)
    if args.command == "clear-quarantine":
        return cmd_clear_quarantine(args.project_id, args.config)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
