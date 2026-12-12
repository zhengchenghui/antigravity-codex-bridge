import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from ag_codex_bridge.config import (
    CheckConfig,
    ConfigError,
    DEFAULT_IGNORE_PATTERNS,
    ProjectConfig,
    resolve_within_root,
)
from ag_codex_bridge.snapshot import (
    SnapshotError,
    compute_snapshot,
    create_task_dirs,
    rollback_from_backup,
    safe_apply_to_source,
)


class SnapshotTests(unittest.TestCase):
    def test_utf8_character_split_across_hash_chunks_has_unified_diff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            # Each prefix line has 64 bytes, putting the first byte of 中 at offset 65535.
            prefix = (b"a" * 63 + b"\n") * 1023 + b"b" * 63
            suffix = (b"c" * 63 + b"\n") * 400
            old = prefix + "中文旧行\n".encode("utf-8") + suffix
            new = prefix + "中文新行\n".encode("utf-8") + suffix
            self.assertEqual(len(prefix), 65535)
            self.assertGreater(len(old), 65536)
            (source / "app.ts").write_bytes(old)

            project = ProjectConfig(project_id="demo", root_dir=source)
            baseline, workspace, manifest, _ = create_task_dirs(project, root / "task")
            self.assertFalse(manifest["app.ts"]["is_binary"])
            (workspace / "app.ts").write_bytes(new)
            (workspace / "invalid.txt").write_bytes(prefix + b"\xe4")
            (workspace / "nul.txt").write_bytes(new + b"\x00")

            snapshot = compute_snapshot(baseline, workspace, project.ignore_patterns)
            entries = {entry["rel_path"]: entry for entry in snapshot["entries"]}
            entry = entries["app.ts"]
            self.assertFalse(entry["is_binary"])
            self.assertTrue(entry["diff"].startswith("--- baseline/app.ts\n+++ workspace/app.ts\n@@"))
            self.assertIn("-" + "b" * 63 + "中文旧行\n", entry["diff"])
            self.assertIn("+" + "b" * 63 + "中文新行\n", entry["diff"])
            self.assertTrue(entries["invalid.txt"]["is_binary"])
            self.assertTrue(entries["nul.txt"]["is_binary"])
            self.assertEqual((entries["nul.txt"]["additions"], entries["nul.txt"]["deletions"]), (0, 0))

    def test_selected_apply_and_rollback_validate_paths_and_ignore_unselected_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            (source / "draft").mkdir()
            (source / "draft" / "edit.txt").write_bytes(b"old")
            (source / "deleted.txt").write_bytes(b"restore me\n")
            (source / "unselected.txt").write_bytes(b"before\n")
            project = ProjectConfig("demo", source)
            baseline, workspace, originals, _ = create_task_dirs(project, root / "task")
            (workspace / "draft" / "edit.txt").write_bytes(b"new\nextra")
            (workspace / "deleted.txt").unlink()
            (workspace / "unselected.txt").write_bytes(b"candidate\n")
            snap = compute_snapshot(baseline, workspace, project.ignore_patterns)
            edit = next(entry for entry in snap["entries"] if entry["rel_path"] == "draft/edit.txt")
            self.assertEqual((edit["additions"], edit["deletions"]), (2, 1))

            (workspace / "unselected.txt").unlink()
            (source / "unselected.txt").write_bytes(b"manual edit\n")
            backup = root / "backup"
            for selection in ([], ["missing.txt"], ["../outside"], ["deleted.txt", "C:outside"]):
                with self.subTest(selection=selection), self.assertRaises(SnapshotError):
                    safe_apply_to_source(project, originals, workspace, snap, backup, selected_paths=selection)
            self.assertFalse(backup.exists())

            result = safe_apply_to_source(
                project, originals, workspace, snap, backup,
                selected_paths=[r".\draft\EDIT.txt", "draft/edit.txt", "deleted.txt"],
            )
            self.assertTrue(result["partial"])
            self.assertEqual(result["applied_paths"], ["deleted.txt", "draft/edit.txt"])
            self.assertFalse((backup / "files" / "unselected.txt").exists())
            self.assertEqual((source / "unselected.txt").read_bytes(), b"manual edit\n")
            self.assertFalse((source / "deleted.txt").exists())

            for selection in ([], ["unselected.txt"]):
                with self.subTest(selection=selection), self.assertRaises(SnapshotError):
                    rollback_from_backup(project, backup, selected_paths=selection)
            (source / "draft" / "edit.txt").write_bytes(b"post-apply edit")
            result = rollback_from_backup(project, backup, selected_paths=["deleted.txt"])
            self.assertEqual(result["rolled_back_paths"], ["deleted.txt"])
            self.assertEqual(result["remaining_paths"], ["draft/edit.txt"])
            (source / "deleted.txt").write_bytes(b"edit after rollback")
            result = rollback_from_backup(project, backup, force=True)
            self.assertEqual(result["rolled_back_paths"], ["draft/edit.txt"])
            self.assertEqual(result["remaining_paths"], [])
            self.assertEqual((source / "deleted.txt").read_bytes(), b"edit after rollback")
            self.assertEqual((source / "draft" / "edit.txt").read_bytes(), b"old")

    def test_snapshot_ignores_env_and_detects_content_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src_proj"
            src.mkdir()
            (src / "app.py").write_text("print('v1')\n", encoding="utf-8")
            (src / "logo.bin").write_bytes(b"\x00\x01\x02\x03")
            (src / ".env").write_text("SECRET=123\n", encoding="utf-8")
            (src / "node_modules").mkdir()
            (src / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")

            proj = ProjectConfig(
                project_id="p1",
                root_dir=src,
                ignore_patterns=DEFAULT_IGNORE_PATTERNS,
                required_checks=(),
                checks={"unit": CheckConfig("unit", ["python", "-V"])},
            )
            task_dir = root / "task_1"
            base_dir, work_dir, manifest, b_hash = create_task_dirs(proj, task_dir)

            self.assertIn("app.py", manifest)
            self.assertIn("logo.bin", manifest)
            self.assertNotIn(".env", manifest)
            self.assertNotIn("node_modules/pkg.js", manifest)
            self.assertFalse((work_dir / ".env").exists())

            # Modify app.py, add a nested file, delete logo.bin, touch an out-of-scope file.
            (work_dir / "app.py").write_text("print('v2')\n", encoding="utf-8")
            added_rel = "new/nested/new.txt"
            (work_dir / added_rel).parent.mkdir(parents=True)
            (work_dir / added_rel).write_text("hello\n", encoding="utf-8")
            (work_dir / "logo.bin").unlink()
            (work_dir / "forbidden.txt").write_text("oops\n", encoding="utf-8")

            snap1 = compute_snapshot(
                base_dir,
                work_dir,
                proj.ignore_patterns,
                allowed_paths=["app.py", added_rel, "logo.bin"],
                forbidden_paths=["forbidden.txt"],
            )
            self.assertEqual(snap1["added"], ["forbidden.txt", added_rel])
            self.assertEqual(snap1["modified"], ["app.py"])
            self.assertEqual(snap1["deleted"], ["logo.bin"])
            self.assertEqual(snap1["out_of_scope"], ["forbidden.txt"])

            # Same changed path list, different file content -> snapshot_id MUST change
            (work_dir / "app.py").write_text("print('v3')\n", encoding="utf-8")
            snap2 = compute_snapshot(base_dir, work_dir, proj.ignore_patterns)
            self.assertNotEqual(snap1["snapshot_id"], snap2["snapshot_id"])

            # Safe apply conflict detection
            (src / "app.py").write_text("print('manual edit')\n", encoding="utf-8")
            with self.assertRaises(SnapshotError):
                safe_apply_to_source(proj, manifest, work_dir, snap2, root / "bak_fail")

            # Restore source to baseline and apply cleanly with backup
            (src / "app.py").write_text("print('v1')\n", encoding="utf-8")
            backup_dir = root / "bak_ok"
            res = safe_apply_to_source(proj, manifest, work_dir, snap2, backup_dir)
            self.assertEqual(res["applied_count"], 4)
            self.assertEqual(
                set(res["applied"]),
                {"modified: app.py", "added: forbidden.txt", "deleted: logo.bin", f"added: {added_rel}"},
            )
            self.assertEqual(res["backup_dir"], str(backup_dir))
            self.assertEqual((src / "app.py").read_text(encoding="utf-8"), "print('v3')\n")
            self.assertFalse((src / "logo.bin").exists())
            self.assertEqual((src / added_rel).read_text(encoding="utf-8"), "hello\n")
            self.assertEqual((backup_dir / "files/app.py").read_text(encoding="utf-8"), "print('v1')\n")
            self.assertEqual((backup_dir / "files/logo.bin").read_bytes(), b"\x00\x01\x02\x03")
            self.assertFalse((backup_dir / "files" / added_rel).exists())

            manifest_path = backup_dir / "rollback_manifest.json"
            self.assertEqual(Path(res["manifest_path"]), manifest_path)
            rollback_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(rollback_manifest["snapshot_id"], snap2["snapshot_id"])
            self.assertIsNotNone(datetime.fromisoformat(rollback_manifest["applied_at"]).tzinfo)
            self.assertEqual(len(rollback_manifest["entries"]), res["applied_count"])
            entries = {entry["rel_path"]: entry for entry in rollback_manifest["entries"]}
            for rel, kind, had_original in (
                ("app.py", "modified", True),
                ("logo.bin", "deleted", True),
                ("forbidden.txt", "added", False),
                (added_rel, "added", False),
            ):
                with self.subTest(rel=rel):
                    self.assertEqual(entries[rel]["change_type"], kind)
                    self.assertIs(entries[rel]["had_original"], had_original)
                    digest = None if kind == "deleted" else hashlib.sha256((src / rel).read_bytes()).hexdigest()
                    self.assertEqual(entries[rel]["applied_sha256"], digest)

            result = rollback_from_backup(proj, backup_dir)
            self.assertEqual(result["rolled_back_count"], 4)
            self.assertEqual((src / "app.py").read_text(encoding="utf-8"), "print('v1')\n")
            self.assertEqual((src / "logo.bin").read_bytes(), b"\x00\x01\x02\x03")
            self.assertFalse((src / "forbidden.txt").exists())
            self.assertFalse((src / "new").exists())
            self.assertTrue(src.is_dir())
            self.assertEqual((src / ".env").read_text(encoding="utf-8"), "SECRET=123\n")

    def test_rollback_conflict_protects_later_edits_and_force_restores_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "project"
            src.mkdir()
            (src / "mod.txt").write_bytes(b"original modified")
            (src / "removed.txt").write_bytes(b"original deleted")
            proj = ProjectConfig(project_id="p1", root_dir=src)
            base_dir, work_dir, manifest, _ = create_task_dirs(proj, root / "task")
            (work_dir / "mod.txt").write_bytes(b"applied")
            (work_dir / "removed.txt").unlink()
            (work_dir / "new").mkdir()
            (work_dir / "new/added.txt").write_bytes(b"added")
            snap = compute_snapshot(base_dir, work_dir, proj.ignore_patterns)
            backup_dir = root / "backup"
            safe_apply_to_source(proj, manifest, work_dir, snap, backup_dir)

            edits = {
                "mod.txt": b"edited after apply",
                "removed.txt": b"recreated after apply",
                "new/added.txt": b"edited new file after apply",
                "new/keep.txt": b"unrelated file",
            }
            for rel, content in edits.items():
                (src / rel).write_bytes(content)
            with self.assertRaisesRegex(SnapshotError, "Rollback conflict") as exc:
                rollback_from_backup(proj, backup_dir)
            for rel, content in edits.items():
                self.assertEqual((src / rel).read_bytes(), content)
            for rel in ("mod.txt", "removed.txt", "new/added.txt"):
                self.assertIn(rel, str(exc.exception))

            result = rollback_from_backup(proj, backup_dir, force=True)
            self.assertEqual(result["rolled_back_count"], 3)
            self.assertEqual((src / "mod.txt").read_bytes(), b"original modified")
            self.assertEqual((src / "removed.txt").read_bytes(), b"original deleted")
            self.assertFalse((src / "new/added.txt").exists())
            self.assertEqual((src / "new/keep.txt").read_bytes(), edits["new/keep.txt"])

    def test_resolve_within_root_rejects_escapes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            ok = resolve_within_root(root, "sub/file.py")
            self.assertEqual(ok.name, "file.py")

            for bad in ("../outside.py", "sub/../../x", "C:\\Windows\\win.ini", "/etc/passwd", ""):
                with self.assertRaises(ConfigError):
                    resolve_within_root(root, bad)


if __name__ == "__main__":
    unittest.main()
