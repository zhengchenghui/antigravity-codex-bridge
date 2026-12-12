import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ag_codex_bridge.codex_runner import build_codex_argv
from ag_codex_bridge.config import BridgeConfig, load_config
from ag_codex_bridge.manager import BridgeManager

MOCK_CODEX_SCRIPT = r'''
import json
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 1.2.3 (mock)")
    sys.exit(0)
if args == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit(0)

prompt = sys.stdin.read()
is_resume = "resume" in args

if "SLEEP_FOREVER" in prompt:
    print(json.dumps({"type": "thread.started", "thread_id": "thr_cancel_001"}), flush=True)
    Path("partial.txt").write_text("partial write before cancel\n", encoding="utf-8")
    for _ in range(300):
        time.sleep(0.2)
    sys.exit(0)

if not is_resume:
    print(json.dumps({"type": "thread.started", "thread_id": "thr_mock_123"}), flush=True)
    Path("app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    print(json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "Fixed add()."}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 50}}), flush=True)
else:
    tid = args[-2]
    print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
    Path("app.py").write_text("def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    print(json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "agent_message", "text": "Added mul()."}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1200, "cached_input_tokens": 950, "output_tokens": 60}}), flush=True)
'''


class E2EMockTests(unittest.TestCase):
    def _setup_env(self, root: Path) -> Path:
        proj_dir = root / "my_proj"
        proj_dir.mkdir()
        (proj_dir / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        (proj_dir / "test_app.py").write_text(
            "import unittest\nfrom app import add\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )

        mock_cli = root / "mock_codex.py"
        mock_cli.write_text(MOCK_CODEX_SCRIPT, encoding="utf-8")

        # Create a small .cmd wrapper or python wrapper? BridgeConfig takes codex_exe.
        # Wrap with a .bat file so Windows CreateProcessW runs python mock_codex.py cleanly!
        mock_bat = root / "mock_codex.bat"
        mock_bat.write_text(f'@"{sys.executable}" "{mock_cli}" %*\n', encoding="utf-8")

        cfg_path = root / "config.json"
        cfg_data = {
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
        cfg_path.write_text(json.dumps(cfg_data, indent=2), encoding="utf-8")
        return cfg_path

    def test_full_manager_lifecycle_and_cancel(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg_path = self._setup_env(root)
                mgr = BridgeManager(load_config(cfg_path))

                # 1. Round 1 with bounded long-poll -> completes in single submit call
                r1 = await mgr.submit(
                    {
                        "request_id": "r1",
                        "project_id": "demo",
                        "goal": "Fix add()",
                        "acceptance_criteria": "add(2, 3) == 5",
                        "wait_seconds": 20,
                    }
                )
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["status"], "completed")
                self.assertEqual(r1["verification_status"], "passed")
                task_id = r1["task_id"]
                job1 = r1["job_id"]
                snap1 = r1["snapshot_id"]

                res1 = await mgr.read_result(job1)
                self.assertEqual(res1["thread_id"], "thr_mock_123")
                self.assertIn("app.py", res1["changes"]["modified"])
                self.assertIn("return a + b", res1["diff_preview"])

                # 2. Round 2 continue reusing same task_id and thread_id
                r2 = await mgr.submit(
                    {
                        "request_id": "r2",
                        "task_id": task_id,
                        "previous_job_id": job1,
                        "expected_snapshot_id": snap1,
                        "feedback": "Add mul(a, b)",
                        "wait_seconds": 20,
                    }
                )
                self.assertTrue(r2["ok"])
                self.assertEqual(r2["status"], "completed")
                self.assertEqual(r2["round_index"], 2)
                self.assertEqual(r2["usage"]["cached_input_tokens"], 950)

                first_detail = await mgr.get_job_detail(job1)
                task_detail = await mgr.get_task_detail(task_id)
                self.assertEqual(first_detail["job"]["job_id"], job1)
                self.assertNotIn("def mul", first_detail["entries"][0]["diff"])
                self.assertIn("def mul", task_detail["entries"][0]["diff"])
                self.assertEqual([item["cache_hit_rate"] for item in task_detail["rounds"]], [0.0, 79.2])

                # Source directory MUST remain untouched until cli_apply
                self.assertIn("return a - b", (root / "my_proj" / "app.py").read_text(encoding="utf-8"))

                # 3. Cancel long-running job and verify residual partial.txt captured
                r3 = await mgr.submit(
                    {
                        "request_id": "r3",
                        "project_id": "demo",
                        "goal": "SLEEP_FOREVER",
                        "acceptance_criteria": "none",
                        "wait_seconds": 0,
                    }
                )
                self.assertTrue(r3["ok"])
                job3 = r3["job_id"]
                await asyncio.sleep(0.8)
                c3 = await mgr.cancel(job3)
                self.assertEqual(c3["status"], "cancelled")
                res3 = await mgr.read_result(job3)
                self.assertIn("partial.txt", res3["changes"]["added"])

                await mgr.shutdown()

        asyncio.run(_run())

    def test_mcp_stdio_handshake_lists_tools_resources_and_app_flows(self) -> None:
        async def _run_mcp() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg_path = self._setup_env(root)
                extra_proj = root / "extra_proj"
                extra_proj.mkdir()
                (extra_proj / "hello.py").write_text("x = 1\n", encoding="utf-8")
                (extra_proj / "pyproject.toml").touch()

                env = os.environ.copy()
                env["AG_CODEX_BRIDGE_CONFIG"] = str(cfg_path)
                env["CODEX_HOME"] = str(root / "codex_home")
                env["PYTHONUTF8"] = "1"

                server_params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "ag_codex_bridge.server"],
                    env=env,
                )
                async with stdio_client(server_params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        # 1. Verify UI resource
                        res_list = await session.list_resources()
                        ui_res = [r for r in res_list.resources if str(r.uri) == "ui://codex-bridge/app.html"]
                        self.assertEqual(len(ui_res), 1)
                        self.assertEqual(ui_res[0].mime_type, "text/html;profile=mcp-app")
                        read_res = await session.read_resource("ui://codex-bridge/app.html")
                        html_text = read_res.contents[0].text
                        self.assertIn("<div id=\"root\">", html_text)
                        self.assertIn("Codex Bridge", html_text)
                        for nav_label in ("概览", "请求事件", "额度", "设置"):
                            self.assertIn(nav_label, html_text)
                        self.assertNotIn('data-tab="pricing"', html_text)
                        self.assertIn("csel-trigger", html_text)
                        self.assertIn("switch-thumb", html_text)
                        for wave3_marker in ("toast-stack", "cb-tooltip", "unsaved-bar", "modal-backdrop", "并排", "快捷键"):
                            self.assertIn(wave3_marker, html_text)
                        self.assertNotIn("<select", html_text.lower())

                        # 2. Verify tools & _meta entrypoints / app-only visibility
                        tools_res = await session.list_tools()
                        by_name = {t.name: t for t in tools_res.tools}
                        model_tools = {"apply", "cancel", "read_result", "rollback", "status", "submit", "open_codex_bridge"}
                        self.assertTrue(model_tools.issubset(by_name))
                        self.assertEqual(set(by_name["apply"].input_schema["required"]), {"task_id", "expected_snapshot_id"})
                        for name in ("apply", "rollback"):
                            self.assertNotEqual((by_name[name].meta or {}).get("ui", {}).get("visibility"), ["app"])

                        open_meta = by_name["open_codex_bridge"].meta or {}
                        self.assertEqual(open_meta["ui"]["resourceUri"], "ui://codex-bridge/app.html")
                        ep_types = [e["type"] for e in open_meta["com.google.antigravity/ui"]["entrypoints"]]
                        self.assertEqual(ep_types, ["global", "aux_pane"])
                        open_icons = by_name["open_codex_bridge"].icons or []
                        self.assertGreaterEqual(len(open_icons), 1)
                        self.assertEqual(open_icons[0].mime_type, "image/svg+xml")
                        self.assertTrue(open_icons[0].src.startswith("data:image/svg+xml;base64,"))

                        app_only_names = [
                            "app_get_state",
                            "app_save_settings",
                            "app_health_check",
                            "app_cleanup_storage",
                            "app_continue_task",
                            "app_submit_task",
                            "app_upsert_project",
                            "app_delete_project",
                            "app_get_task_detail",
                            "app_get_job_detail",
                            "app_apply_task",
                            "app_rollback_task",
                            "app_list_project_backups",
                            "app_rollback_backup",
                            "app_discard_task",
                            "app_cancel_job",
                            "app_clear_quarantine",
                            "app_save_pricing",
                            "app_reset_pricing",
                            "app_pick_folder",
                            "app_detect_project",
                        ]
                        for aname in app_only_names:
                            self.assertIn(aname, by_name)
                            ameta = by_name[aname].meta or {}
                            self.assertEqual(ameta["ui"]["visibility"], ["app"])

                        # 3. Call open_codex_bridge and check structured_content
                        open_res = await session.call_tool("open_codex_bridge", arguments={})
                        self.assertIsNotNone(open_res.structured_content)
                        self.assertEqual(open_res.structured_content["stats"]["project_count"], 1)
                        self.assertIn("codex_model", open_res.structured_content["settings"])
                        self.assertIsInstance(open_res.structured_content["available_models"], list)
                        self.assertIn("pricing", open_res.structured_content)
                        self.assertIn("quota", open_res.structured_content)
                        self.assertIn("bridge_rolling_5h", open_res.structured_content["quota"])
                        self.assertIn("codex_snapshot", open_res.structured_content["quota"])
                        dashboard = open_res.structured_content
                        self.assertEqual(dashboard["storage"]["total_bytes"], 0)
                        self.assertEqual(dashboard["storage"]["task_sandbox_count"], 0)
                        self.assertEqual(
                            {key: dashboard["settings"][key] for key in (
                                "idle_timeout_seconds", "max_retained_tasks", "max_retained_backups", "sound_enabled",
                            )},
                            {
                                "idle_timeout_seconds": 120,
                                "max_retained_tasks": 15,
                                "max_retained_backups": 30,
                                "sound_enabled": True,
                            },
                        )

                        health_res = await session.call_tool("app_health_check", arguments={})
                        self.assertFalse(health_res.is_error, health_res.content)
                        health = health_res.structured_content
                        self.assertTrue(health["ok"], health)
                        self.assertEqual(len(health["checks"]), 5)
                        checks = {check["check_id"]: check for check in health["checks"]}
                        self.assertEqual(checks["codex_exe"]["message"], "codex-cli 1.2.3 (mock)")
                        for check_id in ("codex_exe", "codex_login", "data_dir_rw", "projects_integrity"):
                            self.assertEqual(checks[check_id]["status"], "ok", checks[check_id])
                        self.assertIn(checks["windows_sandbox"]["status"], ("ok", "warn"))

                        # 4. Hot-upsert a second project & save settings from App tool
                        detected = await session.call_tool("app_detect_project", arguments={"root_dir": str(extra_proj)})
                        self.assertFalse(detected.is_error, detected.content)
                        profile = detected.structured_content
                        self.assertEqual(profile["stacks"], ["python"])
                        self.assertEqual(profile["recommended_checks"][0]["check_id"], "py_unittest")
                        up_res = await session.call_tool(
                            "app_upsert_project",
                            arguments={
                                "project_id": "extra",
                                "root_dir": str(extra_proj),
                                "required_checks": [],
                                "checks": {},
                                "codex_model": "project-model",
                                "reasoning_effort": "high",
                                "timeout_seconds": 25,
                                "custom_instructions": "Always keep existing interfaces.",
                            },
                        )
                        up_data = json.loads(up_res.content[0].text)
                        self.assertTrue(up_data["ok"])
                        self.assertEqual(up_data["state"]["stats"]["project_count"], 2)

                        quick = await session.call_tool("app_submit_task", arguments={
                            "project_id": "extra", "goal": "Create app.py", "allowed_paths": ["app.py"],
                        })
                        self.assertFalse(quick.is_error, quick.content)
                        quick_data = quick.structured_content
                        self.assertTrue(quick_data["ok"], quick_data)
                        quick_job = quick_data["job"]
                        self.assertEqual(quick_job["status"], "accepted")
                        self.assertEqual((quick_job["model_used"], quick_job["reasoning_effort"]), ("project-model", "high"))
                        quick_status = await session.call_tool(
                            "status", arguments={"job_id": quick_job["job_id"], "wait_seconds": 15},
                        )
                        self.assertEqual(quick_status.structured_content["status"], "completed")
                        prompt = root / "data" / "tasks" / quick_job["task_id"] / "logs" / quick_job["job_id"] / "codex.stdin.txt"
                        self.assertIn("【项目专属规范与约束】\nAlways keep existing interfaces.", prompt.read_text(encoding="utf-8"))

                        for update, timeout in (({}, 25), ({"timeout_seconds": None}, None)):
                            saved = await session.call_tool("app_upsert_project", arguments={
                                "project_id": "extra", "root_dir": str(extra_proj), **update,
                            })
                            self.assertFalse(saved.is_error, saved.content)
                            extra = next(p for p in saved.structured_content["state"]["projects"] if p["project_id"] == "extra")
                            self.assertEqual(extra["timeout_seconds"], timeout)

                        set_res = await session.call_tool(
                            "app_save_settings",
                            arguments={
                                "codex_exe": json.loads(cfg_path.read_text(encoding="utf-8"))["codex_exe"],
                                "codex_model": "gpt-6.2-sol",
                                "reasoning_effort": "max",
                                "ignore_user_config": True,
                                "default_wait_seconds": 30,
                                "max_wait_seconds": 50,
                                "default_job_timeout_seconds": 180,
                                "max_result_bytes": 16384,
                                "auto_use_active_workspace": True,
                            },
                        )
                        set_data = json.loads(set_res.content[0].text)
                        self.assertTrue(set_data["ok"])
                        self.assertTrue(set_data["state"]["settings"]["ignore_user_config"])
                        self.assertTrue(set_data["state"]["settings"]["auto_use_active_workspace"])
                        self.assertEqual(set_data["state"]["settings"]["codex_model"], "gpt-6.2-sol")
                        self.assertEqual(set_data["state"]["settings"]["reasoning_effort"], "max")

                        # 4c. Verify submit(workspace_dir=...) auto-registers unregistered local folder & rejects drive root
                        auto_dir = root / "auto_ws_proj"
                        auto_dir.mkdir()
                        (auto_dir / "app.py").write_text("x = 1\n", encoding="utf-8")

                        bad_ws_res = await session.call_tool(
                            "submit",
                            arguments={
                                "request_id": "mcp-bad-ws",
                                "workspace_dir": str(Path(root.anchor)),
                                "goal": "Should fail",
                                "acceptance_criteria": "none",
                                "wait_seconds": 5,
                            },
                        )
                        bad_ws_data = json.loads(bad_ws_res.content[0].text)
                        self.assertFalse(bad_ws_data["ok"])
                        self.assertEqual(bad_ws_data["error_code"], "INVALID_WORKSPACE")

                        auto_res = await session.call_tool(
                            "submit",
                            arguments={
                                "request_id": "mcp-auto-ws",
                                "workspace_dir": str(auto_dir),
                                "goal": "Update app.py",
                                "acceptance_criteria": "add works",
                                "wait_seconds": 20,
                            },
                        )
                        auto_data = json.loads(auto_res.content[0].text)
                        self.assertTrue(auto_data["ok"])
                        self.assertEqual(auto_data["status"], "completed")
                        self.assertEqual(auto_data["project_id"], "auto_ws_proj")

                        # Verify build_codex_argv passes -m on both initial and resume turns
                        reloaded = load_config(cfg_path)
                        argv_init = build_codex_argv(reloaded)
                        argv_res = build_codex_argv(reloaded, thread_id="thr_abc")
                        self.assertIn("-m", argv_init)
                        self.assertIn("gpt-6.2-sol", argv_init)
                        self.assertIn("-m", argv_res)
                        self.assertIn("gpt-6.2-sol", argv_res)
                        self.assertIn("--ignore-user-config", argv_init)
                        self.assertIn("--ignore-user-config", argv_res)

                        # 4b. Verify app_save_pricing persists and survives subsequent app_save_settings
                        price_res = await session.call_tool(
                            "app_save_pricing",
                            arguments={
                                "model_pricing": {
                                    "default": {"input": 5.0, "cached_input": 0.5, "output": 20.0},
                                    "gpt-6.2-sol": {"input": 4.0, "cached_input": 0.4, "output": 16.0},
                                }
                            },
                        )
                        price_data = json.loads(price_res.content[0].text)
                        self.assertTrue(price_data["ok"])
                        self.assertEqual(price_data["state"]["pricing"]["effective"]["gpt-6.2-sol"]["input"], 4.0)

                        set_res2 = await session.call_tool(
                            "app_save_settings",
                            arguments={
                                "codex_exe": json.loads(cfg_path.read_text(encoding="utf-8"))["codex_exe"],
                                "codex_model": "gpt-6.2-sol",
                                "reasoning_effort": "max",
                                "ignore_user_config": True,
                                "default_wait_seconds": 30,
                                "max_wait_seconds": 50,
                                "default_job_timeout_seconds": 180,
                                "max_result_bytes": 16384,
                            },
                        )
                        set_data2 = json.loads(set_res2.content[0].text)
                        self.assertEqual(set_data2["state"]["pricing"]["effective"]["gpt-6.2-sol"]["input"], 4.0)

                        # 5. Submit a task, inspect its snapshot, and exercise both apply and rollback entry points.
                        call_res = await session.call_tool(
                            "submit",
                            arguments={
                                "request_id": "mcp-1",
                                "project_id": "demo",
                                "goal": "Fix add()",
                                "acceptance_criteria": "add(2,3)==5",
                                "wait_seconds": 20,
                            },
                        )
                        data = json.loads(call_res.content[0].text)
                        self.assertTrue(data["ok"])
                        self.assertEqual(data["status"], "completed")
                        self.assertEqual(data["verification_status"], "passed")

                        det_res = await session.call_tool("app_get_task_detail", arguments={"task_id": data["task_id"]})
                        det_data = json.loads(det_res.content[0].text)
                        self.assertTrue(det_data["ok"])
                        self.assertIn("return a + b", det_data["latest_result"]["diff_preview"])
                        job_detail = await session.call_tool("app_get_job_detail", arguments={"job_id": data["job_id"]})
                        self.assertFalse(job_detail.is_error, job_detail.content)
                        job_data = job_detail.structured_content
                        self.assertEqual(job_data["job"]["job_id"], data["job_id"])
                        self.assertEqual(job_data["entries"], det_data["entries"])
                        self.assertEqual(job_data["rounds"][0]["changes_counts"]["modified"], 1)
                        self.assertEqual(job_data["rounds"][0]["cache_hit_rate"], 0.0)
                        self.assertEqual(job_data["verification"]["status"], "passed")

                        async def call_task_tool(name: str, **arguments):
                            res = await session.call_tool(name, arguments={"task_id": data["task_id"], **arguments})
                            self.assertFalse(res.is_error)
                            return json.loads(res.content[0].text)

                        source_file = root / "my_proj" / "app.py"
                        entry = job_data["entries"][0]
                        self.assertEqual((entry["additions"], entry["deletions"]), (1, 1))
                        self.assertEqual(entry["source_uri"], source_file.as_uri())
                        original = source_file.read_bytes()
                        stale = await call_task_tool("apply", expected_snapshot_id="stale-snapshot")
                        self.assertFalse(stale["ok"])
                        self.assertNotIn("state", stale)
                        self.assertEqual(source_file.read_bytes(), original)

                        apply_data = await call_task_tool("apply", expected_snapshot_id=data["snapshot_id"])
                        self.assertTrue(apply_data["ok"])
                        self.assertNotIn("state", apply_data)
                        backup_dir = apply_data["apply_result"]["backup_dir"]
                        self.assertTrue((Path(backup_dir) / "rollback_manifest.json").is_file())
                        self.assertIn("return a + b", source_file.read_text(encoding="utf-8"))

                        state_res = await session.call_tool("app_get_state", arguments={})
                        applied_state = json.loads(state_res.content[0].text)
                        target_task = next(t for t in applied_state["tasks"] if t["task_id"] == data["task_id"])
                        target_ev = next(e for e in applied_state["events"] if e["task_id"] == data["task_id"])
                        for item in (target_task, target_ev):
                            self.assertTrue(item["can_rollback"])
                            self.assertEqual(item["backup_dir"], backup_dir)
                            self.assertIsNone(item["rolled_back_at"])

                        manual_edit = b"manual edit after apply"
                        source_file.write_bytes(manual_edit)
                        conflict = await call_task_tool("rollback")
                        self.assertFalse(conflict["ok"])
                        self.assertIn("conflict", conflict["error_message"].lower())
                        self.assertNotIn("state", conflict)
                        self.assertEqual(source_file.read_bytes(), manual_edit)

                        rollback_data = await call_task_tool("rollback", force=True)
                        self.assertTrue(rollback_data["ok"])
                        self.assertNotIn("state", rollback_data)
                        self.assertEqual(rollback_data["rollback_result"]["rolled_back_count"], 1)
                        self.assertEqual(source_file.read_bytes(), original)

                        app_data = await call_task_tool("app_apply_task", selected_paths=["app.py"])
                        self.assertTrue(app_data["ok"])
                        self.assertTrue(app_data["apply_result"]["partial"])
                        self.assertEqual(app_data["apply_result"]["applied_paths"], ["app.py"])
                        self.assertIn("return a + b", source_file.read_text(encoding="utf-8"))
                        reapplied_task = next(t for t in app_data["state"]["tasks"] if t["task_id"] == data["task_id"])
                        self.assertIsNone(reapplied_task["rolled_back_at"])

                        # Verify event telemetry fields (model_used, reasoning_effort, elapsed_seconds, cost_usd, saved_usd)
                        ev_list = app_data["state"]["events"]
                        self.assertGreaterEqual(len(ev_list), 1)
                        latest_ev = next(e for e in ev_list if e["task_id"] == data["task_id"])
                        self.assertEqual(latest_ev["model_used"], "gpt-6.2-sol")
                        self.assertEqual(latest_ev["reasoning_effort"], "max")
                        self.assertIsNotNone(latest_ev["elapsed_seconds"])
                        self.assertGreater(latest_ev["cost_usd"], 0.0)
                        self.assertIn("saved_usd", latest_ev)
                        self.assertEqual(latest_ev["changed_files"], ["app.py"])

                        app_rollback_data = await call_task_tool("app_rollback_task", selected_paths=["app.py"])
                        self.assertTrue(app_rollback_data["ok"])
                        self.assertEqual(source_file.read_bytes(), original)
                        rolled_back_state = app_rollback_data["state"]
                        rb_task = next(t for t in rolled_back_state["tasks"] if t["task_id"] == data["task_id"])
                        rb_ev = next(e for e in rolled_back_state["events"] if e["task_id"] == data["task_id"])
                        for item in (rb_task, rb_ev):
                            self.assertIsNone(item["applied_at"])
                            self.assertTrue(item["rolled_back_at"])
                            self.assertFalse(item["can_rollback"])

                        reapplied = await call_task_tool("app_apply_task", selected_paths=["app.py"])
                        self.assertTrue(reapplied["ok"], reapplied)
                        latest_history_id = reapplied["apply_result"]["history_id"]
                        timeline = await session.call_tool("app_list_project_backups", arguments={"project_id": "demo"})
                        self.assertFalse(timeline.is_error, timeline.content)
                        points = timeline.structured_content["backups"]
                        self.assertEqual(len(points), 3)
                        self.assertEqual(points[0]["history_id"], latest_history_id)
                        self.assertEqual(points[0]["applied_files"], ["app.py"])
                        self.assertTrue(points[0]["can_rollback"])
                        self.assertTrue(points[1]["rolled_back_at"])
                        restore = await session.call_tool("app_rollback_backup", arguments={
                            "history_id": latest_history_id, "selected_paths": ["app.py"],
                        })
                        self.assertFalse(restore.is_error, restore.content)
                        self.assertTrue(restore.structured_content["ok"], restore.structured_content)
                        self.assertEqual(restore.structured_content["rollback_result"]["rolled_back_paths"], ["app.py"])
                        self.assertEqual(source_file.read_bytes(), original)

                        # Verify app_reset_pricing restores defaults
                        rst_res = await session.call_tool("app_reset_pricing", arguments={})
                        rst_data = json.loads(rst_res.content[0].text)
                        self.assertTrue(rst_data["ok"])
                        self.assertEqual(rst_data["state"]["pricing"]["overrides"], {})
                        self.assertEqual(rst_data["state"]["pricing"]["effective"]["gpt-6.2-sol"]["input"], 2.5)

                        cleanup_res = await session.call_tool("app_cleanup_storage", arguments={"mode": "all_inactive"})
                        self.assertFalse(cleanup_res.is_error, cleanup_res.content)
                        cleanup = cleanup_res.structured_content
                        self.assertTrue(cleanup["ok"], cleanup)
                        self.assertEqual(cleanup["errors"], [])
                        self.assertEqual(cleanup["removed_tasks"], 3)
                        self.assertEqual(cleanup["removed_backups"], 0)
                        self.assertGreater(cleanup["freed_bytes"], 0)
                        self.assertEqual(cleanup["storage"]["task_sandbox_count"], 0)
                        self.assertEqual(cleanup["storage"], cleanup["state"]["storage"])

        asyncio.run(_run_mcp())


if __name__ == "__main__":
    unittest.main()
