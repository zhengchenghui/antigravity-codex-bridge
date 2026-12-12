"""Codex CLI invocation, UTF-8 stdin writing, JSONL parsing, bounded rollout readers, error classification, and log redaction."""

from __future__ import annotations

import json
import ntpath
import os
import re
import sys
import tomllib
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import BridgeConfig, REASONING_EFFORTS, detect_codex_access_error, resolve_codex_exe
from .winjob import ManagedProcess

# Preserve exact baseline patterns first (tests verify "stdout key: [REDACTED]" / "stderr authorization: [REDACTED]")
SECRET_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_-]{3,}"),
    re.compile(r"(OPENAI_API_KEY|GEMINI_API_KEY|TOKEN|SECRET)\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{25,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
)
_URL_CREDS_RE = re.compile(r"(https?://)[^:\s/@]+:[^@\s/]+@", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|client_secret|access_token|refresh_token|api_key)\s*[:=]\s*(['\"]?)[^\s,'\";]+\2"
)
_ENV_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:SECRET|PASSWORD|PRIVATE_KEY|ACCESS_TOKEN|REFRESH_TOKEN|AUTH_TOKEN)$"
    r"|^GITHUB_TOKEN$|^GH_TOKEN$|^NPM_TOKEN$|^DATABASE_URL$|^AWS_SECRET_ACCESS_KEY$|^AWS_SESSION_TOKEN$",
    re.IGNORECASE,
)
_EFFORT_SETTING = re.compile(r"^model_reasoning_effort\s*=\s*")
_SERVICE_TIER_SETTING = re.compile(r"^service_tier\s*=\s*")
_NON_FATAL_NOTICE_RE = re.compile(r"(deprecated|warning|notice|will be removed|under `.codex/config`)", re.IGNORECASE)


class CodexExecutableNotFound(FileNotFoundError):
    """Neither the configured executable nor a fallback installation was found."""


def redact_text(text: str) -> str:
    """Scrub likely tokens/credentials before returning diagnostic logs."""
    out = text
    for pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    out = _URL_CREDS_RE.sub(r"\1[REDACTED]@", out)
    out = _KV_SECRET_RE.sub(r"\1=[REDACTED]", out)
    return out


def build_sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a child-process environment scrubbing ambient secrets & Codex thread leakage."""
    env = {k: v for k, v in os.environ.items() if not _ENV_SECRET_KEY_RE.search(k)}
    env.pop("CODEX_THREAD_ID", None)
    env.pop("CODEX_SESSION_ID", None)
    env["NO_COLOR"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def _read_windows_sandbox_mode() -> str | None:
    """Read optional [windows] sandbox mode from ~/.codex/config.toml (never reads auth.json)."""
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    cfg_toml = codex_home / "config.toml"
    try:
        with cfg_toml.open("rb") as stream:
            windows = tomllib.load(stream).get("windows")
    except (OSError, ValueError):
        return None
    mode = windows.get("sandbox") if isinstance(windows, dict) else None
    return mode if isinstance(mode, str) and re.fullmatch(r"[A-Za-z0-9_-]+", mode) else None


def _split_reasoning_effort(extra_args: tuple[str, ...]) -> tuple[list[str], str]:
    """Separate the effective reasoning setting from the remaining CLI arguments."""
    cleaned: list[str] = []
    effort = "default"
    args = iter(extra_args)
    for arg in args:
        flag, sep, value = arg.partition("=")
        if flag not in ("-c", "--config"):
            cleaned.append(arg)
            continue
        if not sep:
            value = next(args, "")
        match = _EFFORT_SETTING.match(value.strip())
        if match:
            effort = value.strip()[match.end():].strip().strip("\"'")
        else:
            cleaned.append(arg)
            if not sep and value:
                cleaned.append(value)
    return cleaned, effort if effort in REASONING_EFFORTS else "default"


def configured_reasoning_effort(extra_args: tuple[str, ...]) -> str:
    return _split_reasoning_effort(extra_args)[1]


def with_reasoning_effort(extra_args: tuple[str, ...], effort: str) -> tuple[str, ...]:
    cleaned, _ = _split_reasoning_effort(extra_args)
    if effort in REASONING_EFFORTS[1:]:
        cleaned.extend(["-c", f'model_reasoning_effort="{effort}"'])
    return tuple(cleaned)


def build_codex_argv(
    cfg: BridgeConfig,
    *,
    thread_id: str | None = None,
    model_override: str | None = None,
    reasoning_effort_override: str | None = None,
    sandbox_mode: str = "workspace-write",
    images: Sequence[str] = (),
    service_tier: str | None = None,
    ephemeral: bool = False,
) -> list[str]:
    """Build the Codex CLI argv using the currently installed executable."""
    codex_exe = resolve_codex_exe(cfg.codex_exe)
    if codex_exe is None:
        raise CodexExecutableNotFound(
            f"Codex executable not found at {cfg.codex_exe}, in WindowsApps, "
            "in LocalAppData, npm global packages, or on PATH. Update codex_exe in Settings or install Codex."
        )
    if sandbox_mode not in ("workspace-write", "read-only"):
        sandbox_mode = "workspace-write"
    base = [
        str(codex_exe),
        "-a",
        "never",
        "exec",
        "-s",
        sandbox_mode,
        "--skip-git-repo-check",
        "--json",
    ]
    effort = (reasoning_effort_override or "").strip()
    extra = list(with_reasoning_effort(cfg.codex_extra_args, effort) if effort else cfg.codex_extra_args)
    joined_extra = " ".join(extra)
    if "approval_policy" not in joined_extra:
        extra = ["-c", 'approval_policy="never"', *extra]
    if service_tier and service_tier in ("priority", "fast", "flex") and not any(
        _SERVICE_TIER_SETTING.match(a.strip()) for a in extra
    ):
        extra.extend(["-c", f'service_tier="{service_tier}"'])
    if sys.platform == "win32" and "windows.sandbox" not in joined_extra:
        # Prevent headless Windows runs from hanging on elevated UAC prompts.
        win_sb = _read_windows_sandbox_mode() if cfg.ignore_user_config else None
        effective_sb = "unelevated" if (win_sb in (None, "elevated")) else win_sb
        extra = ["-c", f'windows.sandbox="{effective_sb}"', *extra]
    if cfg.ignore_user_config and "--ignore-user-config" not in extra:
        extra = ["--ignore-user-config", *extra]
    if ephemeral and "--ephemeral" not in extra:
        extra.append("--ephemeral")

    image_args: list[str] = []
    for img in list(images)[:16]:
        if isinstance(img, str) and img.strip():
            image_args.extend(["--image", img.strip()])

    model = (model_override or "").strip() or cfg.codex_model
    model_args = ["-m", model] if model else []
    if thread_id:
        # Keep [thread_id, "-"] strictly at the tail of resume invocations.
        return [
            *base,
            "resume",
            *model_args,
            *extra,
            *image_args,
            thread_id,
            "-",
        ]
    return [*base, *model_args, *extra, *image_args, "-"]


def _classify_command_category(command: str) -> str:
    low = command.lower()
    if re.search(r"\b(?:unittest|pytest|vitest|jest|mocha)\b", low):
        return "test"
    if re.search(r"\b(?:build|esbuild|tsc|webpack|vite|cargo\s+build)\b", low):
        return "build"
    if re.search(r"\b(?:select-string|get-content|get-childitem|rg|grep|find|ls|cat|head|tail)\b", low):
        return "search"
    return "shell"


def parse_live_step_event(ev: dict[str, Any], *, elapsed_s: float = 0.0) -> dict[str, Any] | None:
    """Extract a compact structured step record from a Codex CLI JSONL event."""
    if not isinstance(ev, dict):
        return None
    ev_type = ev.get("type")
    if ev_type == "thread.started":
        return {"kind": "status", "summary": "已建立 Codex 会话，正在阅读任务要求", "elapsed_s": round(elapsed_s, 1)}
    if ev_type == "turn.started":
        return {"kind": "status", "summary": "正在分析代码并规划修改方案", "elapsed_s": round(elapsed_s, 1)}

    item = ev.get("item")
    if ev_type not in ("item.started", "item.completed") or not isinstance(item, dict):
        return None

    completed = ev_type == "item.completed"
    item_type = item.get("type")
    if item_type == "file_change":
        changes = item.get("changes")
        paths = [
            change["path"]
            for change in (changes if isinstance(changes, list) else [])
            if isinstance(change, dict) and isinstance(change.get("path"), str) and change["path"]
        ]
        basenames = [redact_text(ntpath.basename(p)) for p in paths]
        summary = (
            f"{'已完成改动' if completed else '正在修改'}：{basenames[0]}"
            + (f" 等 {len(basenames)} 个文件" if len(basenames) > 1 else "")
            if basenames
            else ("已完成文件改动" if completed else "正在修改文件")
        )
        return {
            "kind": "file_change",
            "completed": completed,
            "category": "edit",
            "paths": [redact_text(p) for p in paths[:20]],
            "summary": summary,
            "elapsed_s": round(elapsed_s, 1),
        }

    if item_type == "command_execution":
        raw_cmd = item.get("command")
        cmd = redact_text(raw_cmd.strip())[:180] if isinstance(raw_cmd, str) else ""
        cat = _classify_command_category(cmd)
        exit_code = item.get("exit_code")
        label = (
            "运行单元测试" if cat == "test"
            else "运行构建/类型检查" if cat == "build"
            else "检索与阅读代码" if cat == "search"
            else "执行终端命令"
        )
        summary = f"{'已完成' if completed else '正在'}{label}"
        if cmd:
            summary += f": {cmd[:72]}"
        return {
            "kind": "command",
            "completed": completed,
            "category": cat,
            "command": cmd,
            "exit_code": exit_code if isinstance(exit_code, int) else None,
            "summary": summary,
            "elapsed_s": round(elapsed_s, 1),
        }

    if item_type == "reasoning":
        raw_txt = item.get("text")
        txt = redact_text(" ".join(raw_txt.splitlines()).strip())[:160] if isinstance(raw_txt, str) else ""
        return {
            "kind": "reasoning",
            "completed": completed,
            "summary": txt or "正在深度推理方案…",
            "elapsed_s": round(elapsed_s, 1),
        }

    if item_type == "agent_message" and isinstance(item.get("text"), str):
        txt = redact_text(" ".join(item["text"].splitlines()).strip())[:200]
        if txt:
            return {
                "kind": "message",
                "completed": completed,
                "summary": txt,
                "elapsed_s": round(elapsed_s, 1),
            }

    if item_type == "error" and isinstance(item.get("message"), str):
        return {
            "kind": "warning",
            "completed": True,
            "summary": redact_text(item["message"])[:200],
            "elapsed_s": round(elapsed_s, 1),
        }
    return None


def summarize_jsonl_event(
    ev: dict[str, Any], workspace_dir: Path | None = None
) -> tuple[str | None, bool]:
    """Translate Codex CLI events into short display text and step increments."""
    event_type = ev.get("type")
    if event_type == "thread.started":
        return "已建立 Codex 会话，正在阅读任务要求", False
    if event_type == "turn.started":
        return "正在分析代码并规划修改方案", False
    item = ev.get("item")
    if event_type not in ("item.started", "item.completed") or not isinstance(item, dict):
        return None, False

    started = event_type == "item.started"
    item_type = item.get("type")
    if item_type == "file_change":
        changes = item.get("changes")
        names = [
            ntpath.basename(change["path"])
            for change in (changes if isinstance(changes, list) else [])
            if isinstance(change, dict) and isinstance(change.get("path"), str) and change["path"]
        ]
        if not names:
            return ("正在修改文件" if started else "已完成文件改动"), not started
        label = redact_text(names[0])
        if len(names) > 1:
            label += f" 等 {len(names)} 个文件"
        return ("正在修改 " if started else "已完成改动：") + label, not started
    if item_type == "command_execution":
        command = item.get("command")
        command = command.lower() if isinstance(command, str) else ""
        if re.search(r"\b(?:unittest|pytest)\b", command):
            return "正在运行单元测试", started
        if re.search(r"\b(?:build|esbuild|tsc|npm|node)\b", command):
            return "正在运行构建或语法检查", started
        if re.search(r"\b(?:select-string|get-content|get-childitem|rg)\b", command):
            return "正在检索与阅读代码", started
        return "正在执行命令行检查", started
    if item_type == "agent_message" and isinstance(item.get("text"), str):
        return redact_text(" ".join(item["text"].splitlines()).strip())[:48] or None, False
    if item_type == "reasoning":
        return "正在深度推理方案…", False
    return None, False


def build_task_prompt(
    task_spec: dict[str, Any],
    *,
    is_continue: bool = False,
    project_instructions: str | None = None,
    workspace_context: str | None = None,
    prev_evidence: str | None = None,
) -> str:
    """Format a structured Task Brief or continuation feedback into UTF-8 prompt text."""
    if is_continue:
        parts = [
            "请基于当前工作区和已有上下文继续修复以下审查意见（保持既有合规功能不变）：",
            "",
            f"【修复意见】\n{task_spec.get('feedback', '')}",
        ]
        if prev_evidence and prev_evidence.strip():
            parts.append(f"\n【上轮执行与自检反馈】\n{prev_evidence.strip()}")
        if task_spec.get("allowed_paths"):
            parts.append(f"【允许修改路径】{', '.join(task_spec['allowed_paths'])}")
        if task_spec.get("forbidden_paths"):
            parts.append(f"【禁止修改路径】{', '.join(task_spec['forbidden_paths'])}")
        parts.append("\n完成后请简明总结修改点。")
        return "\n".join(parts).strip() + "\n"

    read_only = task_spec.get("mode") == "read_only"
    header = (
        "请只读分析当前工作区代码并回答以下问题（禁止修改任何文件，也不要交互等待）："
        if read_only
        else "请严格在当前工作区目录内完成以下开发任务，不要修改范围外文件，也不要交互等待："
    )
    parts = [
        header,
        "",
        f"【目标】\n{task_spec.get('goal', '')}",
        "",
        f"【预期行为与验收标准】\n{task_spec.get('acceptance_criteria', '')}",
        "",
        f"【允许修改路径】{', '.join(task_spec.get('allowed_paths') or ['*'])}",
        f"【禁止修改路径】{', '.join(task_spec.get('forbidden_paths') or ['无'])}",
    ]
    if task_spec.get("repro"):
        parts.append(f"\n【复现条件】\n{task_spec['repro']}")
    if task_spec.get("notes"):
        parts.append(f"\n【补充说明】\n{task_spec['notes']}")
    if project_instructions and project_instructions.strip():
        parts.append(f"\n【项目专属规范与约束】\n{project_instructions.strip()}")
    if workspace_context and workspace_context.strip():
        parts.append(f"\n【工作区上下文】\n{workspace_context.strip()}")
    parts.append("\n完成后请简明总结结果与验证情况。")
    return "\n".join(parts).strip() + "\n"


@dataclass
class CodexParseResult:
    thread_id: str | None
    last_message: str | None
    usage: dict[str, Any] | None
    turn_completed: bool
    turn_failed_msg: str | None
    errors: list[str]
    event_count: int
    warnings: list[str] = field(default_factory=list)
    tool_counts: dict[str, int] = field(default_factory=dict)
    live_steps: list[dict[str, Any]] = field(default_factory=list)


def parse_codex_jsonl(jsonl_path: Path) -> CodexParseResult:
    """Parse Codex CLI JSONL output defensively."""
    thread_id: str | None = None
    last_message: str | None = None
    usage: dict[str, Any] | None = None
    turn_completed = False
    turn_failed_msg: str | None = None
    errors: list[str] = []
    warnings: list[str] = []
    tool_counts: dict[str, int] = {"test": 0, "build": 0, "search": 0, "shell": 0, "edit": 0}
    live_steps: list[dict[str, Any]] = []
    event_count = 0

    try:
        stream = jsonl_path.open(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return CodexParseResult(None, None, None, False, None, [], 0)

    with stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(ev, dict):
                continue
            event_count += 1
            ev_type = ev.get("type")
            if ev_type == "thread.started":
                tid = ev.get("thread_id")
                if isinstance(tid, str) and tid:
                    thread_id = tid
            elif ev_type == "item.completed":
                item = ev.get("item")
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    last_message = item["text"]
                elif item.get("type") == "error" and isinstance(item.get("message"), str):
                    msg = item["message"]
                    if _NON_FATAL_NOTICE_RE.search(msg):
                        warnings.append(redact_text(msg))
                    else:
                        errors.append(msg)
                elif item.get("type") == "command_execution":
                    cmd = item.get("command") or ""
                    cat = _classify_command_category(cmd if isinstance(cmd, str) else "")
                    tool_counts[cat] = tool_counts.get(cat, 0) + 1
                elif item.get("type") == "file_change":
                    tool_counts["edit"] = tool_counts.get("edit", 0) + 1
            elif ev_type == "turn.completed":
                turn_completed = True
                if isinstance(ev.get("usage"), dict):
                    usage = ev["usage"]
            elif ev_type == "turn.failed":
                err_obj = ev.get("error")
                if isinstance(err_obj, dict) and isinstance(err_obj.get("message"), str):
                    turn_failed_msg = err_obj["message"]
                elif isinstance(ev.get("message"), str):
                    turn_failed_msg = ev["message"]
                else:
                    turn_failed_msg = json.dumps(ev, ensure_ascii=False)
            elif ev_type == "error":
                msg = ev.get("message")
                if isinstance(msg, str):
                    if _NON_FATAL_NOTICE_RE.search(msg):
                        warnings.append(redact_text(msg))
                    else:
                        errors.append(msg)

            if ev_type in ("thread.started", "turn.started", "item.completed"):
                step = parse_live_step_event(ev)
                if step:
                    live_steps.append(step)
                    if len(live_steps) > 60:
                        live_steps = live_steps[-60:]

    return CodexParseResult(
        thread_id=thread_id,
        last_message=last_message,
        usage=usage,
        turn_completed=turn_completed,
        turn_failed_msg=turn_failed_msg,
        errors=errors,
        event_count=event_count,
        warnings=warnings,
        tool_counts=tool_counts,
        live_steps=live_steps,
    )


def classify_codex_failure(
    returncode: int | None,
    parsed: CodexParseResult,
    stderr_text: str,
    *,
    configured_exe: Path | None = None,
) -> tuple[str, str, int | None]:
    """Classify Codex execution failure into (error_code, error_message, retry_after_seconds)."""
    combined = "\n".join(
        [
            stderr_text,
            parsed.turn_failed_msg or "",
            *parsed.errors,
        ]
    )
    low = combined.lower()

    if configured_exe is not None:
        acl_hint = detect_codex_access_error(configured_exe)
        if acl_hint:
            return ("WINDOWS_STORE_ACCESS_DENIED", acl_hint, None)

    if "login" in low or "unauthorized" in low or ("auth" in low and ("401" in low or "expired" in low or "not logged in" in low)):
        return (
            "AUTH_REQUIRED",
            "Codex authentication required or expired; please re-run official 'codex login'.",
            None,
        )

    if "429" in low or "rate limit" in low or "too many requests" in low:
        retry_after: int | None = None
        m = re.search(r"retry[-_\s]?after[:=\s]+(\d+)", low)
        if m:
            retry_after = int(m.group(1))
        return (
            "RATE_LIMITED",
            "Codex hit rate limit (HTTP 429 or upstream throttling).",
            retry_after or 30,
        )

    if "context_length_exceeded" in low or "maximum context length" in low or ("context window" in low and "exceed" in low):
        return ("CONTEXT_OVERFLOW", redact_text(combined[:600]), None)

    if any(tok in low for tok in ("unexpected eof", "stream disconnected", "stream closed", "connection reset", "incomplete response")):
        return ("STREAM_STALL_EOF", redact_text(combined[:600]), None)

    if any(tok in low for tok in ("502", "503", "504", "bad gateway", "service unavailable", "overloaded")):
        return ("UPSTREAM_UNAVAILABLE", redact_text(combined[:600]), 15)

    if any(tok in low for tok in ("econnrefused", "enotfound", "etimedout", "proxy", "certificate", "tls", "dns")):
        return ("PROXY_OR_NETWORK_ERROR", redact_text(combined[:600]), None)

    if "sandbox" in low and ("denied" in low or "blocked" in low or "policy" in low):
        return ("POLICY_DENIED", redact_text(combined[:600]), None)

    if parsed.turn_failed_msg:
        return ("CODEX_TURN_FAILED", redact_text(parsed.turn_failed_msg[:600]), None)

    if returncode == 0 and not parsed.turn_completed:
        return (
            "JSONL_INCOMPLETE",
            "Codex exited 0 but did not emit turn.completed JSONL event.",
            None,
        )

    detail = parsed.errors[-1] if parsed.errors else (stderr_text.strip() or f"exit_code={returncode}")
    return ("UNKNOWN_EXEC_ERROR", redact_text(detail[:600]), None)


# =============================================================================
# Bounded-Tail Passive Rollout Readers (zero auth.json access, O(1) disk reads)
# =============================================================================

def read_tail_lines(path: Path, max_bytes: int = 262144) -> list[str]:
    """Read only the bounded tail of a rollout JSONL file without full-file memory loads."""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            start = max(0, size - max_bytes)
            if start > 0:
                stream.seek(start - 1)
                aligned = stream.read(1) == b"\n"
            else:
                stream.seek(0)
                aligned = True
            raw = stream.read(max_bytes)
    except OSError:
        return []
    if not aligned:
        raw = raw.partition(b"\n")[2]
    return raw.decode("utf-8", errors="replace").splitlines()


def find_recent_rollout_files(codex_home: Path, limit: int = 12) -> list[Path]:
    """Discover recent rollout-*.jsonl files preferring today/yesterday date directories."""
    sessions_dir = codex_home / "sessions"
    if not sessions_dir.is_dir():
        return []
    now = datetime.now()
    date_dirs: list[Path] = []
    seen: set[Path] = set()
    for delta in range(0, 7):
        day = now - timedelta(days=delta)
        cand = sessions_dir / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
        if cand.is_dir():
            date_dirs.append(cand)
            seen.add(cand)

    files: list[tuple[int, Path]] = []
    for d in date_dirs:
        try:
            for f in d.glob("rollout-*.jsonl"):
                with suppress(OSError):
                    files.append((f.stat().st_mtime_ns, f))
        except OSError:
            continue

    if len(files) < limit:
        # Fallback for custom/mock fixtures storing rollout files outside recent calendar folders
        try:
            years = sorted((y for y in sessions_dir.iterdir() if y.is_dir()), reverse=True)[:2]
            for y in years:
                months = sorted((m for m in y.iterdir() if m.is_dir()), reverse=True)[:2]
                for m in months:
                    days = sorted((dy for dy in m.iterdir() if dy.is_dir()), reverse=True)[:5]
                    for dy in days:
                        if dy in seen:
                            continue
                        for f in dy.glob("rollout-*.jsonl"):
                            with suppress(OSError):
                                files.append((f.stat().st_mtime_ns, f))
            # Also handle flat rollout-*.jsonl directly under sessions_dir or one subdir
            for f in sessions_dir.glob("rollout-*.jsonl"):
                with suppress(OSError):
                    files.append((f.stat().st_mtime_ns, f))
        except OSError:
            pass

    files.sort(key=lambda item: item[0], reverse=True)
    return [f for _, f in files[:limit]]


def find_rollout_for_thread(codex_home: Path, thread_id: str) -> Path | None:
    """Locate the rollout JSONL file associated with a Codex thread_id."""
    if not thread_id:
        return None
    suffix = f"{thread_id}.jsonl"
    for f in find_recent_rollout_files(codex_home, limit=24):
        if f.name.endswith(suffix) or thread_id in f.name:
            return f
    return None


def has_rollout_activity(
    codex_home: Path,
    thread_id: str | None,
    prev_sig: tuple[int, int] | None,
) -> tuple[bool, tuple[int, int] | None]:
    """Return (activity_detected, current_sig) if the active rollout file grew or modified."""
    target = find_rollout_for_thread(codex_home, thread_id) if thread_id else None
    if target is None:
        recent = find_recent_rollout_files(codex_home, limit=1)
        target = recent[0] if recent else None
    if target is None:
        return False, prev_sig
    try:
        st = target.stat()
        sig = (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return False, prev_sig
    if prev_sig is None:
        return False, sig
    return sig != prev_sig, sig


def read_rollout_context_window(codex_home: Path, thread_id: str) -> dict[str, Any] | None:
    """Passively read context-window fill metrics from the tail of a thread rollout JSONL."""
    target = find_rollout_for_thread(codex_home, thread_id)
    if target is None:
        return None
    lines = read_tail_lines(target, max_bytes=262144)
    if not lines:
        return None
    for line in reversed(lines):
        if '"token_count"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        payload = obj.get("payload") if isinstance(obj, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        if not isinstance(info, dict):
            continue
        max_ctx = info.get("model_context_window")
        last_usage = info.get("last_token_usage")
        if not isinstance(max_ctx, (int, float)) or max_ctx <= 0 or not isinstance(last_usage, dict):
            continue
        in_tok = int(last_usage.get("input_tokens") or 0)
        cached_tok = int(last_usage.get("cached_input_tokens") or 0)
        out_tok = int(last_usage.get("output_tokens") or 0)
        used = int(last_usage.get("total_tokens") or (in_tok + cached_tok + out_tok) or in_tok)
        if used <= 0:
            used = in_tok + out_tok
        pct = round(min(100.0, max(0.0, (used / float(max_ctx)) * 100.0)), 1)
        return {
            "used_tokens": used,
            "context_window": int(max_ctx),
            "used_percent": pct,
        }
    return None


def _parse_iso_unix(ts: str | None) -> int | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def read_recent_rate_limit_samples(
    codex_home: Path, max_files: int = 8
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Read latest Codex quota snapshot + recent bounded-tail sample points for burn curves."""
    files = find_recent_rollout_files(codex_home, limit=max_files)
    if not files:
        return None, []

    latest_snap: dict[str, Any] | None = None
    best_key: tuple[int, str] | None = None
    collected: list[dict[str, Any]] = []

    for f in files:
        lines = read_tail_lines(f, max_bytes=262144)
        for line in lines:
            if '"rate_limits"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            payload = obj.get("payload") if isinstance(obj, dict) else None
            if not isinstance(payload, dict):
                continue
            rl = payload.get("rate_limits")
            if not isinstance(rl, dict):
                continue
            ts_str = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else ""
            ts_unix = _parse_iso_unix(ts_str)
            try:
                mtime_ns = f.stat().st_mtime_ns
            except OSError:
                mtime_ns = 0
            rec_key = (ts_unix or int(mtime_ns // 1_000_000_000), ts_str)
            if best_key is None or rec_key > best_key:
                best_key = rec_key
                latest_snap = {
                    "rate_limits": rl,
                    "source_file": str(f),
                    "source_timestamp": ts_str,
                    "source_mtime_ns": mtime_ns,
                }
            for win_key, win_label in (("primary", "5h"), ("secondary", "7d")):
                bucket = rl.get(win_key)
                if isinstance(bucket, dict) and isinstance(bucket.get("used_percent"), (int, float)):
                    collected.append(
                        {
                            "window_name": win_label,
                            "observed_at": ts_str or datetime.fromtimestamp(
                                max(1, mtime_ns // 1_000_000_000), tz=timezone.utc
                            ).isoformat(timespec="seconds"),
                            "resets_at": bucket.get("resets_at"),
                            "used_percent": float(bucket["used_percent"]),
                            "remaining_percent": max(0.0, 100.0 - float(bucket["used_percent"])),
                        }
                    )

    return latest_snap, collected


def create_codex_process(
    cfg: BridgeConfig,
    *,
    workspace_dir: Path,
    prompt_text: str,
    stdin_file: Path,
    stdout_jsonl: Path,
    stderr_log: Path,
    thread_id: str | None = None,
    model_override: str | None = None,
    reasoning_effort_override: str | None = None,
    sandbox_mode: str = "workspace-write",
    images: Sequence[str] = (),
    service_tier: str | None = None,
    ephemeral: bool = False,
) -> ManagedProcess:
    """Prepare UTF-8 stdin file and return an unstarted ManagedProcess."""
    argv = build_codex_argv(
        cfg,
        thread_id=thread_id,
        model_override=model_override,
        reasoning_effort_override=reasoning_effort_override,
        sandbox_mode=sandbox_mode,
        images=images,
        service_tier=service_tier,
        ephemeral=ephemeral,
    )
    stdin_file.parent.mkdir(parents=True, exist_ok=True)
    stdin_file.write_text(prompt_text, encoding="utf-8")

    env = build_sanitized_env()

    return ManagedProcess(
        argv=argv,
        cwd=workspace_dir,
        stdin_file=stdin_file,
        stdout_file=stdout_jsonl,
        stderr_file=stderr_log,
        env=env,
    )
