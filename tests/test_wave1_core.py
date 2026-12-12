import asyncio
import builtins
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from ag_codex_bridge.config import BridgeConfig, CheckConfig, ProjectConfig
from ag_codex_bridge.manager import BridgeManager
from ag_codex_bridge.snapshot import ROLLBACK_MANIFEST, manifest_hash, scan_directory
from ag_codex_bridge.verifier import run_registered_checks
from ag_codex_bridge.winjob import ManagedProcess


MOCK_CODEX = r'''
import json
import sys
import time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
thread_id = "wave1-thread"

def emit(event_type, **fields):
    print(json.dumps({"type": event_type, **fields}), flush=True)

if "resume" in args:
    assert args[-2:] == [thread_id, "-"], args
    assert "Preserve the review note and fix add" in prompt
    assert Path("review.txt").read_text(encoding="utf-8") == "review note\n"
    assert "return a * b" in Path("app.py").read_text(encoding="utf-8")

if "SILENT" in prompt:
    Path("partial.txt").write_text("unfinished work\n", encoding="utf-8")

emit("thread.started", thread_id=thread_id)
if "SILENT" in prompt:
    time.sleep(60)
elif "HEARTBEAT" in prompt:
    for index in range(8):
        time.sleep(0.2)
        emit("item.completed", item={"type": "agent_message", "text": f"Heartbeat {index + 1}"})
elif "BROKEN_CANDIDATE" in prompt:
    Path("app.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
elif "resume" in args:
    Path("app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
elif "BACKUP" in prompt:
    with Path("candidate.txt").open("a", encoding="utf-8") as stream:
        stream.write("new candidate\n")

emit("turn.completed")
'''


class Wave1CoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project_root = self.root / "project"
        self.project_root.mkdir()
        (self.project_root / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        mock_script = self.root / "mock_codex.py"
        mock_script.write_text(MOCK_CODEX, encoding="utf-8")
        mock_cli = self.root / "mock_codex.bat"
        mock_cli.write_text(f'@"{sys.executable}" "{mock_script}" %*\n', encoding="utf-8")
        self.project = ProjectConfig(project_id="demo", root_dir=self.project_root)
        self.manager = BridgeManager(
            BridgeConfig(
                codex_exe=mock_cli,
                data_dir=self.root / "data",
                codex_model="configured-model",
                codex_extra_args=("-c", 'model_reasoning_effort="low"', "-c", 'other_setting="keep"'),
                max_retained_tasks=0,
                max_retained_backups=0,
                projects={"demo": self.project},
            ),
            config_path=self.root / "config.json",
        )
        self.addAsyncCleanup(self.manager.shutdown)
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex_home")}))

    async def submit(self, request_id: str, **overrides) -> dict:
        result = await self.manager.submit({
            "request_id": request_id,
            "project_id": "demo",
            "goal": "Run the mock CLI",
            "acceptance_criteria": "Produce a result",
            "wait_seconds": 0,
            **overrides,
        })
        self.assertTrue(result["ok"], result)
        return result

    async def wait_for_job(self, job_id: str, predicate, timeout: float = 5) -> dict:
        async def poll() -> dict:
            while True:
                row = self.manager.db.get_job(job_id)
                if predicate(row):
                    return row
                await asyncio.sleep(0.02)

        try:
            return await asyncio.wait_for(poll(), timeout)
        except TimeoutError:
            self.fail(f"Job did not reach the expected state: {self.manager.db.get_job(job_id)}")

    async def test_streaming_progress_holds_revision_and_long_poll(self) -> None:
        proc = Mock(spec=ManagedProcess)
        proc.start.return_value = 123
        proc.poll.return_value = None
        with patch("ag_codex_bridge.manager.create_codex_process", return_value=proc):
            job = await self.submit("progress", timeout_seconds=30, idle_timeout_seconds=0)
            job_id = job["job_id"]
            running = await self.wait_for_job(job_id, lambda row: row["phase"] == "running")
        log = Path(running["codex_log_path"])
        revision = running["revision"]
        self.assertIsNone(running["last_event_at"])
        self.assertIsNone(running["phase_detail"])
        self.assertEqual(running["step_count"], 0)

        # Register the long poll before allowing any log output.
        condition = self.manager._cond(job_id)
        entered_wait = asyncio.Event()
        wait = condition.wait

        async def observe_wait() -> bool:
            entered_wait.set()
            return await wait()

        def emit(event: dict) -> None:
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event) + "\n")

        events = [
            ({"type": "thread.started", "thread_id": "live-thread"}, "Codex", 0),
            ({
                "type": "item.completed",
                "item": {"type": "file_change", "changes": [{"path": "nested/changed.py", "kind": "update"}]},
            }, "changed.py", 1),
            ({
                "type": "item.started",
                "item": {"type": "command_execution", "command": "python -m unittest"},
            }, "单元测试", 2),
            ({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "Reviewed the changes.\nReady for checks."},
            }, "Reviewed the changes. Ready for checks.", 2),
        ]
        with patch.object(condition, "wait", side_effect=observe_wait):
            long_poll = asyncio.create_task(
                self.manager.status(job_id, after_revision=revision, wait_seconds=20)
            )
            try:
                await asyncio.wait_for(entered_wait.wait(), timeout=2)
                for event, detail, steps in events:
                    with self.subTest(event=event):
                        emit(event)
                        row = await self.wait_for_job(
                            job_id, lambda row: detail in (row["phase_detail"] or "")
                        )
                        self.assertEqual(row["status"], "running")
                        self.assertEqual(row["step_count"], steps)
                        self.assertEqual(row["revision"], revision)
                        self.assertIsNotNone(row["last_event_at"])
                        self.assertFalse(long_poll.done())

                emit({"type": "turn.completed"})
                proc.poll.return_value = 0
                changed = await asyncio.wait_for(long_poll, timeout=5)
                self.assertGreater(changed["revision"], revision)
            finally:
                if not long_poll.done():
                    long_poll.cancel()
                    await asyncio.gather(long_poll, return_exceptions=True)

        result = await self.manager.status(job_id, wait_seconds=5)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["step_count"], 2)
        terminal = self.manager.db.get_job(job_id)
        self.manager.db.update_job_progress(
            job_id, phase_detail="late progress", step_count=99, last_event_at="late event"
        )
        self.assertEqual(self.manager.db.get_job(job_id), terminal)

    async def test_idle_timeout_preserves_thread_and_partial_snapshot(self) -> None:
        result = await self.submit(
            "silent", goal="SILENT", wait_seconds=10, idle_timeout_seconds=1.0, timeout_seconds=8,
        )
        self.assertEqual(result["status"], "timed_out", result)
        self.assertEqual(result["error_code"], "IDLE_TIMED_OUT")
        self.assertGreaterEqual(result["elapsed_seconds"], 1.0)
        self.assertLess(result["elapsed_seconds"], 8)
        task = self.manager.db.get_task(result["task_id"])
        self.assertEqual(task["thread_id"], "wave1-thread")
        self.assertTrue(result["snapshot_id"])
        self.assertEqual(task["latest_snapshot_id"], result["snapshot_id"])
        stored = await self.manager.read_result(result["job_id"])
        self.assertEqual(stored["thread_id"], "wave1-thread")
        self.assertEqual(stored["changes"]["snapshot_id"], result["snapshot_id"])
        self.assertIn("partial.txt", stored["changes"]["added"])
        self.assertIn("+unfinished work", stored["diff_preview"])

    async def test_jsonl_activity_keeps_job_alive_past_idle_timeout(self) -> None:
        result = await self.submit(
            "heartbeat", goal="HEARTBEAT", wait_seconds=10, idle_timeout_seconds=1.0, timeout_seconds=8,
        )
        self.assertEqual(result["status"], "completed", result)
        self.assertIsNone(result["error_code"])
        self.assertGreater(result["elapsed_seconds"], 1.0)
        self.assertLess(result["elapsed_seconds"], 8)
        self.assertEqual(result["summary"], "Heartbeat 8")
        self.assertEqual(result["phase_detail"], "Heartbeat 8")

    async def test_submit_overrides_cli_model_and_effort_and_persists_brief(self) -> None:
        with patch("ag_codex_bridge.codex_runner.ManagedProcess", wraps=ManagedProcess) as managed:
            result = await self.submit(
                "override", model="request-model", reasoning_effort="high", wait_seconds=5,
            )
        self.assertEqual(result["status"], "completed", result)
        managed.assert_called_once()
        argv = managed.call_args.kwargs["argv"]
        self.assertEqual(argv.count("-m"), 1)
        self.assertEqual(argv[argv.index("-m") + 1], "request-model")
        self.assertNotIn("configured-model", argv)
        self.assertEqual(
            [arg for arg in argv if arg.startswith("model_reasoning_effort=")],
            ['model_reasoning_effort="high"'],
        )
        self.assertIn('other_setting="keep"', argv)
        for record in (result, self.manager.db.get_job(result["job_id"])):
            self.assertEqual(record["model_used"], "request-model")
            self.assertEqual(record["reasoning_effort"], "high")

    async def test_continue_from_ui_scans_review_edits_and_resumes_thread(self) -> None:
        check = CheckConfig("add", [sys.executable, "-B", "-c", "from app import add; assert add(2, 3) == 5"])
        project = replace(self.project, required_checks=("add",), checks={"add": check})
        self.manager.cfg = replace(self.manager.cfg, projects={"demo": project})
        first = await self.submit("broken", goal="BROKEN_CANDIDATE", wait_seconds=10)
        self.assertEqual(first["status"], "completed", first)
        self.assertEqual(first["verification_status"], "failed")
        task_id = first["task_id"]
        task = self.manager.db.get_task(task_id)
        self.assertEqual(task["thread_id"], "wave1-thread")
        workspace = Path(task["workspace_dir"])
        (workspace / "review.txt").write_text("review note\n", encoding="utf-8")
        self.assertNotEqual(
            manifest_hash(scan_directory(workspace, project.ignore_patterns)), first["snapshot_id"]
        )

        resumed = await self.manager.continue_task_from_ui(task_id, "Preserve the review note and fix add")
        self.assertTrue(resumed["ok"], resumed)
        job = resumed["job"]
        self.assertEqual(job["task_id"], task_id)
        self.assertNotEqual(job["job_id"], first["job_id"])
        self.assertEqual(job["round_index"], 2)
        result = await self.manager.status(job["job_id"], wait_seconds=10)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["verification_status"], "passed")
        stored = await self.manager.read_result(job["job_id"])
        self.assertEqual(stored["thread_id"], task["thread_id"])
        self.assertIn("review.txt", stored["changes"]["added"])
        self.assertIn("+    return a + b", stored["diff_preview"])
        self.assertIn("return a - b", (self.project_root / "app.py").read_text(encoding="utf-8"))

    async def test_cleanup_frees_inactive_bytes_and_keeps_running_workspace(self) -> None:
        inactive = await self.submit("inactive", wait_seconds=5)
        self.assertEqual(inactive["status"], "completed", inactive)
        other = self.root / "other"
        other.mkdir()
        self.manager.cfg.projects["other"] = ProjectConfig("other", other)
        running = await self.submit(
            "running", project_id="other", goal="SILENT", idle_timeout_seconds=0, timeout_seconds=30,
        )
        job_id = running["job_id"]
        running_workspace = Path(self.manager.db.get_task(running["task_id"])["workspace_dir"])
        inactive_dir = self.manager.cfg.tasks_dir / inactive["task_id"]
        await self.wait_for_job(job_id, lambda row: row["last_event_at"] is not None)
        partial = running_workspace / "partial.txt"
        original = partial.read_bytes()
        before = self.manager.get_storage_stats()["total_bytes"]

        cleanup = self.manager.cleanup_storage(mode="all_inactive")

        self.assertTrue(cleanup["ok"], cleanup)
        self.assertEqual(cleanup["errors"], [])
        self.assertEqual(cleanup["removed_tasks"], 1)
        self.assertEqual(cleanup["removed_backups"], 0)
        self.assertGreater(cleanup["freed_bytes"], 0)
        self.assertEqual(cleanup["freed_bytes"], before - cleanup["storage"]["total_bytes"])
        self.assertEqual(cleanup["storage"], cleanup["state"]["storage"])
        self.assertFalse(inactive_dir.exists())
        self.assertEqual(partial.read_bytes(), original)
        self.assertEqual(self.manager.db.get_job(job_id)["status"], "running")
        self.assertEqual((await self.manager.cancel(job_id))["status"], "cancelled")

    async def test_prune_policy_protects_latest_valid_backup_of_each_project(self) -> None:
        other = self.root / "other"
        other.mkdir()
        self.manager.cfg.projects["other"] = ProjectConfig("other", other)
        backups = {}
        for index, (label, project_id) in enumerate((
            ("old", "demo"), ("latest_demo", "demo"), ("latest_other", "other"), ("invalid", "other"),
        ), start=1):
            result = await self.submit(label, project_id=project_id, goal="BACKUP", wait_seconds=5)
            self.assertEqual(result["status"], "completed", result)
            applied = self.manager.apply_task(result["task_id"], expected_snapshot_id=result["snapshot_id"])
            self.assertTrue(applied["ok"], applied)
            backups[label] = Path(applied["apply_result"]["backup_dir"])
            self.manager.db.update_task(result["task_id"], applied_at=f"2020-01-0{index}T00:00:00Z")
            os.utime(backups[label], (1_577_836_800 + index, 1_577_836_800 + index))
        (backups["invalid"] / ROLLBACK_MANIFEST).unlink()
        self.manager.cfg = replace(self.manager.cfg, max_retained_backups=1)

        cleanup = self.manager.cleanup_storage(mode="prune_policy")

        self.assertTrue(cleanup["ok"], cleanup)
        self.assertEqual(cleanup["errors"], [])
        self.assertEqual(cleanup["removed_tasks"], 0)
        self.assertEqual(cleanup["removed_backups"], 2)
        self.assertGreater(cleanup["freed_bytes"], 0)
        self.assertFalse(backups["old"].exists())
        self.assertFalse(backups["invalid"].exists())
        for label in ("latest_demo", "latest_other"):
            self.assertTrue((backups[label] / ROLLBACK_MANIFEST).is_file())
        self.assertEqual(cleanup["storage"]["backup_count"], 2)
        repeated = self.manager.cleanup_storage(mode="prune_policy")
        self.assertTrue(repeated["ok"], repeated)
        self.assertEqual(repeated["removed_backups"], 0)
        self.assertEqual(repeated["freed_bytes"], 0)
        self.assertEqual(repeated["storage"]["backup_count"], 2)

    async def test_health_checks_use_cli_and_sandbox_config_without_accessing_auth_json(self) -> None:
        codex_home = self.root / "codex_home"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text('[windows]\nsandbox = "unelevated"\n', encoding="utf-8")
        auth = codex_home / "auth.json"
        auth.write_text('{"token": "fixture-only"}', encoding="utf-8")
        auth_accesses = []

        def guard(opener):
            def guarded(file, *args, **kwargs):
                if not isinstance(file, int) and Path(os.fsdecode(file)).name.casefold() == auth.name:
                    auth_accesses.append(file)
                    raise AssertionError("Health check accessed auth.json")
                return opener(file, *args, **kwargs)
            return guarded

        cli_output = {
            ("--version",): ("codex-cli 1.2.3\n", ""),
            ("login", "status"): ("", "Logged in using ChatGPT\n"),
        }

        def cli(argv, **kwargs):
            stdout, stderr = cli_output[tuple(argv[1:])]
            return subprocess.CompletedProcess(argv, 0, stdout, stderr)

        with (
            patch("ag_codex_bridge.manager.subprocess.run", side_effect=cli) as run,
            patch.object(builtins, "open", new=guard(builtins.open)),
            patch.object(io, "open", new=guard(io.open)),
            patch.object(os, "open", new=guard(os.open)),
        ):
            health = await self.manager.run_health_check()

        self.assertEqual(auth_accesses, [])
        self.assertTrue(health["ok"], health)
        self.assertEqual(health["overall"], "ok", health)
        self.assertTrue(health["checked_at"])
        self.assertCountEqual(
            [call.args[0] for call in run.call_args_list],
            [[str(self.manager.cfg.codex_exe), *args] for args in cli_output],
        )
        self.assertCountEqual(
            [item["check_id"] for item in health["checks"]],
            ["codex_exe", "codex_login", "windows_sandbox", "data_dir_rw", "projects_integrity"],
        )
        checks = {item["check_id"]: item for item in health["checks"]}
        for item in checks.values():
            self.assertEqual(item["status"], "ok", item)
        self.assertEqual(checks["codex_exe"]["message"], "codex-cli 1.2.3")
        self.assertEqual(checks["windows_sandbox"]["sandbox"], "unelevated")
        self.assertGreaterEqual(checks["data_dir_rw"]["free_bytes"], 0)
        self.assertEqual(checks["projects_integrity"]["invalid_projects"], [])
        self.assertEqual(checks["projects_integrity"]["quarantine_count"], 0)


class Wave1VerifierTests(unittest.TestCase):
    def test_only_failed_checks_include_bounded_redacted_output_tails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            script = root / "check.py"
            script.write_text(
                "import sys\n"
                "for _ in range(100):\n"
                "    print('old stdout ' + 'x' * 100)\n"
                "    print('old stderr ' + 'y' * 100, file=sys.stderr)\n"
                "print('stdout key: sk-xxx')\n"
                "print('stderr authorization: Bearer fixture-token_123', file=sys.stderr)\n"
                "sys.exit(int(sys.argv[1]))\n",
                encoding="utf-8",
            )
            project = ProjectConfig("demo", workspace, checks={
                "fail": CheckConfig("fail", [sys.executable, str(script), "3"]),
                "pass": CheckConfig("pass", [sys.executable, str(script), "0"]),
            })
            snapshot_id = manifest_hash(scan_directory(workspace, project.ignore_patterns))
            result = run_registered_checks(
                project=project, workspace_dir=workspace, check_ids=["fail", "pass"],
                logs_dir=root / "logs", pre_snapshot_id=snapshot_id, active_procs={},
                job_id="verify", is_cancelled_cb=lambda: False,
            )

            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["invalidated_drift"])
            failed, passed = result["checks"]
            self.assertEqual((failed["check_id"], failed["status"], failed["exit_code"]), ("fail", "failed", 3))
            self.assertEqual((passed["check_id"], passed["status"], passed["exit_code"]), ("pass", "passed", 0))
            stdout_tail = failed["stdout_tail"]
            stderr_tail = failed["stderr_tail"]
            self.assertTrue(stdout_tail.endswith("stdout key: [REDACTED]"))
            self.assertTrue(stderr_tail.endswith("stderr authorization: [REDACTED]"))
            self.assertIn("old stdout", stdout_tail)
            self.assertIn("old stderr", stderr_tail)
            self.assertEqual(failed["output_tail"], (stdout_tail + "\n" + stderr_tail)[-2500:])
            self.assertIn("stdout key: [REDACTED]", failed["output_tail"])
            self.assertIn("stderr authorization: [REDACTED]", failed["output_tail"])
            serialized = json.dumps(result)
            self.assertNotIn("sk-xxx", serialized)
            self.assertNotIn("fixture-token_123", serialized)
            for key, limit in (("stdout_tail", 2048), ("stderr_tail", 2048), ("output_tail", 2500)):
                with self.subTest(tail=key):
                    self.assertLessEqual(len(failed[key].encode("utf-8")), limit)
                    self.assertNotIn(key, passed)
            self.assertNotIn("old stdout", json.dumps(passed))
            self.assertNotIn("old stderr", json.dumps(passed))
            for stream in ("stdout", "stderr"):
                self.assertGreater(Path(passed[f"{stream}_log"]).stat().st_size, 2048)
