import asyncio
from contextlib import closing
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ag_codex_bridge.antigravity_quota import (
    _canonical_agy_model,
    calibrate_bucket_capacity,
    compute_burst_burn_meta,
    read_antigravity_quota_snapshot,
    read_antigravity_usage_analytics,
    read_cached_fx_rate,
)
from ag_codex_bridge.atomic_io import atomic_write_json, read_text_retry
from ag_codex_bridge.codex_runner import (
    build_codex_argv,
    read_recent_rate_limit_samples,
    redact_text,
)
from ag_codex_bridge.config import (
    ConfigError,
    export_portable_config,
    load_config,
    merge_imported_config,
    validate_operational_settings,
)
from ag_codex_bridge.context_pack import (
    collect_workspace_context_pack,
    inspect_workspace_git,
)
from ag_codex_bridge.db import BridgeDB
from ag_codex_bridge.manager import BridgeManager
from ag_codex_bridge.server import DEFAULT_UI_HTML


MOCK_V2_CODEX_SCRIPT = r'''
import json
import sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 2.0.0 (mock)")
    sys.exit(0)
if args == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit(0)

prompt = sys.stdin.read()
is_readonly = ("read-only" in args)

if is_readonly:
    print(json.dumps({"type": "thread.started", "thread_id": "thr_ro_001"}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "pytest -q", "status": "completed"}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "Read-only analysis complete: add() needs + instead of -."}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 500, "cached_input_tokens": 100, "output_tokens": 40}}), flush=True)
else:
    print(json.dumps({"type": "thread.started", "thread_id": "thr_rw_001"}), flush=True)
    Path("app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    print(json.dumps({"type": "item.completed", "item": {"id": "c2", "type": "command_execution", "command": "python -m unittest", "status": "completed"}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"id": "m2", "type": "agent_message", "text": "Fixed add() cleanly."}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 900, "cached_input_tokens": 600, "output_tokens": 55}}), flush=True)
'''


class PowertoolsV2UpgradeTests(unittest.TestCase):
    def _base_cfg_dict(self, root: Path, proj_dir: Path, mock_bat: Path) -> dict:
        return {
            "codex_exe": str(mock_bat),
            "codex_extra_args": [],
            "data_dir": str(root / "data"),
            "default_wait_seconds": 15,
            "max_wait_seconds": 30,
            "default_job_timeout_seconds": 60,
            "max_result_bytes": 32768,
            "projects": {
                "demo": {
                    "root_dir": str(proj_dir),
                    "required_checks": ["unit"],
                    "checks": {
                        "unit": {
                            "argv": [sys.executable, "-m", "unittest", "discover", "-v"],
                            "timeout_seconds": 20,
                        }
                    },
                }
            },
        }

    def test_atomic_io_bak_recovery_semantic_error_and_portable_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            bat = root / "mock.bat"
            bat.write_text("@echo off\n", encoding="utf-8")

            # 1. auto_init + allow_missing_projects on missing file
            init_cfg_path = root / "auto" / "config.json"
            auto_cfg = load_config(init_cfg_path, allow_missing_projects=True, auto_init=True)
            self.assertTrue(init_cfg_path.is_file())
            self.assertEqual(auto_cfg.projects, {})
            self.assertIsInstance(auto_cfg.motion_enabled, bool)
            self.assertIn(auto_cfg.currency, ("USD", "CNY"))
            self.assertGreater(float(auto_cfg.fx_rate_cny), 0.0)

            # 2. atomic_write_json backup_bak recovery on JSON corruption + quarantine
            cfg_path = root / "config.json"
            valid_a = self._base_cfg_dict(root, proj, bat)
            valid_b = dict(valid_a)
            valid_b["default_wait_seconds"] = 18
            atomic_write_json(cfg_path, valid_a, backup_bak=True)
            atomic_write_json(cfg_path, valid_b, backup_bak=True)
            bak_path = Path(f"{cfg_path}.bak")
            self.assertTrue(bak_path.is_file())
            self.assertIn("projects", read_text_retry(cfg_path))

            cfg_path.write_text("{broken json!!!", encoding="utf-8")
            recovered = load_config(cfg_path)
            self.assertEqual(recovered.projects["demo"].root_dir, proj.resolve())
            quarantined = list(root.glob("config.json.corrupt-*"))
            self.assertTrue(quarantined, "Corrupt config.json should be quarantined")

            # 3. Semantic ConfigError must propagate instead of silently falling back to .bak
            semantic_bad = dict(valid_a)
            semantic_bad["projects"] = ["not-a-dict"]
            cfg_path.write_text(json.dumps(semantic_bad), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

            # 4. Portable config export / import roundtrip
            exported = export_portable_config(recovered)
            self.assertIsInstance(exported, dict)
            target = load_config(init_cfg_path, allow_missing_projects=True, auto_init=True)
            merged, applied, _skipped = merge_imported_config(target, exported)
            self.assertEqual(merged.currency, recovered.currency)
            self.assertIsInstance(applied, list)

    def test_context_pack_git_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            git_dir = root / ".git"
            git_dir.mkdir()
            (git_dir / "HEAD").write_text("ref: refs/heads/feat/v2-upgrade\n", encoding="utf-8")
            (git_dir / "MERGE_HEAD").write_text("deadbeef\n", encoding="utf-8")

            (root / "AGENTS.md").write_text(
                "Always keep API token Bearer super_secret_token_987654321 out of logs.\n",
                encoding="utf-8",
            )
            (root / ".env").write_text("OPENAI_API_KEY=sk-neverleak999999999999999\n", encoding="utf-8")

            git_info = inspect_workspace_git(root)
            self.assertIn("feat/v2-upgrade", json.dumps(git_info, ensure_ascii=False))

            pack = collect_workspace_context_pack(
                root,
                checks={},
                redactor=redact_text,
                max_bytes=4096,
            )
            self.assertIn("AGENTS.md", pack)
            self.assertNotIn("super_secret_token_987654321", pack)
            self.assertNotIn("sk-neverleak999999999999999", pack)

    def test_codex_runner_argv_redaction_and_rate_limits(self) -> None:
        raw = "Authorization: Bearer tok_secret_abcdef123456 and https://alice:mypassword@git.example.com/repo"
        clean = redact_text(raw)
        self.assertNotIn("tok_secret_abcdef123456", clean)
        self.assertNotIn("mypassword", clean)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = load_config(root / "cfg.json", allow_missing_projects=True, auto_init=True)
            with mock.patch("ag_codex_bridge.codex_runner.sys.platform", "win32"):
                argv_new = build_codex_argv(
                    cfg,
                    sandbox_mode="read-only",
                    images=["ui.png"],
                    service_tier="fast",
                    ephemeral=True,
                )
            joined = " ".join(argv_new)
            self.assertIn("read-only", argv_new)
            self.assertIn("--image", argv_new)
            self.assertIn("ui.png", argv_new)
            self.assertIn("--ephemeral", argv_new)
            self.assertIn('windows.sandbox="unelevated"', joined)
            self.assertIn("service_tier", joined)

            argv_resume = build_codex_argv(cfg, thread_id="thr_xyz_99")
            self.assertEqual(argv_resume[-2:], ["thr_xyz_99", "-"])

            sess_dir = root / "sessions" / "2026" / "12" / "12"
            sess_dir.mkdir(parents=True)
            rollout = sess_dir / "rollout-001.jsonl"
            rollout.write_text(
                json.dumps(
                    {
                        "timestamp": "2026-12-12T08:00:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "primary": {"used_percent": 25.0, "resets_at": 1800000000},
                                "secondary": {"used_percent": 40.0, "resets_at": 1800500000},
                            },
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            latest_snap, samples = read_recent_rate_limit_samples(root, max_files=4)
            self.assertIsNotNone(latest_snap)
            self.assertIsInstance(samples, list)
            self.assertEqual(len(samples), 2)

    def test_db_quota_samples_uncapped_metrics_and_pid_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = BridgeDB(root / "state.db", root / "locks")

            first = db.record_quota_sample(
                "codex",
                "main",
                "5h",
                used_percent=20.0,
                remaining_percent=80.0,
                resets_at="2026-12-12T12:00:00Z",
                observed_at="2026-12-12T09:00:00Z",
            )
            dup = db.record_quota_sample(
                "codex",
                "main",
                "5h",
                used_percent=20.0,
                remaining_percent=80.0,
                resets_at="2026-12-12T12:00:00Z",
                observed_at="2026-12-12T09:00:30Z",
            )
            changed = db.record_quota_sample(
                "codex",
                "main",
                "5h",
                used_percent=25.0,
                remaining_percent=75.0,
                resets_at="2026-12-12T12:00:00Z",
                observed_at="2026-12-12T09:02:00Z",
            )
            self.assertTrue(first)
            self.assertFalse(dup)
            self.assertTrue(changed)
            samples = db.list_quota_samples("codex", "main", "5h")
            self.assertEqual(len(samples), 2)

            # Uncapped > 500 metrics rows check
            norm_root = str((root / "proj").resolve())
            with db._immediate_tx() as conn:
                conn.execute(
                    """
                    INSERT INTO tasks (
                        task_id, project_id, normalized_root, baseline_dir, workspace_dir,
                        baseline_hash, baseline_manifest_json, latest_job_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("t_bulk", "demo", norm_root, norm_root, norm_root, "h", "{}", "j_504", "2026-12-12T00:00:00Z"),
                )
                for idx in range(505):
                    conn.execute(
                        """
                        INSERT INTO jobs (
                            job_id, task_id, project_id, round_index, status, phase, revision,
                            codex_log_path, codex_stderr_path, model_used, reasoning_effort,
                            started_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'completed', 'completed', 1, '', '', 'gpt-6.2-sol', 'high', ?, ?)
                        """,
                        (f"j_{idx}", "t_bulk", "demo", idx + 1, "2026-12-12T01:00:00Z", "2026-12-12T01:01:00Z"),
                    )
            rows = db.get_all_job_metrics_rows()
            self.assertEqual(len(rows), 505)

            # Orphan recovery: dead PID avoids unnecessary quarantine, NULL PID keeps quarantine
            db_orphan = BridgeDB(root / "orphan.db", root / "locks2")
            db_orphan.register_new_task_and_job(
                request_id="req_dead",
                payload_hash="h1",
                task_id="t_dead",
                project_id="p_dead",
                normalized_root=str(root / "p_dead"),
                baseline_dir=str(root),
                workspace_dir=str(root),
                baseline_hash="bh1",
                baseline_manifest={},
                job_id="j_dead",
                codex_log_path="",
                codex_stderr_path="",
            )
            db_orphan.register_new_task_and_job(
                request_id="req_none",
                payload_hash="h2",
                task_id="t_none",
                project_id="p_none",
                normalized_root=str(root / "p_none"),
                baseline_dir=str(root),
                workspace_dir=str(root),
                baseline_hash="bh2",
                baseline_manifest={},
                job_id="j_none",
                codex_log_path="",
                codex_stderr_path="",
            )
            with db_orphan._immediate_tx() as conn:
                conn.execute("UPDATE jobs SET status='running', pid=999999 WHERE job_id='j_dead'")
                conn.execute("UPDATE jobs SET status='running', pid=NULL WHERE job_id='j_none'")
            with mock.patch("ag_codex_bridge.db._is_pid_alive", return_value=False):
                recovered = db_orphan.recover_orphaned_jobs()
            self.assertEqual(len(recovered), 2)
            with closing(sqlite3.connect(root / "orphan.db")) as conn:
                quarantined_roots = {r[0] for r in conn.execute("SELECT normalized_root FROM quarantine").fetchall()}
            self.assertNotIn(str(root / "p_dead"), quarantined_roots)
            self.assertIn(str(root / "p_none"), quarantined_roots)

    def test_antigravity_quota_burn_calibration_and_missing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "no_powertools"
            snap = read_antigravity_quota_snapshot(data_dir=missing, now_epoch=1800000000)
            self.assertTrue(snap.get("optional_missing"))

            self.assertIsNone(read_cached_fx_rate(data_dir=missing))

            burn = compute_burst_burn_meta(
                [(1000.0, 20.0), (2800.0, 50.0)],
                remaining_pct=50.0,
                resets_at_epoch=19000.0,
                now_epoch=2800.0,
            )
            self.assertIsNotNone(burn)
            self.assertIn("burn_pct_per_hour", burn)
            self.assertIn("eta_seconds", burn)
            self.assertIn("will_last_until_reset", burn)
            self.assertGreater(float(burn["burn_pct_per_hour"]), 0.0)

            cap = calibrate_bucket_capacity(None, 50.0, min_drop_pct=4.0)
            self.assertIsNone(cap)

    def test_manager_readonly_analytics_and_ui_bundle_invariants(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                proj = root / "demo_proj"
                proj.mkdir()
                (proj / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
                (proj / "test_app.py").write_text(
                    "import unittest\nfrom app import add\n\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_add(self):\n"
                    "        self.assertEqual(add(2, 3), 5)\n",
                    encoding="utf-8",
                )
                mock_cli = root / "mock_v2.py"
                mock_cli.write_text(MOCK_V2_CODEX_SCRIPT, encoding="utf-8")
                mock_bat = root / "mock_v2.bat"
                mock_bat.write_text(f'@"{sys.executable}" "{mock_cli}" %*\n', encoding="utf-8")

                cfg_path = root / "config.json"
                cfg_path.write_text(json.dumps(self._base_cfg_dict(root, proj, mock_bat)), encoding="utf-8")
                mgr = BridgeManager(load_config(cfg_path), config_path=cfg_path)

                ro = await mgr.submit(
                    {
                        "request_id": "ro_1",
                        "project_id": "demo",
                        "goal": "Diagnose bug",
                        "acceptance_criteria": "Explain root cause without editing files",
                        "mode": "read_only",
                        "wait_seconds": 15,
                    }
                )
                self.assertTrue(ro["ok"], ro)
                self.assertEqual(ro["status"], "completed")
                # Source untouched in read_only mode
                self.assertIn("return a - b", (proj / "app.py").read_text(encoding="utf-8"))
                with self.assertRaises(Exception):
                    await mgr.apply_task({"task_id": ro["task_id"], "expected_snapshot_id": ro["snapshot_id"]})

                rw = await mgr.submit(
                    {
                        "request_id": "rw_1",
                        "project_id": "demo",
                        "goal": "Fix add()",
                        "acceptance_criteria": "add(2, 3) == 5",
                        "wait_seconds": 15,
                    }
                )
                self.assertTrue(rw["ok"], rw)
                self.assertEqual(rw["status"], "completed")
                self.assertEqual(rw["verification_status"], "passed")

                dash = mgr.get_dashboard_state()
                analytics = dash.get("analytics") or {}
                for key in (
                    "wow_deltas",
                    "model_effort_stats",
                    "error_taxonomy",
                    "tool_mix",
                    "hourly_rhythm",
                    "cache_anomalies",
                    "delivery_roi",
                    "file_hotspots",
                ):
                    self.assertIn(key, analytics)

                exported = mgr.export_config()
                self.assertTrue(exported["ok"])
                imported = mgr.import_config(exported["config"])
                self.assertTrue(imported["ok"])

                refreshed = mgr.get_dashboard_state(force_refresh=True)
                self.assertTrue(refreshed.get("ok"))

        asyncio.run(_run())

        from ag_codex_bridge.antigravity_quota import _extract_plan_label, _infer_plan_from_groups
        self.assertEqual(_extract_plan_label({"planName": "Google AI Ultra"}), "Google AI Ultra")
        self.assertEqual(_extract_plan_label({"tier": {"name": "Pro"}}), "Pro")
        self.assertIsNone(_extract_plan_label({}))

        self.assertEqual(
            _infer_plan_from_groups([{"key": "gemini", "secondary": {"used_percent": 29.0, "observed_tokens": 238_054_469}}]),
            "Google AI Ultra",
        )
        self.assertEqual(
            _infer_plan_from_groups([{"key": "gemini", "secondary": {"used_percent": 50.0, "observed_tokens": 50_000_000}}]),
            "Google AI Pro",
        )
        self.assertIsNone(
            _infer_plan_from_groups([{"key": "gemini", "secondary": {"used_percent": 1.0, "observed_tokens": 5_000_000}}])
        )

        self.assertEqual(
            _canonical_agy_model("Gemini 4 Hydrogen (XHigh)", "gemini-4-hydrogen-tiered-high"),
            ("gemini-4-hydrogen", "Gemini 4 Hydrogen"),
        )
        self.assertFalse(read_antigravity_usage_analytics(Path("C:/nonexistent-agy-dir-xyz"))["available"])

        with tempfile.TemporaryDirectory() as td:
            agy_dir = Path(td)
            now_s = 1_800_000_000.0
            (agy_dir / "pricing.json").write_text(
                json.dumps({
                    "source": "mock-pricing",
                    "checkedAt": "2026-12-12T00:00:00Z",
                    "rates": [
                        {"model": "gemini-4-hydrogen", "input": 2.0, "cache": 0.1, "output": 10.0},
                        {"model": "gemini-4-neon", "input": 4.0, "cache": 0.2, "output": 20.0},
                    ],
                }),
                encoding="utf-8",
            )
            entries = [
                # Recent 7d: Hydrogen = 1M fresh in ($2) + 2M cache ($0.2, saved $3.8) + 0.5M out ($5) => cost=$7.2, saved=$3.8
                {
                    "timestampMs": (now_s - 3600) * 1000.0,
                    "model": "Gemini 4 Hydrogen (XHigh)",
                    "responseModel": "gemini-4-hydrogen-tiered-high",
                    "projectName": "demo_proj",
                    "inputTokens": 1_000_000,
                    "cacheReadTokens": 2_000_000,
                    "outputTokens": 500_000,
                    "thinkingTokens": 100_000,
                    "durationMs": 5000,
                    "tps": 200.0,
                    "status": "success",
                },
                # 10 days ago (excluded from 7d, included in prev_7d and 30d)
                {
                    "timestampMs": (now_s - 10 * 86400) * 1000.0,
                    "model": "Gemini 4 Neon (High)",
                    "responseModel": "gemini-4-neon",
                    "projectName": "demo_proj",
                    "inputTokens": 500_000,
                    "cacheReadTokens": 0,
                    "outputTokens": 250_000,
                    "durationMs": 4000,
                    "tps": 150.0,
                    "status": "success",
                },
            ]
            (agy_dir / "usage-history-cache.json").write_text(json.dumps(entries), encoding="utf-8")
            u = read_antigravity_usage_analytics(agy_dir, now_epoch=now_s)
            self.assertTrue(u["available"])
            self.assertEqual(u["ranges"]["7d"]["requests"], 1)
            self.assertEqual(u["ranges"]["7d"]["total_tokens"], 3_500_000)
            self.assertAlmostEqual(u["ranges"]["7d"]["cost_usd"], 7.2, places=3)
            self.assertAlmostEqual(u["ranges"]["7d"]["saved_usd"], 3.8, places=3)
            self.assertEqual(u["ranges"]["7d"]["models"][0]["model"], "gemini-4-hydrogen")
            self.assertEqual(len(u["ranges"]["7d"]["bins"]["requests"]), 14)
            self.assertTrue(len(u["ranges"]["7d"]["heatmap"]) >= 1)
            self.assertEqual(u["ranges"]["30d"]["requests"], 2)
            self.assertEqual(u["prev_7d"]["requests"], 1)
            self.assertIsNotNone(u["wow_deltas"]["tokens_pct"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = load_config(root / "tier_cfg.json", allow_missing_projects=True, auto_init=True)
            next_cfg, applied, _ = merge_imported_config(cfg, {"settings": {"antigravity_plan_tier": "Google AI Ultra"}})
            self.assertIn("antigravity_plan_tier", applied)
            self.assertEqual(next_cfg.antigravity_plan_tier, "Google AI Ultra")
            self.assertEqual(export_portable_config(next_cfg)["settings"]["antigravity_plan_tier"], "Google AI Ultra")
        with self.assertRaises(ConfigError):
            validate_operational_settings({"antigravity_plan_tier": "bad<tier>"})

        html = DEFAULT_UI_HTML.read_text(encoding="utf-8")
        self.assertGreater(len(html), 100_000)
        self.assertLess(len(html.encode("utf-8")), 950 * 1024)
        self.assertFalse("<" + "select" in html.lower(), "Found forbidden <select tag/substring")
        self.assertFalse("ambient-canvas" in html, "Found forbidden ambient-canvas")
        self.assertFalse("film-grain-overlay" in html, "Found forbidden film-grain-overlay")
        self.assertFalse("toggle-sound-quick" in html, "Found forbidden topbar toggle-sound-quick")
        self.assertFalse("s-fx-rate" in html, "Found removed currency FX input s-fx-rate")
        self.assertFalse("pricing-modal" in html, "Found removed pricing modal")
        self.assertFalse("open-pricing-modal" in html, "Found removed pricing modal button")
        self.assertFalse("refresh-spin" in html, "Refresh button must stay static without spin animation")
        self.assertFalse("DUAL-ENGINE V2" in html.upper(), "Topbar DUAL-ENGINE V2 badge pill should be removed")
        self.assertFalse("q-agy-plan-tier" in html, "Antigravity plan plate must be read-only without selector")
        for marker in (
            "cb-dialog",
            "cb-tooltip",
            "popover",
            "overscroll-behavior: contain",
            "s-model-select",
            "eng-grid-3",
            "ev-footer",
            "kpi-grid-4",
            "quota-dual-grid",
            "plan-plate",
            "plan-plate-rivet",
            "safety-bar",
            "safety-btn",
            "health-list",
            "quota-source-card",
            "Codex Bridge v2.0.0",
            "engine-mark",
            "dual-engine-compare",
            "data-ov-engine",
            "antigravity_usage",
            "force_refresh",
        ):
            self.assertTrue(marker in html, f"Missing expected v2 UI marker: {marker}")


if __name__ == "__main__":
    unittest.main()
