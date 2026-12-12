"""Zero-spawn workspace rule discovery and passive Git state hazard inspection."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from .config import is_reparse_point

RULE_CANDIDATES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".cursorrules",
    ".github/copilot-instructions.md",
)

GIT_OPERATION_MARKERS: tuple[tuple[str, str], ...] = (
    ("rebase-merge", "交互式变基 (rebase-merge)"),
    ("rebase-apply", "变基/补丁应用 (rebase-apply)"),
    ("MERGE_HEAD", "合并冲突或未完成提交 (MERGE_HEAD)"),
    ("CHERRY_PICK_HEAD", "遴选提交进行中 (CHERRY_PICK_HEAD)"),
    ("REVERT_HEAD", "回滚提交进行中 (REVERT_HEAD)"),
    ("BISECT_LOG", "二分排错进行中 (BISECT_LOG)"),
)

_TREE_SKIP_NAMES = frozenset({".git", "node_modules", ".venv", "__pycache__", "dist", "build", ".next"})
_MAX_RULE_FILE_BYTES = 16384


def _resolve_git_dir(root_dir: Path) -> Path | None:
    dot_git = root_dir / ".git"
    if not dot_git.exists() or is_reparse_point(dot_git):
        return None
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if raw.lower().startswith("gitdir:"):
            target = Path(raw.split(":", 1)[1].strip())
            resolved = target if target.is_absolute() else (root_dir / target).resolve()
            if resolved.is_dir() and not is_reparse_point(resolved):
                return resolved
    return None


def inspect_workspace_git(root_dir: Path) -> dict[str, Any]:
    """Passively inspect .git/HEAD and operation markers without spawning git.exe."""
    git_dir = _resolve_git_dir(root_dir)
    if git_dir is None:
        return {"is_git": False, "branch": None, "hazards": [], "warning": ""}

    branch: str | None = None
    head_file = git_dir / "HEAD"
    if head_file.is_file() and not is_reparse_point(head_file):
        try:
            head_txt = head_file.read_text(encoding="utf-8", errors="replace").strip()
            if head_txt.startswith("ref: "):
                ref = head_txt[5:].strip()
                branch = ref.removeprefix("refs/heads/")
            elif head_txt:
                branch = f"detached@{head_txt[:8]}"
        except OSError:
            branch = None

    hazards: list[str] = []
    for marker, desc in GIT_OPERATION_MARKERS:
        if (git_dir / marker).exists():
            hazards.append(desc)

    warning = (
        f"检测到 Git 当前处于未完成状态（{', '.join(hazards)}），请避免在此期间改写仓库状态，回写前务必确认工作树冲突已清理。"
        if hazards
        else ""
    )
    return {"is_git": True, "branch": branch, "hazards": hazards, "warning": warning}


def _read_bounded_safe_file(root_dir: Path, rel_path: str, max_bytes: int = _MAX_RULE_FILE_BYTES) -> str | None:
    if is_reparse_point(root_dir):
        return None
    cur = root_dir
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    if not parts:
        return None
    for part in parts:
        if part.startswith(".env"):
            return None
        cur = cur / part
        if is_reparse_point(cur):
            return None
    if not cur.is_file():
        return None
    try:
        with cur.open("rb") as fh:
            raw = fh.read(max_bytes)
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace").strip()
    return text or None


def collect_workspace_context_pack(
    root_dir: Path,
    checks: dict[str, Any] | None = None,
    *,
    redactor: Callable[[str], str] | None = None,
    max_bytes: int = 4096,
) -> str:
    """Collect a compact, secret-scrubbed workspace summary (rules, top structure, checks, git hazards)."""
    if not root_dir.is_dir() or is_reparse_point(root_dir):
        return ""

    sections: list[str] = []

    git_info = inspect_workspace_git(root_dir)
    if git_info.get("warning"):
        sections.append(f"[Git 状态提醒] {git_info['warning']}")
    elif git_info.get("is_git") and git_info.get("branch"):
        sections.append(f"[Git 分支] {git_info['branch']}")

    try:
        entries = sorted(os.listdir(root_dir))
    except OSError:
        entries = []
    visible_entries = [name for name in entries if name not in _TREE_SKIP_NAMES and not name.startswith(".env")][:24]
    if visible_entries:
        sections.append("[工作区顶层结构] " + ", ".join(visible_entries))

    if checks:
        cmd_lines = []
        for cid, chk in sorted(checks.items()):
            argv = getattr(chk, "argv", None) or (chk.get("argv") if isinstance(chk, dict) else None)
            if argv:
                cmd_lines.append(f"- {cid}: {' '.join(str(a) for a in argv)}")
        if cmd_lines:
            sections.append("[已登记自检命令（改完可自行先验证）]\n" + "\n".join(cmd_lines))

    for rel in RULE_CANDIDATES:
        content = _read_bounded_safe_file(root_dir, rel)
        if not content:
            continue
        if redactor is not None:
            content = redactor(content)
        snippet = content[:1600].strip()
        if len(content) > 1600:
            snippet += "\n…(规则文件过长已截断)"
        sections.append(f"[项目规范 {rel}]\n{snippet}")
        # Keep rule snippets bounded to leave room comfortably within max_bytes
        if sum(len(s.encode("utf-8")) for s in sections) >= max_bytes:
            break

    combined = "\n\n".join(sections).strip()
    encoded = combined.encode("utf-8")
    if len(encoded) > max_bytes:
        combined = encoded[: max_bytes - 16].decode("utf-8", errors="ignore").rstrip() + "\n…(上下文已裁剪)"
    return combined
