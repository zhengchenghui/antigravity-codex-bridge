"""MCP stdio server exposing model tools, the sidebar UI, and app-only tools."""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, Icon, TextContent, ToolAnnotations
from pydantic import Field

from .config import default_config_path, load_config
from .manager import BridgeManager

# Strictly route all bridge logs to stderr; stdout belongs exclusively to MCP JSON-RPC.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("ag_codex_bridge")

APP_URI = "ui://codex-bridge/app.html"
DEFAULT_UI_HTML = Path(__file__).resolve().parent / "ui_dist" / "app.html"

PANE_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "global", "title": "Codex Bridge"},
            {"type": "aux_pane", "title": "Codex Bridge"},
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {"visibility": ["app"]},
}
_TIMEOUT_UNSET = object()
_OPTIONAL_PROJECT_TIMEOUT = Field(default_factory=lambda: _TIMEOUT_UNSET, strict=True, ge=1)

def _bridge_icon_svg(stroke: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{stroke}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M7.3 8.4 C9.5 4.8 14.5 4.8 16.7 8.4"/>'
        '<circle cx="5.5" cy="9.5" r="2"/>'
        '<circle cx="18.5" cy="9.5" r="2"/>'
        '<path d="M6.5 14.5 L9.5 17 L6.5 19.5"/>'
        '<path d="M12 19.5 H17.5"/>'
        "</svg>"
    )


def _svg_data_uri(svg: str) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


BRIDGE_ICONS: list[Icon] = [
    Icon(
        src=_svg_data_uri(_bridge_icon_svg("#374151")),
        mime_type="image/svg+xml",
        sizes=["any"],
        theme="light",
    ),
    Icon(
        src=_svg_data_uri(_bridge_icon_svg("#E4E4E7")),
        mime_type="image/svg+xml",
        sizes=["any"],
        theme="dark",
    ),
]

_manager: BridgeManager | None = None


def _get_manager() -> BridgeManager:
    if _manager is None:
        raise RuntimeError("BridgeManager is not initialized.")
    return _manager


def _load_app_html() -> str:
    override = os.environ.get("AG_CODEX_BRIDGE_APP_HTML")
    html_path = Path(override) if override else DEFAULT_UI_HTML
    if not html_path.exists():
        return (
            "<!doctype html><html><body style='font-family:sans-serif;padding:24px'>"
            "<h2>Codex Bridge UI 未构建</h2>"
            "<p>请在 ui 目录运行 <code>node build.mjs</code> 生成 ui_dist/app.html。</p>"
            "</body></html>"
        )
    return html_path.read_text(encoding="utf-8")


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    global _manager
    cfg_path = default_config_path()
    cfg = load_config(cfg_path, allow_missing_projects=True, auto_init=True)
    _manager = BridgeManager(cfg, config_path=cfg_path)
    if _manager.recovered_on_boot:
        logger.warning("Recovered interrupted jobs on startup: %s", _manager.recovered_on_boot)
    try:
        yield
    finally:
        logger.info("MCP host closed stdio; shutting down BridgeManager...")
        await _manager.shutdown()
        _manager = None


def _make_progress_cb(ctx: Context | None):
    if ctx is None:
        return None

    async def _cb(step: int, message: str) -> None:
        with suppress(Exception):
            await ctx.report_progress(progress=float(step), message=message[:160])

    return _cb


mcp = MCPServer("codex-bridge", icons=BRIDGE_ICONS, lifespan=_lifespan)


@mcp.resource(
    APP_URI,
    name="Codex Bridge Dashboard",
    description="Interactive visual configuration, task monitor, diff viewer, and safe apply UI.",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def codex_bridge_app_html() -> str:
    return _load_app_html()


# ---------------------------------------------------------------------------
# Model-facing orchestration tools
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Submit a new development task or continue an existing task in an isolated local workspace "
        "(or zero-copy read-only mode via mode='read_only') powered by Codex CLI. "
        "Supports bounded long-polling via wait_seconds (recommended 45)."
    ),
    annotations=ToolAnnotations(title="Submit Codex Task", destructiveHint=False, openWorldHint=False),
)
async def submit(
    request_id: Annotated[str, Field(description="Unique idempotency key for this submit request.")],
    project_id: Annotated[str | None, Field(description="Registered project_id (optional if workspace_dir is provided).")] = None,
    workspace_dir: Annotated[str | None, Field(description="Active local workspace directory path from the Antigravity conversation. Used automatically when project_id is omitted.")] = None,
    goal: Annotated[str | None, Field(description="Task goal (required for new task).")] = None,
    acceptance_criteria: Annotated[str | None, Field(description="Expected behavior & acceptance criteria (required for new task).")] = None,
    allowed_paths: Annotated[list[str] | None, Field(description="Relative paths Codex is allowed to edit.")] = None,
    forbidden_paths: Annotated[list[str] | None, Field(description="Relative paths Codex must not touch.")] = None,
    extra_check_ids: Annotated[list[str] | None, Field(description="Additional registered check_id list.")] = None,
    repro: Annotated[str | None, Field(description="Optional reproduction steps.")] = None,
    notes: Annotated[str | None, Field(description="Optional context or public test data notes.")] = None,
    task_id: Annotated[str | None, Field(description="Existing task_id when continuing a review fix.")] = None,
    previous_job_id: Annotated[str | None, Field(description="Previous job_id when continuing.")] = None,
    expected_snapshot_id: Annotated[str | None, Field(description="Expected snapshot_id before continuing.")] = None,
    feedback: Annotated[str | None, Field(description="Concrete review feedback for continuation.")] = None,
    wait_seconds: Annotated[int | None, Field(description="Bounded wait window in seconds (default 45, max 55).")] = 45,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
    mode: Annotated[str, Field(description="Execution mode: 'write' (isolated copy) or 'read_only' (zero-copy read-only analysis).")] = "write",
    images: Annotated[list[str] | None, Field(description="Optional local image file paths to pass via --image.")] = None,
    service_tier: Annotated[str | None, Field(description="Optional service_tier override ('priority', 'fast', or 'flex').")] = None,
    ephemeral: Annotated[bool, Field(description="Pass --ephemeral to Codex CLI when true.")] = False,
    ctx: Context | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": request_id,
        "project_id": project_id,
        "workspace_dir": workspace_dir,
        "goal": goal,
        "acceptance_criteria": acceptance_criteria,
        "allowed_paths": allowed_paths,
        "forbidden_paths": forbidden_paths,
        "extra_check_ids": extra_check_ids,
        "repro": repro,
        "notes": notes,
        "task_id": task_id,
        "previous_job_id": previous_job_id,
        "expected_snapshot_id": expected_snapshot_id,
        "feedback": feedback,
        "wait_seconds": wait_seconds,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "timeout_seconds": timeout_seconds,
        "idle_timeout_seconds": idle_timeout_seconds,
        "mode": mode,
        "images": images,
        "service_tier": service_tier,
        "ephemeral": ephemeral,
    }
    return await _get_manager().submit(payload, progress_cb=_make_progress_cb(ctx))


@mcp.tool(
    description=(
        "Query job status. Supports bounded long-polling with after_revision and wait_seconds "
        "to return immediately when state/revision changes or job reaches a terminal state."
    ),
    annotations=ToolAnnotations(title="Query Job Status", readOnlyHint=True, idempotentHint=True),
)
async def status(
    job_id: Annotated[str, Field(description="Job identifier returned by submit.")],
    after_revision: Annotated[int | None, Field(description="Wait until revision changes from this value.")] = None,
    wait_seconds: Annotated[int | None, Field(description="Bounded wait window in seconds (default 45, max 55).")] = 45,
    ctx: Context | None = None,
) -> dict[str, Any]:
    return await _get_manager().status(
        job_id,
        after_revision=after_revision,
        wait_seconds=wait_seconds,
        progress_cb=_make_progress_cb(ctx),
    )


@mcp.tool(
    description="Cancel an active or pending job and terminate its Windows child process tree.",
    annotations=ToolAnnotations(title="Cancel Codex Job", destructiveHint=False, idempotentHint=True),
)
async def cancel(
    job_id: Annotated[str, Field(description="Job identifier to cancel.")],
) -> dict[str, Any]:
    return await _get_manager().cancel(job_id)


@mcp.tool(
    description=(
        "Read structured delivery summary, independent verification results, unified diff preview "
        "or a specific snapshot entry_id, and optionally redacted log tail."
    ),
    annotations=ToolAnnotations(title="Read Job Result", readOnlyHint=True, idempotentHint=True),
)
async def read_result(
    job_id: Annotated[str, Field(description="Job identifier.")],
    entry_id: Annotated[str | None, Field(description="Specific snapshot entry_id (e.g., e001) to inspect full diff.")] = None,
    include_diff: Annotated[bool, Field(description="Include bounded unified diff preview.")] = True,
    include_log_tail: Annotated[bool, Field(description="Include redacted Codex log tail (for troubleshooting).")] = False,
    tail_lines: Annotated[int, Field(description="Number of log tail lines when include_log_tail=true.")] = 80,
) -> dict[str, Any]:
    return await _get_manager().read_result(
        job_id,
        entry_id=entry_id,
        include_diff=include_diff,
        include_log_tail=include_log_tail,
        tail_lines=tail_lines,
    )


@mcp.tool(
    description="Safely apply files from the latest verified task snapshot after diff review, saving a rollback backup first.",
    annotations=ToolAnnotations(title="Apply Verified Changes", destructiveHint=True),
)
async def apply(
    task_id: Annotated[str, Field(description="Task identifier returned by submit.")],
    expected_snapshot_id: Annotated[str, Field(description="Exact snapshot_id reviewed and approved for apply.")],
    selected_paths: list[str] | None = None,
) -> dict[str, Any]:
    result = _get_manager().apply_task(
        task_id, expected_snapshot_id=expected_snapshot_id, require_verified=True, selected_paths=selected_paths
    )
    result.pop("state", None)
    return result


@mcp.tool(
    description="Undo the last successful apply for a task. Force only with approval to overwrite later edits.",
    annotations=ToolAnnotations(title="Rollback Applied Changes", destructiveHint=True),
)
async def rollback(task_id: str, force: bool = False, selected_paths: list[str] | None = None) -> dict[str, Any]:
    result = _get_manager().rollback_task(task_id, force=force, selected_paths=selected_paths)
    result.pop("state", None)
    return result


# ---------------------------------------------------------------------------
# Sidebar / Aux-Pane entrypoint tool (zero required args)
# ---------------------------------------------------------------------------


@mcp.tool(
    name="open_codex_bridge",
    title="Codex Bridge",
    description="Open the Codex Bridge visual configuration, project registry, and task dashboard.",
    annotations=ToolAnnotations(title="Open Codex Bridge", readOnlyHint=True, idempotentHint=True),
    icons=BRIDGE_ICONS,
    meta=PANE_META,
)
async def open_codex_bridge() -> CallToolResult:
    state = _get_manager().get_dashboard_state()
    stats = state.get("stats", {})
    summary_text = (
        f"Codex Bridge 控制台已就绪：{stats.get('project_count', 0)} 个已注册项目，"
        f"{stats.get('task_count', 0)} 个任务，{stats.get('active_count', 0)} 个运行中。"
    )
    return CallToolResult(
        content=[TextContent(type="text", text=summary_text)],
        structured_content=state,
    )


# ---------------------------------------------------------------------------
# App-only backend tools (hidden from host conversation model, zero prompt cache impact)
# ---------------------------------------------------------------------------


@mcp.tool(description="App-only: fetch current Codex Bridge dashboard state.", meta=APP_ONLY_META)
async def app_get_state(force_refresh: bool = False) -> dict[str, Any]:
    return _get_manager().get_dashboard_state(force_refresh=force_refresh)


@mcp.tool(description="App-only: save and hot-reload global Codex Bridge settings.", meta=APP_ONLY_META)
async def app_save_settings(
    codex_exe: str,
    codex_model: str = "",
    reasoning_effort: str = "medium",
    ignore_user_config: bool = False,
    default_wait_seconds: int = 45,
    max_wait_seconds: int = 55,
    default_job_timeout_seconds: int = 300,
    max_result_bytes: int = 32768,
    auto_use_active_workspace: bool = True,
    idle_timeout_seconds: int | None = None,
    max_retained_tasks: int | None = None,
    max_retained_backups: int | None = None,
    sound_enabled: bool | None = None,
    motion_enabled: bool | None = None,
    currency: str | None = None,
    fx_rate_cny: float | None = None,
    allow_model_override: bool | None = None,
    max_reasoning_effort: str | None = None,
    antigravity_plan_tier: str | None = None,
) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "codex_exe": codex_exe,
        "codex_model": codex_model,
        "reasoning_effort": reasoning_effort,
        "ignore_user_config": ignore_user_config,
        "default_wait_seconds": default_wait_seconds,
        "max_wait_seconds": max_wait_seconds,
        "default_job_timeout_seconds": default_job_timeout_seconds,
        "max_result_bytes": max_result_bytes,
        "auto_use_active_workspace": auto_use_active_workspace,
    }
    for name, value in (
        ("idle_timeout_seconds", idle_timeout_seconds),
        ("max_retained_tasks", max_retained_tasks),
        ("max_retained_backups", max_retained_backups),
        ("sound_enabled", sound_enabled),
        ("motion_enabled", motion_enabled),
        ("currency", currency),
        ("fx_rate_cny", fx_rate_cny),
        ("allow_model_override", allow_model_override),
        ("max_reasoning_effort", max_reasoning_effort),
        ("antigravity_plan_tier", antigravity_plan_tier),
    ):
        if value is not None:
            settings[name] = value
    return _get_manager().save_settings(settings)


@mcp.tool(description="App-only: check the local Codex Bridge environment.", meta=APP_ONLY_META)
async def app_health_check() -> dict[str, Any]:
    return await _get_manager().run_health_check()


@mcp.tool(description="App-only: clean up eligible Codex Bridge task storage.", meta=APP_ONLY_META)
async def app_cleanup_storage(mode: str = "applied") -> dict[str, Any]:
    return _get_manager().cleanup_storage(mode=mode)


@mcp.tool(description="App-only: continue an existing Codex task with review feedback.", meta=APP_ONLY_META)
async def app_continue_task(
    task_id: str, feedback: str, model: str | None = None, reasoning_effort: str | None = None
) -> dict[str, Any]:
    return await _get_manager().continue_task_from_ui(
        task_id, feedback, model=model, reasoning_effort=reasoning_effort
    )


@mcp.tool(description="App-only: dispatch a new task in a registered project.", meta=APP_ONLY_META)
async def app_submit_task(
    project_id: str,
    goal: str,
    acceptance_criteria: str | None = None,
    allowed_paths: list[str] | None = None,
    forbidden_paths: list[str] | None = None,
    extra_check_ids: list[str] | None = None,
    repro: str | None = None,
    notes: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: int | None = None,
    request_id: str | None = None,
    mode: str = "write",
) -> dict[str, Any]:
    return await _get_manager().submit_task_from_ui(
        project_id, goal, acceptance_criteria,
        allowed_paths=allowed_paths,
        forbidden_paths=forbidden_paths,
        extra_check_ids=extra_check_ids,
        repro=repro,
        notes=notes,
        model=model,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        request_id=request_id,
        mode=mode,
    )


@mcp.tool(description="App-only: open a native OS folder picker dialog to select a local project directory.", meta=APP_ONLY_META)
async def app_pick_folder(initial_dir: str | None = None) -> dict[str, Any]:
    return await _get_manager().pick_local_folder(initial_dir)


@mcp.tool(description="App-only: detect local project stacks and suggest verification checks.", meta=APP_ONLY_META)
async def app_detect_project(root_dir: str) -> dict[str, Any]:
    return _get_manager().detect_project_profile(root_dir)


@mcp.tool(description="App-only: register or update a local project.", meta=APP_ONLY_META)
async def app_upsert_project(
    project_id: str,
    root_dir: str,
    ignore_patterns: list[str] | None = None,
    prep_commands: list[list[str]] | None = None,
    required_checks: list[str] | None = None,
    checks: dict[str, dict[str, Any]] | None = None,
    codex_model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: int | None = _OPTIONAL_PROJECT_TIMEOUT,
    custom_instructions: str | None = None,
) -> dict[str, Any]:
    policy = {key: value for key, value in (
        ("codex_model", codex_model),
        ("reasoning_effort", reasoning_effort),
        ("custom_instructions", custom_instructions),
    ) if value is not None}
    if timeout_seconds is not _TIMEOUT_UNSET and timeout_seconds is not _OPTIONAL_PROJECT_TIMEOUT:
        policy["timeout_seconds"] = timeout_seconds
    return _get_manager().upsert_project(
        {
            "project_id": project_id,
            "root_dir": root_dir,
            "ignore_patterns": ignore_patterns,
            "prep_commands": prep_commands or [],
            "required_checks": required_checks or [],
            "checks": checks or {},
            **policy,
        }
    )


@mcp.tool(description="App-only: remove a registered project.", meta=APP_ONLY_META)
async def app_delete_project(project_id: str) -> dict[str, Any]:
    return _get_manager().delete_project(project_id)


@mcp.tool(description="App-only: fetch full rounds, checks, and diff for a task.", meta=APP_ONLY_META)
async def app_get_task_detail(task_id: str) -> dict[str, Any]:
    return await _get_manager().get_task_detail(task_id)


@mcp.tool(description="App-only: fetch the diff and verification for a specific job round.", meta=APP_ONLY_META)
async def app_get_job_detail(job_id: str) -> dict[str, Any]:
    return await _get_manager().get_job_detail(job_id)


@mcp.tool(description="App-only: safely apply task snapshot to source directory with conflict check & backup.", meta=APP_ONLY_META)
async def app_apply_task(
    task_id: str, selected_paths: list[str] | None = None, expected_snapshot_id: str | None = None
) -> dict[str, Any]:
    return _get_manager().apply_task(task_id, expected_snapshot_id=expected_snapshot_id, selected_paths=selected_paths)


@mcp.tool(description="App-only: restore the source directory from the task's last apply backup.", meta=APP_ONLY_META)
async def app_rollback_task(task_id: str, force: bool = False, selected_paths: list[str] | None = None) -> dict[str, Any]:
    return _get_manager().rollback_task(task_id, force=force, selected_paths=selected_paths)


@mcp.tool(description="App-only: list a project's source recovery points.", meta=APP_ONLY_META)
async def app_list_project_backups(project_id: str, limit: int = 50) -> dict[str, Any]:
    return _get_manager().list_project_backups(project_id, limit=limit)


@mcp.tool(description="App-only: restore files from a source recovery point.", meta=APP_ONLY_META)
async def app_rollback_backup(
    history_id: str, force: bool = False, selected_paths: list[str] | None = None
) -> dict[str, Any]:
    return _get_manager().rollback_by_history(history_id, force=force, selected_paths=selected_paths)


@mcp.tool(description="App-only: discard task sandbox workspace files.", meta=APP_ONLY_META)
async def app_discard_task(task_id: str) -> dict[str, Any]:
    return _get_manager().discard_task(task_id)


@mcp.tool(description="App-only: cancel an active job.", meta=APP_ONLY_META)
async def app_cancel_job(job_id: str) -> dict[str, Any]:
    res = await _get_manager().cancel(job_id)
    res["state"] = _get_manager().get_dashboard_state()
    return res


@mcp.tool(description="App-only: clear project quarantine lock.", meta=APP_ONLY_META)
async def app_clear_quarantine(project_id: str) -> dict[str, Any]:
    return _get_manager().clear_quarantine(project_id)


@mcp.tool(description="App-only: save custom USD/1M token pricing overrides.", meta=APP_ONLY_META)
async def app_save_pricing(model_pricing: dict[str, dict[str, float]]) -> dict[str, Any]:
    return _get_manager().save_pricing(model_pricing)


@mcp.tool(description="App-only: reset model pricing back to built-in defaults.", meta=APP_ONLY_META)
async def app_reset_pricing() -> dict[str, Any]:
    return _get_manager().reset_pricing()


@mcp.tool(description="App-only: export portable Codex Bridge settings without machine-specific paths.", meta=APP_ONLY_META)
async def app_export_config() -> dict[str, Any]:
    return _get_manager().export_config()


@mcp.tool(description="App-only: validate and import portable settings onto active config.", meta=APP_ONLY_META)
async def app_import_config(payload: dict[str, Any]) -> dict[str, Any]:
    return _get_manager().import_config(payload)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
