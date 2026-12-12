import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ag_codex_bridge.codex_runner import build_task_prompt
from ag_codex_bridge.config import BridgeConfig, ConfigError, ProjectConfig, load_config, save_config
from ag_codex_bridge.db import BridgeDB
from ag_codex_bridge.manager import BridgeManager
from ag_codex_bridge.snapshot import compute_snapshot, safe_apply_to_source, save_snapshot


class Wave2FeaturesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "source"
        self.source.mkdir()
        self.config_path = self.root / "config.json"
        self.project = ProjectConfig("demo", self.source)
        self.cfg = BridgeConfig(
            codex_exe=self.root / "codex.exe", data_dir=self.root / "data",
            projects={"demo": self.project}, max_retained_tasks=0, max_retained_backups=0,
        )
        self.manager = BridgeManager(self.cfg, config_path=self.config_path)
        self.enterContext(patch.object(self.manager, "_discover_available_models", return_value=[]))
        self.enterContext(patch.object(self.manager, "_read_codex_quota_snapshot", return_value=None))
        self.enterContext(patch.object(self.manager, "_read_antigravity_quota_snapshot", return_value={"available": False, "accounts": [], "groups": []}))
        self.enterContext(patch("ag_codex_bridge.manager.resolve_codex_exe", return_value=None))

    async def _submit(self, request_id: str, **overrides):
        async def finish_job(**kwargs):
            job_id = kwargs["job_id"]
            self.manager.db.update_job(job_id, status="completed")
            self.manager.db.release_project_slot(kwargs["project"].normalized_root, job_id)

        with patch.object(self.manager, "_run_job", side_effect=finish_job) as run:
            job = await self.manager.submit({
                "request_id": request_id, "project_id": "demo", "goal": "Update paths",
                "acceptance_criteria": "Requested files change", "wait_seconds": 0, **overrides,
            })
            self.assertTrue(job["ok"], job)
            await asyncio.wait_for(self.manager._bg_tasks.pop(job["job_id"]), 5)
        return job, run.call_args.kwargs

    async def _capture_changes(self, paths: list[str]):
        for path in paths:
            (self.source / path).write_bytes(b"before\n")
        job, _ = await self._submit("capture")
        task = self.manager.db.get_task(job["task_id"])
        workspace = Path(task["workspace_dir"])
        for path in paths:
            (workspace / path).write_bytes(b"after\nextra\n")
        snapshot = compute_snapshot(Path(task["baseline_dir"]), workspace, self.project.ignore_patterns)
        snapshot_path = workspace.parent / "snapshot.json"
        save_snapshot(snapshot_path, snapshot)
        self.manager.db.update_job(
            job["job_id"], snapshot_path=str(snapshot_path), snapshot_id=snapshot["snapshot_id"],
            verification_json=json.dumps({"status": "passed", "checks": []}),
            usage_json=json.dumps({"input_tokens": 100, "cached_input_tokens": 65}),
        )
        return job, task, snapshot

    async def test_project_policy_round_trips_and_uses_submit_project_global_priority(self) -> None:
        self.cfg = replace(
            self.cfg, codex_model="global-model", codex_extra_args=("-c", 'model_reasoning_effort="medium"'),
            default_job_timeout_seconds=50,
        )
        save_config(self.cfg, self.config_path)
        self.manager.reload_config()
        # The same defaults also apply when loading a pre-Wave-2 config.
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        names = ("codex_model", "reasoning_effort", "timeout_seconds", "custom_instructions")
        for name in names:
            raw["projects"]["demo"].pop(name)
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(load_config(self.config_path).projects["demo"], self.project)

        global_job, global_run = await self._submit("global")
        self.assertEqual((global_job["model_used"], global_job["reasoning_effort"], global_run["timeout_s"]),
                         ("global-model", "medium", 50))

        policy = {"codex_model": "vendor/project:v2", "reasoning_effort": "high", "timeout_seconds": 12,
                  "custom_instructions": "保留既有接口。"}
        project_data = {"project_id": "demo", "root_dir": str(self.source)}
        saved = self.manager.upsert_project({**project_data, **policy})
        self.assertTrue(saved["ok"], saved)
        self.assertEqual({key: saved["state"]["projects"][0][key] for key in names}, policy)
        saved_project = load_config(self.config_path).projects["demo"]
        self.assertEqual({key: getattr(saved_project, key) for key in names}, policy)

        project_job, project_run = await self._submit("project")
        self.assertEqual((project_job["model_used"], project_job["reasoning_effort"], project_run["timeout_s"]),
                         ("vendor/project:v2", "high", 12))
        override_job, override_run = await self._submit(
            "override", model="once", reasoning_effort="default", timeout_seconds=4,
        )
        self.assertEqual((override_job["model_used"], override_job["reasoning_effort"], override_run["timeout_s"]),
                         ("once", "default", 4))
        self.assertEqual((override_run["model_override"], override_run["reasoning_effort_override"]),
                         ("once", "default"))
        instruction = project_run["project"].custom_instructions
        self.assertIn("【项目专属规范与约束】\n保留既有接口。", build_task_prompt({}, project_instructions=instruction))
        self.assertNotIn(instruction, build_task_prompt({}, is_continue=True, project_instructions=instruction))

        for key, invalid in (("codex_model", "bad model"), ("reasoning_effort", "extra"),
                             ("timeout_seconds", True), ("timeout_seconds", 0), ("custom_instructions", [])):
            with self.subTest(key=key, invalid=invalid):
                self.assertFalse(self.manager.upsert_project({**project_data, key: invalid})["ok"])
                raw["projects"]["demo"] = {"root_dir": str(self.source), key: invalid}
                self.config_path.write_text(json.dumps(raw), encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config(self.config_path)

    async def test_apply_history_tracks_generations_and_partial_rollback_conflicts(self) -> None:
        job, task, snap = await self._capture_changes(["a.txt", "b.txt", "c.txt"])
        task_id = task["task_id"]
        rejected = self.manager.apply_task(task_id, selected_paths=["a.txt", "missing.txt"])
        self.assertFalse(rejected["ok"])
        self.assertEqual(self.manager.db.list_apply_history("demo"), [])

        first = self.manager.apply_task(task_id, snap["snapshot_id"], selected_paths=["a.txt", "b.txt"])
        self.assertTrue(first["ok"], first)
        first_id = first["apply_result"]["history_id"]
        (self.source / "a.txt").write_bytes(b"later source edit")
        second = self.manager.apply_task(task_id, snap["snapshot_id"], selected_paths=["c.txt"])
        self.assertTrue(second["ok"], second)
        second_id = second["apply_result"]["history_id"]

        reopened = BridgeDB(self.cfg.db_path, self.cfg.locks_dir)
        stored = reopened.list_apply_history("demo")
        self.assertEqual([record["history_id"] for record in stored], [second_id, first_id])
        self.assertEqual(stored[1]["applied_files"], ["a.txt", "b.txt"])
        self.assertEqual(stored[1]["job_id"], job["job_id"])
        self.assertTrue(stored[1]["partial"])

        conflict = self.manager.rollback_by_history(first_id, selected_paths=["a.txt", "b.txt"])
        self.assertFalse(conflict["ok"], conflict)
        self.assertIn("conflict", conflict["error_message"].lower())
        self.assertEqual((self.source / "b.txt").read_bytes(), b"after\nextra\n")
        rollback = self.manager.rollback_by_history(first_id, selected_paths=["b.txt"])
        self.assertTrue(rollback["ok"], rollback)
        self.assertEqual(rollback["rollback_result"]["rolled_back_paths"], ["b.txt"])
        timeline = self.manager.list_project_backups("demo")["backups"]
        self.assertEqual(timeline[1]["remaining_paths"], ["a.txt"])
        self.assertIsNone(timeline[1]["rolled_back_at"])

        rollback = self.manager.rollback_by_history(first_id, force=True, selected_paths=["a.txt"])
        self.assertTrue(rollback["ok"], rollback)
        self.assertTrue(reopened.get_apply_history(first_id)["rolled_back_at"])
        self.assertEqual(self.manager.db.get_task(task_id)["backup_dir"], second["apply_result"]["backup_dir"])
        self.assertIsNotNone(self.manager.db.get_task(task_id)["applied_at"])
        rollback = self.manager.rollback_task(task_id, selected_paths=["c.txt"])
        self.assertTrue(rollback["ok"], rollback)
        self.assertTrue(reopened.get_apply_history(second_id)["rolled_back_at"])
        self.assertIsNone(self.manager.db.get_task(task_id)["applied_at"])
        for path in ("a.txt", "b.txt", "c.txt"):
            self.assertEqual((self.source / path).read_bytes(), b"before\n")

    async def test_retention_protects_legacy_backup_after_latest_generation_is_rolled_back(self) -> None:
        _, task, snap = await self._capture_changes(["legacy.txt", "new.txt"])
        task_id = task["task_id"]
        legacy_dir = self.cfg.backups_dir / task_id
        safe_apply_to_source(
            self.project, json.loads(task["baseline_manifest_json"]), Path(task["workspace_dir"]), snap,
            legacy_dir, selected_paths=["legacy.txt"],
        )
        self.manager.db.update_task(task_id, applied_at="2020-01-01T00:00:00+00:00", backup_dir=str(legacy_dir))
        legacy_id = self.manager.list_project_backups("demo")["backups"][0]["history_id"]
        new = self.manager.apply_task(task_id, selected_paths=["new.txt"])
        self.assertTrue(new["ok"], new)
        self.assertTrue(self.manager.rollback_task(task_id)["ok"])
        self.manager.cfg = replace(self.manager.cfg, max_retained_backups=1)
        self.assertTrue(self.manager.discard_task(task_id)["ok"])
        cleanup = self.manager.cleanup_storage("prune_policy")
        self.assertEqual(cleanup["removed_backups"], 1)
        self.assertTrue(legacy_dir.is_dir())
        self.assertFalse(Path(new["apply_result"]["backup_dir"]).exists())
        self.assertTrue(self.manager.rollback_by_history(legacy_id)["ok"])
        self.assertEqual((self.source / "legacy.txt").read_bytes(), b"before\n")

    async def test_detect_project_profile_checks_safe_markers_and_folder_picker_attaches_it(self) -> None:
        for path in ("ui", "tests", "coverage", ".venv/Scripts"):
            (self.source / path).mkdir(parents=True)
        for path in ("pyproject.toml", "pytest.ini", "Cargo.toml", "go.mod", ".venv/Scripts/python.exe"):
            (self.source / path).touch()
        (self.source / "package.json").write_text(json.dumps({"scripts": {"test": "test", "lint": "lint"}}))
        (self.source / "ui/package.json").write_text(json.dumps({"scripts": {"build": "build", "typecheck": "tsc"}}))
        before = sorted(self.source.rglob("*"))
        profile = self.manager.detect_project_profile(self.source)
        self.assertTrue(profile["ok"], profile)
        self.assertEqual(profile["stacks"], ["python", "node", "rust", "go"])
        checks = {check["check_id"]: check for check in profile["recommended_checks"]}
        self.assertEqual(set(checks), {"py_pytest", "node_test", "node_lint", "ui_build", "ui_typecheck", "rust_test", "go_test"})
        self.assertEqual(checks["py_pytest"]["argv"][0], str(self.source / ".venv/Scripts/python.exe"))
        self.assertEqual(checks["ui_build"]["argv"][-4:], ["--prefix", "ui", "run", "build"])
        self.assertEqual(profile["recommended_ignore_preset"], "strict_clean")
        self.assertEqual(sorted(self.source.rglob("*")), before)
        self.assertFalse(self.manager.detect_project_profile(self.source / "missing")["ok"])
        with patch("ag_codex_bridge.manager.is_reparse_point", side_effect=lambda path: path == self.source):
            self.assertFalse(self.manager.detect_project_profile(self.source)["ok"])

        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate.return_value = (json.dumps({"path": str(self.source)}).encode("utf-8"), b"")
        with patch("ag_codex_bridge.manager.asyncio.create_subprocess_exec", return_value=proc):
            picked = await self.manager.pick_local_folder()
        self.assertEqual(picked["detected_profile"], profile)

    async def test_job_detail_formats_entries_and_events_limit_changed_file_paths(self) -> None:
        files = [f"file {index:02}.txt" for index in range(12)]
        job, task, snapshot = await self._capture_changes(files)
        self.manager.cfg = replace(self.manager.cfg, max_result_bytes=32)
        first = snapshot["entries"][0]
        first.pop("additions")
        first.pop("deletions")
        save_snapshot(Path(self.manager.db.get_job(job["job_id"])["snapshot_path"]), snapshot)
        detail = await self.manager.get_job_detail(job["job_id"])
        self.assertTrue(detail["ok"], detail)
        self.assertEqual(detail["rounds"][0]["changes_counts"]["modified"], 12)
        self.assertEqual(detail["rounds"][0]["cache_hit_rate"], 65.0)
        self.assertEqual(detail["verification"]["status"], "passed")
        entry = detail["entries"][0]
        self.assertEqual(entry["source_uri"], (self.source / files[0]).as_uri())
        self.assertTrue(entry["source_uri"].startswith("file:///"))
        self.assertEqual((entry["additions"], entry["deletions"]), (2, 1))
        self.assertTrue(entry["truncated"])
        self.assertLessEqual(len(entry["diff"].encode("utf-8")), 32)
        self.assertEqual((await self.manager.get_task_detail(task["task_id"]))["entries"], detail["entries"])
        self.assertEqual(self.manager.get_dashboard_state()["events"][0]["changed_files"], files[:10])
