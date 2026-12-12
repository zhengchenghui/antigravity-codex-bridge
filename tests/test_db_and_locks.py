import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ag_codex_bridge.db import BridgeDB, ProjectBusyError, RequestConflictError


class DBAndLocksTests(unittest.TestCase):
    def test_tasks_and_jobs_with_same_timestamp_list_newest_insert_first(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = BridgeDB(root / "state.db", root / "locks")
            # The IDs sort in the opposite order to insertion.
            with patch("ag_codex_bridge.db.utc_now", return_value="2026-01-01T00:00:00+00:00"):
                for suffix in ("z", "a"):
                    db.register_new_task_and_job(
                        request_id=f"req_{suffix}",
                        payload_hash="payload",
                        task_id=f"task_{suffix}",
                        project_id="demo",
                        normalized_root=r"c:\projects\demo",
                        baseline_dir=str(root / "baseline"),
                        workspace_dir=str(root / "workspace"),
                        baseline_hash="baseline",
                        baseline_manifest={},
                        job_id=f"job_{suffix}",
                        codex_log_path=str(root / "codex.jsonl"),
                        codex_stderr_path=str(root / "codex.stderr.log"),
                    )

            self.assertEqual([task["task_id"] for task in db.list_tasks()], ["task_a", "task_z"])
            self.assertEqual([job["job_id"] for job in db.list_all_jobs()], ["job_a", "job_z"])
            self.assertEqual([job["job_id"] for job in db.list_all_jobs(limit=1)], ["job_a"])

    def test_idempotency_conflict_cross_lock_and_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db1 = BridgeDB(root / "state.db", root / "locks")
            db2 = BridgeDB(root / "state.db", root / "locks")

            norm_root = r"c:\projects\demo"
            hit = db1.try_acquire_project_slot(
                request_id="req-1",
                payload_hash="hash-a",
                project_id="demo",
                normalized_root=norm_root,
                task_id="task_1",
                job_id="job_1",
            )
            self.assertIsNone(hit)

            db1.register_new_task_and_job(
                request_id="req-1",
                payload_hash="hash-a",
                task_id="task_1",
                project_id="demo",
                normalized_root=norm_root,
                baseline_dir=str(root / "b"),
                workspace_dir=str(root / "w"),
                baseline_hash="bh",
                baseline_manifest={},
                job_id="job_1",
                codex_log_path=str(root / "c.jsonl"),
                codex_stderr_path=str(root / "c.err"),
            )

            # Same request_id & same payload -> returns existing job
            replay = db1.try_acquire_project_slot(
                request_id="req-1",
                payload_hash="hash-a",
                project_id="demo",
                normalized_root=norm_root,
                task_id="task_2",
                job_id="job_2",
            )
            self.assertIsNotNone(replay)
            self.assertEqual(replay["job_id"], "job_1")

            # Same request_id & different payload -> conflict
            with self.assertRaises(RequestConflictError):
                db1.try_acquire_project_slot(
                    request_id="req-1",
                    payload_hash="hash-b",
                    project_id="demo",
                    normalized_root=norm_root,
                    task_id="task_2",
                    job_id="job_2",
                )

            # Second bridge instance trying to lock same project -> PROJECT_BUSY
            with self.assertRaises(ProjectBusyError):
                db2.try_acquire_project_slot(
                    request_id="req-2",
                    payload_hash="hash-c",
                    project_id="demo",
                    normalized_root=norm_root,
                    task_id="task_2",
                    job_id="job_2",
                )

            # Simulate crash: release OS handle without releasing DB status
            db1._release_os_lock(norm_root)
            recovered = db2.recover_orphaned_jobs()
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["job_id"], "job_1")

            job = db2.get_job("job_1")
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error_code"], "BRIDGE_RESTARTED_INTERRUPTED")
            self.assertEqual(len(db2.list_quarantine()), 1)

            # Clear quarantine & allow next job
            self.assertEqual(db2.clear_quarantine("demo"), 1)
            hit2 = db2.try_acquire_project_slot(
                request_id="req-3",
                payload_hash="hash-d",
                project_id="demo",
                normalized_root=norm_root,
                task_id="task_3",
                job_id="job_3",
            )
            self.assertIsNone(hit2)
            db2.release_project_slot(norm_root, "job_3")


if __name__ == "__main__":
    unittest.main()
