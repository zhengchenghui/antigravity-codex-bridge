import tempfile
import unittest
from pathlib import Path

from ag_codex_bridge.config import BridgeConfig
from ag_codex_bridge.manager import BridgeManager
from ag_codex_bridge.snapshot import compute_snapshot, save_snapshot


class DiffPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_first_diff_still_returns_utf8_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            baseline = root / "baseline"
            workspace = root / "workspace"
            baseline.mkdir()
            workspace.mkdir()
            (baseline / "app.ts").write_text("旧行\n", encoding="utf-8")
            (workspace / "app.ts").write_text("新" * 2000 + "\n", encoding="utf-8")
            snapshot = compute_snapshot(baseline, workspace, ())
            diff = snapshot["entries"][0]["diff"]
            preview = f"--- e001 (modified) app.ts ---\n{diff}\n"
            # End the budget after the first byte of a Chinese character.
            limit = preview.encode("utf-8").find("新".encode("utf-8")) + 3 * 1400 + 1
            manager = BridgeManager(
                BridgeConfig(codex_exe=root / "codex.exe", data_dir=root / "data", max_result_bytes=limit),
                config_path=root / "config.json",
            )
            manager.db.register_new_task_and_job(
                request_id="request",
                payload_hash="payload",
                task_id="task",
                project_id="project",
                normalized_root=str(root),
                baseline_dir=str(baseline),
                workspace_dir=str(workspace),
                baseline_hash="baseline",
                baseline_manifest={},
                job_id="job",
                codex_log_path=str(root / "codex.jsonl"),
                codex_stderr_path=str(root / "codex.stderr.log"),
            )
            snapshot_path = root / "snapshot.json"
            save_snapshot(snapshot_path, snapshot)
            manager.db.update_job("job", snapshot_path=str(snapshot_path))

            result = await manager.read_result("job")
            self.assertTrue(result["truncated"])
            self.assertEqual(result["diff_preview"], preview[:preview.index("新") + 1400])
            self.assertEqual(len(result["diff_preview"].encode("utf-8")), limit - 1)
            self.assertEqual(result["changes"]["entries"][0]["rel_path"], "app.ts")
