import json
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ag_codex_bridge.antigravity_quota import (
    _parse_agy_cli_usage_output,
    enrich_antigravity_snapshot_with_local_db,
    read_antigravity_quota_snapshot,
    read_antigravity_usage_analytics,
)
from ag_codex_bridge.config import BridgeConfig, ProjectConfig
from ag_codex_bridge.manager import BridgeManager


class AntigravityQuotaTests(unittest.TestCase):
    def test_reads_snapshots_samples_and_timeline_selecting_active_account(self) -> None:
        now_s = 1_796_916_000.0
        obs_ms = int((now_s - 60) * 1000)
        reset_5h_ms = int((now_s + 3600) * 1000)
        reset_weekly_ms = int((now_s + 5 * 86400) * 1000)
        expired_reset_ms = int((now_s - 30) * 1000)  # observed before reset, now past reset -> stale

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "account-timeline.json").write_text(
                json.dumps([
                    {"email": "old@example.com", "sinceMs": 100},
                    {"email": "active@example.com", "sinceMs": 200},
                ]),
                encoding="utf-8",
            )
            (root / "quota-snapshots.json").write_text(
                json.dumps({
                    "old@example.com": {
                        "email": "old@example.com",
                        "observedAt": obs_ms - 10_000,
                        "groups": [
                            {
                                "displayName": "Gemini Models",
                                "buckets": [
                                    {
                                        "bucketId": "gemini-5h",
                                        "window": "5h",
                                        "remainingFraction": 0.4,
                                        "resetTimeMs": expired_reset_ms,
                                    }
                                ],
                            }
                        ],
                    },
                    "active@example.com": {
                        "email": "active@example.com",
                        "observedAt": obs_ms,
                        "groups": [
                            {
                                "displayName": "Gemini Models",
                                "buckets": [
                                    {
                                        "bucketId": "gemini-weekly",
                                        "window": "weekly",
                                        "remainingFraction": 0.8716,
                                        "resetTimeMs": reset_weekly_ms,
                                    },
                                    {
                                        "bucketId": "gemini-5h",
                                        "window": "5h",
                                        "remainingFraction": 0.898,
                                        "resetTimeMs": reset_5h_ms,
                                    },
                                ],
                            },
                            {
                                "displayName": "Claude and GPT models",
                                "buckets": [
                                    {
                                        "bucketId": "3p-weekly",
                                        "window": "weekly",
                                        "remainingFraction": 0.7424,
                                        "resetTimeMs": reset_weekly_ms,
                                    },
                                    {
                                        "bucketId": "3p-5h",
                                        "window": "5h",
                                        "remainingFraction": 1.0,
                                        "resetTimeMs": None,
                                    },
                                ],
                            },
                        ],
                    },
                }),
                encoding="utf-8",
            )
            (root / "quota-samples.json").write_text(
                json.dumps([
                    {
                        "id": "active@example.com::gemini-5h",
                        "resetTimeMs": reset_5h_ms,
                        "active": True,
                        "lastAt": obs_ms,
                        "checkpoints": [
                            {
                                "observedRequests": 14,
                                "observedTokens": 250_000,
                                "observedCost": 1.25,
                            }
                        ],
                        "curve": [
                            {"atMs": obs_ms - 120_000, "fraction": 0.945},
                            {"atMs": obs_ms, "fraction": 0.898},
                        ],
                    }
                ]),
                encoding="utf-8",
            )

            snap = read_antigravity_quota_snapshot(data_dir=root, now_epoch=now_s)
            self.assertTrue(snap["available"])
            self.assertEqual(snap["active_email"], "active@example.com")
            self.assertEqual(len(snap["accounts"]), 2)
            self.assertEqual(snap["accounts"][0]["email"], "active@example.com")
            self.assertEqual([g["key"] for g in snap["groups"]], ["gemini", "claude"])

            gem = snap["groups"][0]
            self.assertEqual(gem["primary"]["remaining_percent"], 89.8)
            self.assertEqual(gem["primary"]["used_percent"], 10.2)
            self.assertFalse(gem["primary"]["is_stale"])
            self.assertEqual(gem["primary"]["observed_requests"], 14)
            self.assertEqual(gem["primary"]["observed_tokens"], 250_000)
            self.assertEqual(len(gem["primary"]["curve"]), 2)
            self.assertEqual(gem["secondary"]["remaining_percent"], 87.2)

            claude = snap["groups"][1]
            self.assertEqual(claude["primary"]["remaining_percent"], 100.0)
            self.assertIsNone(claude["primary"]["resets_at"])

            old_gem = snap["accounts"][1]["groups"][0]["primary"]
            self.assertTrue(old_gem["is_stale"])

    def test_missing_or_corrupt_files_return_unavailable_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist"
            snap_missing = read_antigravity_quota_snapshot(data_dir=missing)
            self.assertFalse(snap_missing["available"])
            self.assertEqual(snap_missing["groups"], [])

            corrupt = Path(tmp) / "corrupt"
            corrupt.mkdir()
            (corrupt / "quota-snapshots.json").write_text("{not-valid-json", encoding="utf-8")
            snap_corrupt = read_antigravity_quota_snapshot(data_dir=corrupt)
            self.assertFalse(snap_corrupt["available"])
            self.assertEqual(snap_corrupt["accounts"], [])

    def test_manager_dashboard_includes_antigravity_snapshot_and_ui_css_hover_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src"
            source.mkdir()
            agy_dir = root / "agy"
            agy_dir.mkdir()
            (agy_dir / "quota-snapshots.json").write_text(
                json.dumps({
                    "dev@example.com": {
                        "email": "dev@example.com",
                        "observedAt": 1_796_915_800_000,
                        "groups": [
                            {
                                "displayName": "Gemini Models",
                                "buckets": [
                                    {
                                        "bucketId": "gemini-5h",
                                        "window": "5h",
                                        "remainingFraction": 0.91,
                                        "resetTimeMs": 1_796_920_000_000,
                                    }
                                ],
                            }
                        ],
                    }
                }),
                encoding="utf-8",
            )

            cfg = BridgeConfig(codex_exe=root / "codex.exe", data_dir=root / "data", projects={"demo": ProjectConfig("demo", source)})
            mgr = BridgeManager(cfg, config_path=root / "config.json")
            with (
                patch.dict(os.environ, {"AG_POWERTOOLS_DATA_DIR": str(agy_dir)}),
                patch.object(mgr, "_discover_available_models", return_value=[]),
                patch.object(mgr, "_read_codex_quota_snapshot", return_value={"available": False}),
                patch("ag_codex_bridge.manager.resolve_codex_exe", return_value=None),
            ):
                dash = mgr.get_dashboard_state()
            agy = dash["quota"]["antigravity_snapshot"]
            self.assertTrue(agy["available"])
            self.assertEqual(agy["active_email"], "dev@example.com")
            self.assertEqual(agy["groups"][0]["primary"]["remaining_percent"], 91.0)

        app_html = Path(__file__).resolve().parents[1] / "src" / "ag_codex_bridge" / "ui_dist" / "app.html"
        html_text = app_html.read_text(encoding="utf-8")
        self.assertNotIn("<select", html_text.lower())
        self.assertIn("quota-dual-grid", html_text)
        self.assertIn("Antigravity 本机额度", html_text)
        for sotd_marker in (
            "cb-nav-pill",
            "toggle-motion",
            "toggle-sound",
            "synapse-wave",
        ):
            self.assertIn(sotd_marker, html_text)
        for removed_marker in ("ambient-canvas", "film-grain-overlay", "toggle-sound-quick"):
            self.assertNotIn(removed_marker, html_text)
        hover_match = re.search(r"\.btn\.primary:hover:not\(:disabled\)\s*\{([^}]*)\}", html_text)
        self.assertIsNotNone(hover_match, "Expected .btn.primary:hover:not(:disabled) rule in built CSS")
        assert hover_match is not None
        self.assertIn("background:", hover_match.group(1))
        self.assertIn("color:", hover_match.group(1))

    @staticmethod
    def _pb_varint(value: int) -> bytes:
        v = value & ((1 << 64) - 1) if value < 0 else value
        out = bytearray()
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    @classmethod
    def _pb_int(cls, num: int, val: int) -> bytes:
        return cls._pb_varint((num << 3) | 0) + cls._pb_varint(val)

    @classmethod
    def _pb_bytes(cls, num: int, raw: bytes) -> bytes:
        return cls._pb_varint((num << 3) | 2) + cls._pb_varint(len(raw)) + raw

    @classmethod
    def _pb_ts(cls, num: int, epoch_s: int) -> bytes:
        return cls._pb_bytes(num, cls._pb_int(1, epoch_s) + cls._pb_int(2, 0))

    def _create_mock_conv_db(
        self,
        db_path: Path,
        *,
        workspace_uri: str,
        rows: list[tuple[int, int, str, str, int, int, int, int]],
        wal_mode: bool = False,
    ) -> sqlite3.Connection | None:
        con = sqlite3.connect(str(db_path))
        if wal_mode:
            con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE trajectory_metadata_blob (id TEXT PRIMARY KEY, data BLOB)")
        con.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, metadata BLOB)")
        con.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")

        ws_entry = self._pb_bytes(1, workspace_uri.encode("utf-8"))
        con.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)", (self._pb_bytes(1, ws_entry),))

        for idx, ts_s, model_label, resp_model, in_t, cache_t, out_t, think_t in rows:
            step_meta = self._pb_ts(1, ts_s) + self._pb_ts(6, ts_s + 1) + self._pb_ts(7, ts_s + 5)
            con.execute("INSERT INTO steps VALUES (?, 15, ?)", (idx, step_meta))

            usage_msg = (
                self._pb_int(2, in_t)
                + self._pb_int(3, out_t)
                + self._pb_int(5, cache_t)
                + self._pb_int(9, think_t)
            )
            chat_msg = (
                self._pb_bytes(4, usage_msg)
                + self._pb_bytes(19, resp_model.encode("utf-8"))
                + self._pb_bytes(21, model_label.encode("utf-8"))
            )
            gen_msg = self._pb_bytes(1, chat_msg) + self._pb_int(2, idx)
            con.execute("INSERT INTO gen_metadata VALUES (?, ?)", (idx, gen_msg))

        con.commit()
        if wal_mode:
            # Keep connection open briefly so -wal exists with uncommitted checkpoint, then verify stage reader.
            return con
        con.close()
        return None

    def test_reads_local_conversation_dbs_with_wal_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conv_dir = root / "conversations"
            conv_dir.mkdir()
            cache_dir = root / "cache"
            cache_dir.mkdir()
            now_s = 1_800_000_000

            # DB 1: plain SQLite (Gemini 4 Hydrogen, recent 5h)
            # 1M fresh in ($1.50) + 2M cache ($0.15, saved $2.85) + 0.5M out ($3.75) => $5.40, saved $2.85
            db1 = conv_dir / "conv_plain.db"
            self._create_mock_conv_db(
                db1,
                workspace_uri="file:///c%3A/Users/dev/AlphaProj",
                rows=[(1, now_s - 600, "Gemini 4 Hydrogen (High)", "gemini-4-hydrogen", 1_000_000, 2_000_000, 500_000, 50_000)],
                wal_mode=False,
            )

            # DB 2: active WAL mode with -wal present (Claude Opus 4.6, 2 days ago)
            # 1M fresh in ($5.00) + 1M cache ($0.50, saved $4.50) + 0.2M out ($5.00) => $10.50, saved $4.50
            db2 = conv_dir / "conv_wal.db"
            wal_conn = self._create_mock_conv_db(
                db2,
                workspace_uri="file:///c%3A/Users/dev/BetaProj",
                rows=[(1, now_s - 2 * 86400, "Claude Opus 4.6 (Thinking)", "claude-opus-4-6", 1_000_000, 1_000_000, 200_000, 20_000)],
                wal_mode=True,
            )
            try:
                wal_file = Path(str(db2) + "-wal")
                self.assertTrue(wal_file.is_file() and wal_file.stat().st_size > 0)
                before_names = {p.name for p in conv_dir.iterdir()}

                u = read_antigravity_usage_analytics(
                    conversations_dirs=[conv_dir],
                    cache_dir=cache_dir,
                    now_epoch=float(now_s),
                )
                after_names = {p.name for p in conv_dir.iterdir()}
                self.assertEqual(before_names, after_names)

                self.assertTrue(u["available"])
                self.assertEqual(u["source"], "antigravity-local-db")
                self.assertEqual(u["source_file"], "conversations/*.db")
                self.assertTrue((cache_dir / "agy_local_usage_cache.json").is_file())

                r7 = u["ranges"]["7d"]
                self.assertEqual(r7["requests"], 2)
                self.assertEqual(r7["total_tokens"], 5_700_000)
                self.assertAlmostEqual(r7["cost_usd"], 15.9, places=3)
                self.assertAlmostEqual(r7["saved_usd"], 7.35, places=3)
                self.assertEqual({p["project_id"] for p in r7["projects"]}, {"AlphaProj", "BetaProj"})

                pools = u.get("local_pools") or {}
                self.assertEqual(pools["gemini"]["h5"]["requests"], 1)
                self.assertEqual(pools["gemini"]["d7"]["requests"], 1)
                self.assertEqual(pools["claude"]["h5"]["requests"], 0)
                self.assertEqual(pools["claude"]["d7"]["requests"], 1)
                self.assertAlmostEqual(pools["claude"]["d7"]["cost_usd"], 10.5, places=3)

                # Cache reuse test: second read succeeds and matches identically
                u2 = read_antigravity_usage_analytics(
                    conversations_dirs=[conv_dir],
                    cache_dir=cache_dir,
                    now_epoch=float(now_s),
                )
                self.assertEqual(u2["ranges"]["7d"]["requests"], 2)
                self.assertEqual(u2["ranges"]["7d"]["total_tokens"], 5_700_000)
            finally:
                if wal_conn is not None:
                    wal_conn.close()

    def test_quota_snapshot_mirror_survives_powertools_removal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pt_dir = root / "agy-powertools"
            pt_dir.mkdir()
            mirror_dir = root / "codex-bridge" / "agy_mirror"
            now_s = 1_800_000_000.0
            obs_ms = int((now_s - 120) * 1000)
            future_reset_ms = int((now_s + 3600) * 1000)

            (pt_dir / "quota-snapshots.json").write_text(
                json.dumps({
                    "owner@example.com": {
                        "email": "owner@example.com",
                        "observedAt": obs_ms,
                        "planName": "Google AI Ultra",
                        "groups": [
                            {
                                "displayName": "Gemini Models",
                                "buckets": [
                                    {
                                        "bucketId": "gemini-5h",
                                        "window": "5h",
                                        "remainingFraction": 0.85,
                                        "resetTimeMs": future_reset_ms,
                                    }
                                ],
                            }
                        ],
                    }
                }),
                encoding="utf-8",
            )
            (pt_dir / "fx-rate.json").write_text(json.dumps({"usdToCny": 7.21}), encoding="utf-8")

            live = read_antigravity_quota_snapshot(data_dir=pt_dir, now_epoch=now_s, mirror_dir=mirror_dir)
            self.assertTrue(live["available"])
            self.assertFalse(live.get("from_mirror"))
            self.assertTrue((mirror_dir / "quota-snapshots.json").is_file())
            self.assertTrue((mirror_dir / "fx-rate.json").is_file())

            # Simulate uninstalling Powertools
            shutil.rmtree(pt_dir)

            mirrored = read_antigravity_quota_snapshot(data_dir=pt_dir, now_epoch=now_s + 7200, mirror_dir=mirror_dir)
            self.assertTrue(mirrored["available"])
            self.assertTrue(mirrored.get("from_mirror"))
            self.assertEqual(mirrored["source"], "codex-bridge-mirror")
            self.assertEqual(mirrored["active_email"], "owner@example.com")
            self.assertEqual(mirrored["accounts"][0]["plan_label"], "Google AI Ultra")
            # Past reset boundary -> accurately marked stale instead of falsely fresh
            self.assertTrue(mirrored["groups"][0]["primary"]["is_stale"])
            self.assertAlmostEqual(mirrored["fx_cache"]["usd_to_cny"], 7.21, places=2)

    def test_official_agy_cli_usage_json_and_local_db_enrichment(self) -> None:
        raw_cli_json = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.68325,
                                    "reset_time": "2026-12-16T03:12:58Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.88703,
                                    "reset_time": "2026-12-12T09:12:49Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.74235,
                                    "reset_time": "2026-12-16T08:05:17Z",
                                },
                                {
                                    "id": "3p-5h",
                                    "window": "5h",
                                    "remaining_fraction": 1.0,
                                },
                            ],
                        },
                    ]
                },
            },
        })
        parsed_groups = _parse_agy_cli_usage_output(raw_cli_json)
        self.assertIsNotNone(parsed_groups)
        assert parsed_groups is not None
        self.assertEqual(len(parsed_groups), 2)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mirror_dir = root / "agy_mirror"
            conv_dir = root / "conversations"
            conv_dir.mkdir()
            cache_dir = root / "cache"
            cache_dir.mkdir()

            # 2026-12-12T08:50:00Z = 1797065400
            now_s = 1_797_065_400
            self._create_mock_conv_db(
                conv_dir / "c1.db",
                workspace_uri="file:///c%3A/Users/dev/UltraWork",
                rows=[
                    (1, now_s - 7200, "Gemini 4 Neon (High)", "gemini-4-neon", 10_000_000, 120_000_000, 5_000_000, 500_000),
                    (2, now_s - 1800, "Gemini 4 Carbon (High)", "gemini-4-carbon", 15_000_000, 100_000_000, 4_000_000, 400_000),
                ],
            )

            fake_exe = root / "fake_agy.exe"
            fake_exe.write_text("stub", encoding="utf-8")
            with (
                patch.dict(os.environ, {"AG_POWERTOOLS_DATA_DIR": ""}, clear=False),
                patch("ag_codex_bridge.antigravity_quota.resolve_agy_exe", return_value=fake_exe),
                patch("ag_codex_bridge.antigravity_quota._run_agy_cli_usage_json", return_value=parsed_groups) as mock_cli,
            ):
                snap = read_antigravity_quota_snapshot(
                    now_epoch=float(now_s),
                    mirror_dir=mirror_dir,
                    allow_agy_cli=True,
                    force_refresh=True,
                )
                self.assertEqual(mock_cli.call_count, 1)
                self.assertTrue(snap["available"])
                self.assertEqual(snap["source"], "agy-cli")
                self.assertEqual(snap["source_file"], "agy usage --json")
                self.assertTrue((mirror_dir / "agy-cli-quota.json").is_file())

                enriched = enrich_antigravity_snapshot_with_local_db(
                    snap,
                    now_epoch=float(now_s),
                    conversations_dirs=[conv_dir],
                    cache_dir=cache_dir,
                )
                self.assertEqual(enriched["accounts"][0]["plan_label"], "Google AI Ultra")
                gem = enriched["groups"][0]
                self.assertEqual(gem["key"], "gemini")
                self.assertEqual(gem["primary"]["remaining_percent"], 88.7)
                self.assertEqual(gem["primary"]["observed_requests"], 2)
                self.assertGreater(gem["primary"]["observed_tokens"], 200_000_000)
                self.assertIsNotNone(gem["primary"]["calibration"])
                self.assertGreaterEqual(len(gem["primary"]["curve"]), 2)
                self.assertEqual(gem["secondary"]["remaining_percent"], 68.3)
                self.assertIsNotNone(gem["secondary"]["calibration"])

                claude = enriched["groups"][1]
                self.assertEqual(claude["key"], "claude")
                self.assertEqual(claude["primary"]["remaining_percent"], 100.0)
                self.assertEqual(claude["secondary"]["remaining_percent"], 74.2)

                # Cached call within TTL must NOT invoke CLI again
                snap_cached = read_antigravity_quota_snapshot(
                    now_epoch=float(now_s + 30),
                    mirror_dir=mirror_dir,
                    allow_agy_cli=True,
                    force_refresh=False,
                )
                self.assertTrue(snap_cached["available"])
                self.assertEqual(mock_cli.call_count, 1)
