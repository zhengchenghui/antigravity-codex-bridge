import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ag_codex_bridge.codex_runner import (
    CodexExecutableNotFound,
    build_codex_argv,
    create_codex_process,
    parse_codex_jsonl,
)
from ag_codex_bridge.config import BridgeConfig, resolve_codex_exe
from ag_codex_bridge.manager import BridgeManager


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.program_files = self.root / "Program Files"
        self.local = self.root / "LocalAppData"
        self.path_dir = self.root / "path"
        self.configured = self.root / "old/codex.exe"
        self.enterContext(patch.dict(os.environ, {
            "ProgramW6432": str(self.program_files),
            "LOCALAPPDATA": str(self.local),
            "PATH": str(self.path_dir),
        }))

    @staticmethod
    def make_file(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_discovery_priority_and_versions(self) -> None:
        windows_apps = self.program_files / "WindowsApps"
        store_old = self.make_file(windows_apps / "OpenAI.Codex_26.9.1.0_x64__test/app/resources/codex.exe")
        store_new = self.make_file(windows_apps / "OpenAI.Codex_26.12.1.0_x64__test/app/resources/codex.exe")
        (windows_apps / "OpenAI.Codex_26.13.1.0_x64__test").mkdir()
        local_old = self.make_file(self.local / "OpenAI/Codex/bin/ffff/codex.exe")
        local_new = self.make_file(self.local / "OpenAI/Codex/bin/0000/codex.exe")
        os.utime(local_old, (1_700_000_000, 1_700_000_000))
        os.utime(local_new, (1_700_000_100, 1_700_000_100))
        on_path = self.make_file(self.path_dir / "codex.exe")
        self.make_file(self.configured)
        cfg = BridgeConfig(codex_exe=self.configured)

        with patch("ag_codex_bridge.config._registered_codex_packages", return_value=[]) as registered:
            self.assertEqual(resolve_codex_exe(cfg.codex_exe), self.configured)
            self.configured.unlink()
            self.assertEqual(resolve_codex_exe(cfg.codex_exe), store_new)
            registered.assert_not_called()
            store_new.unlink()
            self.assertEqual(resolve_codex_exe(cfg.codex_exe), store_old)
            store_old.unlink()
            self.assertEqual(resolve_codex_exe(cfg.codex_exe), local_new)
            local_new.unlink()
            self.assertEqual(resolve_codex_exe(cfg.codex_exe), local_old)
            local_old.unlink()
            self.assertEqual(build_codex_argv(cfg, thread_id="thread_1")[0], str(on_path))
            on_path.unlink()
            self.assertIsNone(resolve_codex_exe(cfg.codex_exe))
            with self.assertRaisesRegex(CodexExecutableNotFound, "not found"):
                build_codex_argv(cfg)

    def test_registered_store_package_used_when_windowsapps_listing_is_denied(self) -> None:
        installed = self.root / "other volume/WindowsApps/OpenAI.Codex_26.12.1.0_x64__test"
        exe = self.make_file(installed / "app/resources/codex.exe")
        result = subprocess.CompletedProcess([], 0, stdout=f"{installed}\n", stderr="")
        with (
            patch.object(Path, "glob", side_effect=PermissionError),
            patch("ag_codex_bridge.config.subprocess.run", return_value=result) as query,
        ):
            self.assertEqual(resolve_codex_exe(self.configured), exe)
        self.assertIn("Get-AppxPackage -Name OpenAI.Codex", query.call_args.args[0][-1])

    def test_runner_and_dashboard_use_fallback_and_keep_configured_path(self) -> None:
        exe = self.make_file(self.path_dir / "codex.exe")
        cfg = BridgeConfig(codex_exe=self.configured, data_dir=self.root / "data")
        manager = BridgeManager(cfg, config_path=self.root / "config.json")
        with (
            patch("ag_codex_bridge.config._registered_codex_packages", return_value=[]),
            patch.object(manager, "_discover_available_models", return_value=[]),
            patch.object(manager, "_read_codex_quota_snapshot", return_value={}),
        ):
            process = create_codex_process(
                cfg, workspace_dir=self.root, prompt_text="测试",
                stdin_file=self.root / "prompt.txt",
                stdout_jsonl=self.root / "stdout.jsonl",
                stderr_log=self.root / "stderr.log",
            )
            state = manager.get_dashboard_state()["settings"]
            self.assertEqual(process.argv[0], str(exe))
            self.assertEqual(state["codex_exe"], str(self.configured))
            self.assertEqual(state["codex_effective_exe"], str(exe))
            self.assertTrue(state["codex_exists"])
            self.assertTrue(state["codex_fallback"])

            self.make_file(self.configured)
            state = manager.get_dashboard_state()["settings"]
            self.assertEqual(state["codex_effective_exe"], str(self.configured))
            self.assertFalse(state["codex_fallback"])

            self.configured.unlink()
            exe.unlink()
            state = manager.get_dashboard_state()["settings"]
            self.assertFalse(state["codex_exists"])
            self.assertFalse(state["codex_fallback"])
            self.assertIsNone(state["codex_effective_exe"])


class CodexJsonlTests(unittest.TestCase):
    def test_malformed_records_do_not_hide_final_message_or_usage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "codex.jsonl"
            usage = {"input_tokens": 12, "output_tokens": 3}
            path.write_text("\n".join([
                "null",
                '["unexpected"]',
                '{"truncated":',
                json.dumps({"type": "thread.started", "thread_id": "thread_1"}),
                json.dumps({"type": "item.completed", "item": ["invalid nested item"]}),
                json.dumps(
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "完成\u2028保留"}},
                    ensure_ascii=False,
                ),
                "",
                json.dumps({"type": "turn.completed", "usage": usage}),
            ]), encoding="utf-8")

            result = parse_codex_jsonl(path)
            self.assertEqual(result.thread_id, "thread_1")
            self.assertEqual(result.last_message, "完成\u2028保留")
            self.assertTrue(result.turn_completed)
            self.assertEqual(result.usage, usage)
            self.assertEqual(result.event_count, 4)
