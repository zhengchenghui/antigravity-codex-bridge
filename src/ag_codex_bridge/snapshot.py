"""Mode A (no-Git) local directory isolation, SHA-256 snapshot, diff, and safe apply."""

from __future__ import annotations

import codecs
import difflib
import fnmatch
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json, replace_with_retry
from .config import ConfigError, ProjectConfig, is_reparse_point, resolve_within_root

MAX_INLINE_DIFF_FILE_BYTES = 512 * 1024
ROLLBACK_MANIFEST = "rollback_manifest.json"


class SnapshotError(RuntimeError):
    """Raised on snapshot, scope, or safe-apply conflict errors."""


@dataclass(frozen=True)
class FileRecord:
    rel_path: str
    size: int
    sha256: str
    is_binary: bool


def _matches_ignore(rel_path: str, name: str, ignore_patterns: tuple[str, ...]) -> bool:
    for pat in ignore_patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat):
            return True
    return False


def _is_binary_bytes(data: bytes, decoder: codecs.IncrementalDecoder, *, final: bool = False) -> bool:
    if b"\x00" in data:
        return True
    try:
        decoder.decode(data, final=final)
        return False
    except UnicodeDecodeError:
        return True


def _hash_file(path: Path) -> tuple[int, str, bool]:
    h = hashlib.sha256()
    size = 0
    is_binary = False
    decoder = codecs.getincrementaldecoder("utf-8")()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            is_binary = is_binary or _is_binary_bytes(chunk, decoder)
            size += len(chunk)
            h.update(chunk)
    return size, h.hexdigest(), is_binary or _is_binary_bytes(b"", decoder, final=True)


def scan_directory(root: Path, ignore_patterns: tuple[str, ...]) -> dict[str, FileRecord]:
    """Scan root directory skipping ignored patterns and reparse points."""
    records: dict[str, FileRecord] = {}
    if not root.exists():
        return records

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur_dir = Path(dirpath)
        rel_dir = cur_dir.relative_to(root)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = cur_dir / d
            rel_d = (rel_dir / d).as_posix() if rel_dir != Path(".") else d
            if is_reparse_point(full_d):
                continue
            if _matches_ignore(rel_d, d, ignore_patterns):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in sorted(filenames):
            full_f = cur_dir / fn
            if is_reparse_point(full_f):
                continue
            rel_f = (rel_dir / fn).as_posix() if rel_dir != Path(".") else fn
            if _matches_ignore(rel_f, fn, ignore_patterns):
                continue
            size, digest, is_bin = _hash_file(full_f)
            records[rel_f] = FileRecord(rel_path=rel_f, size=size, sha256=digest, is_binary=is_bin)
    return records


def manifest_hash(manifest: dict[str, FileRecord]) -> str:
    """Compute a deterministic overall SHA-256 over relative paths and content hashes."""
    h = hashlib.sha256()
    for rel in sorted(manifest):
        rec = manifest[rel]
        h.update(f"{rel}\0{rec.size}\0{rec.sha256}\n".encode("utf-8"))
    return h.hexdigest()


def copy_filtered_tree(src: Path, dst: Path, ignore_patterns: tuple[str, ...]) -> None:
    """Copy src -> dst skipping ignored patterns and reparse points."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)

    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        cur_src = Path(dirpath)
        rel_dir = cur_src.relative_to(src)
        cur_dst = dst / rel_dir
        cur_dst.mkdir(parents=True, exist_ok=True)

        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = cur_src / d
            rel_d = (rel_dir / d).as_posix() if rel_dir != Path(".") else d
            if is_reparse_point(full_d) or _matches_ignore(rel_d, d, ignore_patterns):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in sorted(filenames):
            full_f = cur_src / fn
            rel_f = (rel_dir / fn).as_posix() if rel_dir != Path(".") else fn
            if is_reparse_point(full_f) or _matches_ignore(rel_f, fn, ignore_patterns):
                continue
            shutil.copy2(full_f, cur_dst / fn)


def create_task_dirs(project: ProjectConfig, task_dir: Path) -> tuple[Path, Path, dict[str, Any], str]:
    """Create read-only baseline and writable workspace copies for a task."""
    baseline_dir = task_dir / "baseline"
    workspace_dir = task_dir / "workspace"
    copy_filtered_tree(project.root_dir, baseline_dir, project.ignore_patterns)
    copy_filtered_tree(baseline_dir, workspace_dir, project.ignore_patterns)

    records = scan_directory(baseline_dir, project.ignore_patterns)
    b_hash = manifest_hash(records)
    manifest_dict = {
        rel: {"size": rec.size, "sha256": rec.sha256, "is_binary": rec.is_binary}
        for rel, rec in records.items()
    }
    return baseline_dir, workspace_dir, manifest_dict, b_hash


def _is_path_in_scope(
    rel_path: str,
    allowed_paths: list[str] | None,
    forbidden_paths: list[str] | None,
) -> bool:
    norm = rel_path.replace("\\", "/")
    if forbidden_paths:
        for pat in forbidden_paths:
            p = pat.replace("\\", "/").rstrip("/")
            if norm == p or norm.startswith(p + "/") or fnmatch.fnmatch(norm, p):
                return False
    if allowed_paths:
        for pat in allowed_paths:
            p = pat.replace("\\", "/").rstrip("/")
            if p in (".", "*") or norm == p or norm.startswith(p + "/") or fnmatch.fnmatch(norm, p):
                return True
        return False
    return True


def _build_unified_diff(
    rel_path: str,
    base_file: Path | None,
    work_file: Path | None,
    is_binary: bool,
) -> str:
    if is_binary:
        return f"[binary file changed: {rel_path}]"
    if (base_file and base_file.stat().st_size > MAX_INLINE_DIFF_FILE_BYTES) or (
        work_file and work_file.stat().st_size > MAX_INLINE_DIFF_FILE_BYTES
    ):
        return f"[diff omitted: file exceeds {MAX_INLINE_DIFF_FILE_BYTES} bytes: {rel_path}]"

    old_lines = (
        base_file.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        if base_file and base_file.exists()
        else []
    )
    new_lines = (
        work_file.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        if work_file and work_file.exists()
        else []
    )
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"baseline/{rel_path}",
            tofile=f"workspace/{rel_path}",
        )
    )
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff_lines)


def diff_line_counts(diff: str) -> tuple[int, int]:
    lines = diff.splitlines()
    additions = sum(line.startswith("+") and not line.startswith("+++") for line in lines)
    deletions = sum(line.startswith("-") and not line.startswith("---") for line in lines)
    return additions, deletions


def compute_snapshot(
    baseline_dir: Path,
    workspace_dir: Path,
    ignore_patterns: tuple[str, ...],
    allowed_paths: list[str] | None = None,
    forbidden_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Compare baseline and workspace, returning snapshot_id, summary, and entry diffs."""
    base_recs = scan_directory(baseline_dir, ignore_patterns)
    work_recs = scan_directory(workspace_dir, ignore_patterns)
    snap_id = manifest_hash(work_recs)

    all_paths = sorted(set(base_recs) | set(work_recs))
    entries: list[dict[str, Any]] = []
    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    out_of_scope: list[str] = []
    idx = 1

    for rel in all_paths:
        b = base_recs.get(rel)
        w = work_recs.get(rel)
        if b is None and w is not None:
            kind = "added"
            added.append(rel)
        elif b is not None and w is None:
            kind = "deleted"
            deleted.append(rel)
        elif b is not None and w is not None and b.sha256 != w.sha256:
            kind = "modified"
            modified.append(rel)
        else:
            continue

        in_scope = _is_path_in_scope(rel, allowed_paths, forbidden_paths)
        if not in_scope:
            out_of_scope.append(rel)

        is_bin = bool((b and b.is_binary) or (w and w.is_binary))
        diff_text = _build_unified_diff(
            rel,
            baseline_dir / rel if b else None,
            workspace_dir / rel if w else None,
            is_bin,
        )
        additions, deletions = diff_line_counts(diff_text)
        entries.append(
            {
                "entry_id": f"e{idx:03d}",
                "rel_path": rel,
                "change_type": kind,
                "is_binary": is_bin,
                "in_scope": in_scope,
                "baseline_sha256": b.sha256 if b else None,
                "workspace_sha256": w.sha256 if w else None,
                "workspace_size": w.size if w else 0,
                "diff": diff_text,
                "additions": additions,
                "deletions": deletions,
            }
        )
        idx += 1

    return {
        "snapshot_id": snap_id,
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "out_of_scope": out_of_scope,
        "total_changed": len(entries),
        "entries": entries,
    }


def save_snapshot(snapshot_path: Path, snapshot: dict[str, Any]) -> None:
    atomic_write_json(snapshot_path, snapshot, indent=2, trailing_newline=False)


def load_snapshot(snapshot_path: Path) -> dict[str, Any]:
    return json.loads(snapshot_path.read_text(encoding="utf-8"))


def _checked_file(root: Path, rel: str) -> Path:
    target = resolve_within_root(root, rel)
    if is_reparse_point(target) or (target.exists() and not target.is_file()):
        raise SnapshotError(f"File path conflict: {target}")
    for parent in target.parents:
        if parent == root:
            break
        if parent.exists() and not parent.is_dir():
            raise SnapshotError(f"Parent directory conflict: {parent}")
    return target


def _remove_empty_parents(path: Path, root: Path) -> None:
    for parent in path.parents:
        if parent == root:
            break
        try:
            parent.rmdir()
        except OSError:
            break


def _commit_source_changes(
    root: Path,
    changes: dict[Path, tuple[Path | None, str | None]],
    *,
    finalize: Callable[[], None] | None = None,
) -> None:
    """Stage replacements and recovery copies before atomically replacing individual files."""
    if not changes:
        return
    with tempfile.TemporaryDirectory(prefix=".ag-write-", dir=root) as tmp_dir:
        stage = Path(tmp_dir)
        originals: dict[Path, Path | None] = {}
        replacements: dict[Path, Path | None] = {}
        for index, (target, (replacement, expected_hash)) in enumerate(changes.items()):
            original = stage / f"{index}.old" if target.is_file() else None
            if original is not None:
                shutil.copy2(target, original)
            originals[target] = original

            staged = stage / f"{index}.new" if replacement is not None else None
            if staged is not None:
                shutil.copy2(replacement, staged)
                if expected_hash is not None and _hash_file(staged)[1] != expected_hash:
                    raise SnapshotError(f"Workspace snapshot drift detected: {target.relative_to(root)}")
            replacements[target] = staged

        written: list[Path] = []
        created_dirs: list[Path] = []
        try:
            for target, staged in replacements.items():
                if staged is None:
                    target.unlink(missing_ok=True)
                else:
                    if not target.parent.is_dir():
                        missing_dirs = [p for p in target.parents if p.is_relative_to(root) and not p.exists()]
                        created_dirs.extend(missing_dirs)
                        target.parent.mkdir(parents=True, exist_ok=True)
                    replace_with_retry(staged, target)
                written.append(target)
            if finalize is not None:
                finalize()
        except OSError:
            for target in reversed(written):
                original = originals[target]
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    replace_with_retry(original, target)
            for directory in created_dirs:
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise


def select_entries(entries: list[dict[str, Any]], selected_paths: list[str] | None) -> list[dict[str, Any]]:
    if selected_paths is None:
        return entries
    if not isinstance(selected_paths, list) or not selected_paths:
        raise SnapshotError("selected_paths must be a non-empty list of relative file paths.")

    selected = set()
    for path in selected_paths:
        if not isinstance(path, str) or not path.strip() or path.startswith(("/", "\\")) or ":" in path:
            raise SnapshotError(f"Invalid selected path: {path!r}")
        parts = [part for part in path.replace("\\", "/").split("/") if part not in ("", ".")]
        if not parts or ".." in parts:
            raise SnapshotError(f"Invalid selected path: {path!r}")
        selected.add(os.path.normcase("/".join(parts)))

    available = {os.path.normcase(entry["rel_path"]) for entry in entries}
    if unknown := selected - available:
        raise SnapshotError(f"selected_paths not found in snapshot or backup: {', '.join(sorted(unknown))}")
    return [entry for entry in entries if os.path.normcase(entry["rel_path"]) in selected]


def safe_apply_to_source(
    project: ProjectConfig,
    baseline_manifest: dict[str, Any],
    workspace_dir: Path,
    snapshot: dict[str, Any],
    backup_dir: Path,
    selected_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Check selected files, back up their originals, and apply the snapshot."""
    root = project.root_dir
    changes: dict[Path, tuple[Path | None, str | None]] = {}
    manifest_entries: list[dict[str, Any]] = []
    originals: dict[str, Path] = {}
    conflicts: list[str] = []
    applied: list[str] = []
    entries = select_entries(snapshot.get("entries") or [], selected_paths)
    try:
        for entry in entries:
            rel = entry["rel_path"]
            kind = entry["change_type"]
            target = _checked_file(root, rel)
            work_file = _checked_file(workspace_dir, rel)
            base_entry = baseline_manifest.get(rel)
            had_original = base_entry is not None
            expected_source = base_entry["sha256"] if had_original else None
            current_source = _hash_file(target)[1] if target.is_file() else None
            if current_source != expected_source:
                conflicts.append(rel)

            applied_sha256 = entry["workspace_sha256"]
            if kind == "deleted":
                if work_file.exists():
                    raise SnapshotError(f"Workspace snapshot drift detected: {rel}")
                work_file = None
            elif kind not in ("added", "modified") or not isinstance(applied_sha256, str):
                raise SnapshotError(f"Invalid snapshot entry: {rel}")
            elif not work_file.is_file():
                raise SnapshotError(f"Workspace snapshot drift detected: {rel}")

            if had_original:
                originals[rel] = target
            changes[target] = (work_file, applied_sha256)
            manifest_entries.append(
                {"rel_path": rel, "change_type": kind, "had_original": had_original, "applied_sha256": applied_sha256}
            )
            applied.append(f"{kind}: {rel}")

        if conflicts:
            raise SnapshotError("Source directory drift detected; apply aborted:\n- " + "\n- ".join(conflicts))

        manifest_path = _checked_file(backup_dir, ROLLBACK_MANIFEST)
        if manifest_path.exists():
            raise SnapshotError(f"Backup already has a rollback manifest: {manifest_path}")
        for rel, target in originals.items():
            backup = _checked_file(backup_dir, f"files/{rel}")
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
        save_snapshot(
            manifest_path,
            {
                "snapshot_id": snapshot["snapshot_id"],
                "applied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "partial": selected_paths is not None,
                "entries": manifest_entries,
            },
        )
        _commit_source_changes(root, changes)
    except (ConfigError, OSError) as exc:
        raise SnapshotError(f"Apply failed: {exc}") from exc

    return {
        "applied_count": len(applied),
        "applied": applied,
        "applied_paths": [entry["rel_path"] for entry in entries],
        "partial": selected_paths is not None,
        "backup_dir": str(backup_dir),
        "manifest_path": str(manifest_path),
    }


def _save_rollback_progress(path: Path, manifest: dict[str, Any]) -> None:
    atomic_write_json(path, manifest, indent=2, trailing_newline=False)


def rollback_from_backup(
    project: ProjectConfig, backup_dir: Path, force: bool = False, selected_paths: list[str] | None = None
) -> dict[str, Any]:
    """Restore selected backup entries and track which paths remain available to restore."""
    root = project.root_dir
    changes: dict[Path, tuple[Path | None, str | None]] = {}
    conflicts: list[str] = []
    added_files: list[Path] = []
    rolled_back: list[str] = []
    rolled_back_paths: list[str] = []
    try:
        manifest_path = _checked_file(backup_dir, ROLLBACK_MANIFEST)
        manifest = load_snapshot(manifest_path)
        if not isinstance(manifest["entries"], list) or not manifest["snapshot_id"] or not manifest["applied_at"]:
            raise SnapshotError("Invalid rollback manifest.")
        entries = select_entries(manifest["entries"], selected_paths)
        restored = set(manifest.get("rolled_back_paths", []))
        for entry in entries:
            rel = entry["rel_path"]
            if rel in restored:
                continue
            kind = entry["change_type"]
            had_original = entry["had_original"]
            applied_sha256 = entry["applied_sha256"]
            target = _checked_file(root, rel)
            if (
                target in changes
                or kind not in ("added", "modified", "deleted")
                or had_original is not (kind != "added")
                or (applied_sha256 is not None if kind == "deleted" else not isinstance(applied_sha256, str))
            ):
                raise SnapshotError(f"Invalid rollback entry: {rel}")

            exists = target.is_file()
            if not force:
                current_sha256 = _hash_file(target)[1] if exists else None
                if current_sha256 != applied_sha256:
                    conflicts.append(rel)

            backup = None
            if had_original:
                backup = _checked_file(backup_dir, f"files/{rel}")
                if not backup.is_file():
                    raise SnapshotError(f"Missing original in rollback backup: {rel}")
            elif exists:
                added_files.append(target)
            changes[target] = (backup, None)
            rolled_back.append(f"{kind}: {rel}")
            rolled_back_paths.append(rel)

        if conflicts:
            raise SnapshotError("Rollback conflict: source changed after apply:\n- " + "\n- ".join(conflicts))
        restored.update(rolled_back_paths)
        manifest["rolled_back_paths"] = sorted(restored)
        _commit_source_changes(root, changes, finalize=lambda: _save_rollback_progress(manifest_path, manifest))
        for target in added_files:
            _remove_empty_parents(target, root)
    except (ConfigError, OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotError(f"Rollback failed: {exc}") from exc

    return {
        "rolled_back_count": len(rolled_back),
        "rolled_back": rolled_back,
        "rolled_back_paths": rolled_back_paths,
        "remaining_paths": [entry["rel_path"] for entry in manifest["entries"] if entry["rel_path"] not in restored],
        "backup_dir": str(backup_dir),
    }
