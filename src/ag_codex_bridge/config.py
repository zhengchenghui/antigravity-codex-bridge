"""Configuration loading, atomic persistence, portable export/import, and path validation."""

from __future__ import annotations

import ctypes
import json
import os
import re
import stat
import subprocess
import time
from contextlib import suppress
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json, read_text_retry, replace_with_retry

DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    "node_modules",
    ".venv",
    "__pycache__",
    ".git",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "dist",
    "build",
)
REASONING_EFFORTS = ("default", "low", "medium", "high", "xhigh", "max", "ultra")
SUPPORTED_CURRENCIES = ("USD", "CNY")

# USD per 1M tokens (API-equivalent reference rates; editable in UI)
DEFAULT_MODEL_PRICING: dict[str, dict[str, float]] = {
    "default": {"input": 2.50, "cached_input": 0.25, "output": 15.00},
    "gpt-6.2-sol": {"input": 2.50, "cached_input": 0.25, "output": 15.00},
    "gpt-6.2-astra": {"input": 3.00, "cached_input": 0.30, "output": 18.00},
    "gpt-6.1-terra": {"input": 1.25, "cached_input": 0.125, "output": 10.00},
    "gpt-6.1-sol": {"input": 2.00, "cached_input": 0.20, "output": 12.00},
    "gpt-6-astra": {"input": 2.50, "cached_input": 0.25, "output": 15.00},
    "gpt-6-sol": {"input": 2.00, "cached_input": 0.20, "output": 12.00},
    "gpt-6-luna": {"input": 0.40, "cached_input": 0.04, "output": 1.60},
    "gpt-5.6-luna": {"input": 0.30, "cached_input": 0.03, "output": 1.20},
}

STORAGE_AND_IDLE_DEFAULTS = {
    "idle_timeout_seconds": 120,
    "max_retained_tasks": 15,
    "max_retained_backups": 30,
}

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetFileAttributesW.restype = wintypes.DWORD


class ConfigError(ValueError):
    """Raised when bridge configuration or project path validation fails."""


def validate_project_policy(settings: dict[str, Any]) -> dict[str, Any]:
    model = settings.get("codex_model", "")
    effort = settings.get("reasoning_effort", "")
    timeout = settings.get("timeout_seconds")
    instructions = settings.get("custom_instructions", "")
    if not isinstance(model, str) or (model and not re.fullmatch(r"[A-Za-z0-9._:/-]+", model)):
        raise ConfigError("'codex_model' must be empty or a valid model ID.")
    if not isinstance(effort, str) or (effort and effort not in REASONING_EFFORTS):
        raise ConfigError(f"'reasoning_effort' must be empty or one of: {', '.join(REASONING_EFFORTS)}.")
    if timeout is not None and (type(timeout) is not int or timeout < 1):
        raise ConfigError("'timeout_seconds' must be null or a positive integer.")
    if not isinstance(instructions, str):
        raise ConfigError("'custom_instructions' must be a string.")
    return {
        "codex_model": model,
        "reasoning_effort": effort,
        "timeout_seconds": timeout,
        "custom_instructions": instructions,
    }


def validate_operational_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Validate supplied idle, retention, sound, motion, currency, and override settings."""
    values: dict[str, Any] = {}
    for name in STORAGE_AND_IDLE_DEFAULTS.keys() & settings.keys():
        value = settings[name]
        if type(value) is not int or value < 0:
            raise ConfigError(f"'{name}' must be a non-negative integer.")
        values[name] = value
    for bool_key in ("sound_enabled", "motion_enabled", "allow_model_override"):
        if bool_key in settings:
            if not isinstance(settings[bool_key], bool):
                raise ConfigError(f"'{bool_key}' must be a boolean.")
            values[bool_key] = settings[bool_key]
    if "currency" in settings:
        cur = str(settings["currency"] or "").strip().upper()
        if cur not in SUPPORTED_CURRENCIES:
            raise ConfigError(f"'currency' must be one of: {', '.join(SUPPORTED_CURRENCIES)}.")
        values["currency"] = cur
    if "fx_rate_cny" in settings:
        try:
            fx = float(settings["fx_rate_cny"])
        except (TypeError, ValueError) as exc:
            raise ConfigError("'fx_rate_cny' must be a valid positive number.") from exc
        if not (0.5 <= fx <= 100.0):
            raise ConfigError("'fx_rate_cny' must be between 0.5 and 100.0.")
        values["fx_rate_cny"] = round(fx, 4)
    if "max_reasoning_effort" in settings:
        cap = settings["max_reasoning_effort"]
        if not isinstance(cap, str) or (cap and cap not in REASONING_EFFORTS[1:]):
            raise ConfigError(f"'max_reasoning_effort' must be empty or one of: {', '.join(REASONING_EFFORTS[1:])}.")
        values["max_reasoning_effort"] = cap
    if "antigravity_plan_tier" in settings:
        tier = settings["antigravity_plan_tier"]
        if not isinstance(tier, str):
            raise ConfigError("'antigravity_plan_tier' must be a string.")
        cleaned_tier = tier.strip()
        if len(cleaned_tier) > 40 or (cleaned_tier and not re.fullmatch(r"[A-Za-z0-9 ._-]+", cleaned_tier)):
            raise ConfigError("'antigravity_plan_tier' must be empty or a valid tier label (<= 40 chars).")
        values["antigravity_plan_tier"] = cleaned_tier
    return values


def _file_mtime(path: Path) -> int | None:
    try:
        info = path.stat()
    except (OSError, ValueError):
        return None
    return info.st_mtime_ns if stat.S_ISREG(info.st_mode) else None


def _registered_codex_packages() -> list[Path]:
    """Read package locations when WindowsApps cannot be enumerated."""
    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
             "Get-AppxPackage -Name OpenAI.Codex | Select-Object -ExpandProperty InstallLocation"],
            check=True, capture_output=True, encoding="utf-8", errors="replace",
            timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [Path(line.strip()) for line in result.stdout.splitlines() if line.strip()]


def _latest_store_codex(packages: list[Path]) -> Path | None:
    candidates = []
    for package in packages:
        version = re.match(r"OpenAI\.Codex_([0-9]+(?:\.[0-9]+){3})_", package.name, re.IGNORECASE)
        if version:
            exe = package / "app/resources/codex.exe"
            if _file_mtime(exe) is not None:
                candidates.append((tuple(map(int, version[1].split("."))), exe))
    return max(candidates, default=((), None))[1]


def _npm_codex_candidates() -> list[Path]:
    """Resolve global npm @openai/codex shim targets to native vendor codex.exe."""
    candidates: list[Path] = []
    app_data = os.environ.get("APPDATA")
    npm_roots = [Path(app_data) / "npm"] if app_data else []
    for d in os.get_exec_path():
        if not d:
            continue
        dp = Path(d.strip('"'))
        if (dp / "codex.cmd").is_file() or (dp / "codex.ps1").is_file():
            npm_roots.append(dp)
    seen: set[str] = set()
    rel_bins = (
        "node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/codex/codex.exe",
        "node_modules/@openai/codex-win32-arm64/vendor/aarch64-pc-windows-msvc/codex/codex.exe",
        "node_modules/@openai/codex/vendor/x86_64-pc-windows-msvc/codex/codex.exe",
    )
    for root in npm_roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        for rel in rel_bins:
            candidates.append(root / rel)
    return candidates


def resolve_codex_exe(configured: Path) -> Path | None:
    """Find the executable to use now, without changing the saved setting."""
    if _file_mtime(configured) is not None:
        return configured.absolute()

    program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
    windows_apps = Path(program_files) / "WindowsApps"
    # WindowsApps often permits access to known package paths but denies directory listing.
    try:
        store_exe = _latest_store_codex(list(windows_apps.glob("OpenAI.Codex_*")))
    except OSError:
        store_exe = None
    if store_exe is None:
        store_exe = _latest_store_codex(_registered_codex_packages())
    if store_exe is not None:
        return store_exe.absolute()

    local_app_data = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local")
    local_bin = Path(local_app_data) / "OpenAI/Codex/bin"
    # The desktop app uses version or content-hash directories here.
    try:
        local_candidates = [
            (mtime, exe) for exe in local_bin.glob("*/codex.exe")
            if (mtime := _file_mtime(exe)) is not None
        ]
    except OSError:
        local_candidates = []
    if local_candidates:
        return max(local_candidates)[1].absolute()

    for directory in os.get_exec_path():
        if directory:
            exe = Path(directory.strip('"')) / "codex.exe"
            if _file_mtime(exe) is not None:
                return exe.absolute()

    for candidate in _npm_codex_candidates():
        if _file_mtime(candidate) is not None:
            return candidate.absolute()
    return None


def detect_codex_access_error(exe: Path | None) -> str | None:
    """Check whether WindowsApps store ACLs prevent launching codex.exe directly."""
    if exe is None or "windowsapps" not in str(exe).lower():
        return None
    try:
        subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return None
    except PermissionError:
        return (
            f"Windows 商店版 {exe.name} 存在访问权限限制 (EACCES)。"
            "建议在 PowerShell 安装 npm 全局版：`npm i -g @openai/codex`，"
            "或在「设置 → 体检与体验」里切换为可执行的 codex.exe 路径。"
        )
    except (OSError, subprocess.SubprocessError):
        return None


def default_data_dir() -> Path:
    """Return the fixed per-user local data directory for bridge state and logs."""
    override = os.environ.get("AG_CODEX_BRIDGE_DATA_DIR")
    if override:
        return Path(override).resolve()
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "antigravity-codex-bridge"


def default_config_path() -> Path:
    """Return the bridge config.json path (overridable via AG_CODEX_BRIDGE_CONFIG)."""
    override = os.environ.get("AG_CODEX_BRIDGE_CONFIG")
    if override:
        return Path(override)
    return default_data_dir() / "config.json"


def is_reparse_point(path: Path) -> bool:
    """Return True if path is a Windows symlink, junction, or reparse point."""
    attrs = _kernel32.GetFileAttributesW(str(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        return path.is_symlink()
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or path.is_symlink()


def normalize_win_path(path: Path) -> str:
    """Normalize a path for stable Windows case-insensitive comparison."""
    resolved = os.path.abspath(str(path))
    if resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]
    return os.path.normcase(os.path.normpath(resolved))


def resolve_within_root(root: Path, rel_path: str) -> Path:
    """Resolve a relative path strictly inside root, rejecting escapes and reparse points."""
    if not rel_path or not isinstance(rel_path, str):
        raise ConfigError("Relative path must be a non-empty string.")
    if rel_path.startswith(("/", "\\")) or ":" in rel_path:
        raise ConfigError(f"Absolute or drive-qualified path is not allowed: {rel_path!r}")

    normalized_rel = rel_path.replace("\\", "/")
    parts = [p for p in normalized_rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ConfigError(f"Invalid relative path: {rel_path!r}")

    if is_reparse_point(root):
        raise ConfigError(f"Root directory itself is a reparse point: {root}")

    root_norm = normalize_win_path(root)
    cur = root
    for part in parts:
        cur = cur / part
        if is_reparse_point(cur):
            raise ConfigError(f"Reparse point / symlink not permitted in path: {cur}")

    cur_norm = normalize_win_path(cur)
    if cur_norm != root_norm and not cur_norm.startswith(root_norm + os.sep):
        raise ConfigError(f"Path escapes root directory: {rel_path!r}")
    return cur


@dataclass(frozen=True)
class CheckConfig:
    """Pre-registered verification command configuration."""

    check_id: str
    argv: list[str]
    timeout_seconds: int = 120


@dataclass(frozen=True)
class ProjectConfig:
    """Trusted local project registration (Mode A: plain local directory)."""

    project_id: str
    root_dir: Path
    ignore_patterns: tuple[str, ...] = DEFAULT_IGNORE_PATTERNS
    prep_commands: tuple[list[str], ...] = ()
    required_checks: tuple[str, ...] = ()
    checks: dict[str, CheckConfig] = field(default_factory=dict)
    codex_model: str = ""
    reasoning_effort: str = ""
    timeout_seconds: int | None = None
    custom_instructions: str = ""

    @property
    def normalized_root(self) -> str:
        """Canonical case-folded path string used as cross-process lock identity."""
        return normalize_win_path(self.root_dir)


@dataclass(frozen=True)
class BridgeConfig:
    """Top-level bridge configuration."""

    codex_exe: Path
    codex_model: str = ""
    codex_extra_args: tuple[str, ...] = ()
    ignore_user_config: bool = False
    data_dir: Path = field(default_factory=default_data_dir)
    default_wait_seconds: int = 45
    max_wait_seconds: int = 55
    default_job_timeout_seconds: int = 300
    max_result_bytes: int = 32768
    auto_use_active_workspace: bool = True
    model_pricing: dict[str, dict[str, float]] = field(default_factory=dict)
    projects: dict[str, ProjectConfig] = field(default_factory=dict)
    idle_timeout_seconds: int = 120
    max_retained_tasks: int = 15
    max_retained_backups: int = 30
    sound_enabled: bool = True
    motion_enabled: bool = True
    currency: str = "USD"
    fx_rate_cny: float = 7.25
    allow_model_override: bool = True
    max_reasoning_effort: str = ""
    antigravity_plan_tier: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def locks_dir(self) -> Path:
        return self.data_dir / "locks"

    @property
    def tasks_dir(self) -> Path:
        return self.data_dir / "tasks"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def ensure_dirs(self) -> None:
        """Create per-user runtime subdirectories if absent."""
        for d in (
            self.data_dir,
            self.locks_dir,
            self.tasks_dir,
            self.logs_dir,
            self.backups_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def _parse_pricing_raw(pricing_raw: Any) -> dict[str, dict[str, float]]:
    model_pricing: dict[str, dict[str, float]] = {}
    if pricing_raw is None:
        return model_pricing
    if not isinstance(pricing_raw, dict):
        raise ConfigError("'model_pricing' must be an object mapping model_name -> {input, cached_input, output}.")
    for mname, rates in pricing_raw.items():
        if not isinstance(mname, str) or not mname.strip() or not isinstance(rates, dict):
            raise ConfigError(f"Invalid pricing entry for model {mname!r}.")
        parsed_rates: dict[str, float] = {}
        for k in ("input", "cached_input", "output"):
            val = rates.get(k)
            try:
                fval = float(val)  # type: ignore[arg-type]
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"Model {mname!r} pricing field {k!r} must be a number.") from exc
            if fval < 0:
                raise ConfigError(f"Model {mname!r} pricing field {k!r} must be non-negative.")
            parsed_rates[k] = round(fval, 6)
        model_pricing[mname.strip()] = parsed_rates
    return model_pricing


def _parse_config_dict(raw: dict[str, Any], *, allow_missing_projects: bool = False) -> BridgeConfig:
    codex_exe_raw = raw.get("codex_exe")
    if not codex_exe_raw or not isinstance(codex_exe_raw, str):
        raise ConfigError("Config missing required string field 'codex_exe'.")
    codex_exe = Path(codex_exe_raw)

    data_dir_raw = raw.get("data_dir")
    data_dir = Path(data_dir_raw) if data_dir_raw else default_data_dir()

    extra_args_raw = raw.get("codex_extra_args") or []
    if not isinstance(extra_args_raw, list) or not all(isinstance(x, str) for x in extra_args_raw):
        raise ConfigError("'codex_extra_args' must be a list of strings.")

    model_pricing = _parse_pricing_raw(raw.get("model_pricing"))

    projects: dict[str, ProjectConfig] = {}
    projects_raw = raw.get("projects") or {}
    if not isinstance(projects_raw, dict):
        raise ConfigError("'projects' must be an object mapping project_id -> config.")

    for pid, pdata in projects_raw.items():
        if not isinstance(pdata, dict):
            raise ConfigError(f"Project {pid!r} config must be an object.")
        root_raw = pdata.get("root_dir")
        if not root_raw or not isinstance(root_raw, str):
            raise ConfigError(f"Project {pid!r} missing 'root_dir'.")
        root_dir = Path(os.path.abspath(root_raw))
        exists = root_dir.exists() and root_dir.is_dir()
        if not exists and not allow_missing_projects:
            raise ConfigError(f"Project {pid!r} root_dir does not exist or is not a directory: {root_dir}")
        if exists and is_reparse_point(root_dir):
            raise ConfigError(f"Project {pid!r} root_dir must not be a symlink/junction: {root_dir}")

        ignore = tuple(pdata.get("ignore_patterns") or DEFAULT_IGNORE_PATTERNS)
        prep_cmds = tuple(pdata.get("prep_commands") or ())
        for cmd in prep_cmds:
            if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
                raise ConfigError(f"Project {pid!r} prep_commands items must be non-empty string lists.")

        checks: dict[str, CheckConfig] = {}
        for cid, cdata in (pdata.get("checks") or {}).items():
            if not isinstance(cdata, dict):
                raise ConfigError(f"Project {pid!r} check {cid!r} must be an object.")
            argv = cdata.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                raise ConfigError(f"Project {pid!r} check {cid!r} 'argv' must be a non-empty string list.")
            timeout_s = int(cdata.get("timeout_seconds", 120))
            checks[cid] = CheckConfig(check_id=cid, argv=list(argv), timeout_seconds=timeout_s)

        req_checks = tuple(pdata.get("required_checks") or ())
        for rc in req_checks:
            if rc not in checks:
                raise ConfigError(f"Project {pid!r} required_check {rc!r} is not defined in 'checks'.")

        projects[pid] = ProjectConfig(
            project_id=pid,
            root_dir=root_dir,
            ignore_patterns=ignore,
            prep_commands=prep_cmds,
            required_checks=req_checks,
            checks=checks,
            **validate_project_policy(pdata),
        )

    return BridgeConfig(
        codex_exe=codex_exe,
        codex_model=str(raw.get("codex_model") or "").strip(),
        codex_extra_args=tuple(extra_args_raw),
        ignore_user_config=bool(raw.get("ignore_user_config", False)),
        data_dir=data_dir,
        default_wait_seconds=int(raw.get("default_wait_seconds", 45)),
        max_wait_seconds=int(raw.get("max_wait_seconds", 55)),
        default_job_timeout_seconds=int(raw.get("default_job_timeout_seconds", 300)),
        max_result_bytes=int(raw.get("max_result_bytes", 32768)),
        auto_use_active_workspace=bool(raw.get("auto_use_active_workspace", True)),
        model_pricing=model_pricing,
        projects=projects,
        **validate_operational_settings(raw),
    )


def load_config(
    path: Path | None = None,
    *,
    allow_missing_projects: bool = False,
    auto_init: bool = False,
) -> BridgeConfig:
    """Load and validate BridgeConfig from JSON file, with optional .bak recovery & auto-init."""
    cfg_path = path or default_config_path()
    if not cfg_path.exists():
        if auto_init:
            discovered = resolve_codex_exe(Path("codex.exe")) or Path("codex.exe")
            cfg = BridgeConfig(codex_exe=discovered, ignore_user_config=True)
            cfg.ensure_dirs()
            save_config(cfg, cfg_path)
            return cfg
        raise ConfigError(f"Bridge config file not found: {cfg_path}")

    try:
        raw: Any = json.loads(read_text_retry(cfg_path))
        if not isinstance(raw, dict):
            raise json.JSONDecodeError("Config root JSON must be an object.", "", 0)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        bak_path = cfg_path.with_name(cfg_path.name + ".bak")
        if bak_path.is_file():
            with suppress(OSError, UnicodeDecodeError, json.JSONDecodeError, ConfigError):
                bak_raw = json.loads(read_text_retry(bak_path))
                if not isinstance(bak_raw, dict):
                    raise ConfigError("Backup config root JSON is not an object.")
                cfg = _parse_config_dict(bak_raw, allow_missing_projects=allow_missing_projects)
                corrupt_dst = cfg_path.with_name(f"{cfg_path.name}.corrupt-{int(time.time())}")
                with suppress(OSError):
                    replace_with_retry(cfg_path, corrupt_dst, retries=2)
                with suppress(OSError):
                    atomic_write_json(cfg_path, bak_raw, backup_bak=False)
                return cfg
        raise ConfigError(f"Failed to parse config JSON {cfg_path}: {exc}") from exc

    return _parse_config_dict(raw, allow_missing_projects=allow_missing_projects)


def config_to_dict(cfg: BridgeConfig) -> dict[str, Any]:
    """Serialize BridgeConfig back into a clean config.json structure."""
    projects_obj: dict[str, Any] = {}
    for pid, proj in sorted(cfg.projects.items()):
        checks_obj = {
            cid: {
                "argv": list(chk.argv),
                "timeout_seconds": int(chk.timeout_seconds),
            }
            for cid, chk in sorted(proj.checks.items())
        }
        projects_obj[pid] = {
            "root_dir": str(proj.root_dir),
            "ignore_patterns": list(proj.ignore_patterns),
            "prep_commands": [list(c) for c in proj.prep_commands],
            "required_checks": list(proj.required_checks),
            "checks": checks_obj,
            "codex_model": proj.codex_model,
            "reasoning_effort": proj.reasoning_effort,
            "timeout_seconds": proj.timeout_seconds,
            "custom_instructions": proj.custom_instructions,
        }

    data: dict[str, Any] = {
        "codex_exe": str(cfg.codex_exe),
        "codex_model": str(cfg.codex_model),
        "codex_extra_args": list(cfg.codex_extra_args),
        "ignore_user_config": bool(cfg.ignore_user_config),
        "default_wait_seconds": int(cfg.default_wait_seconds),
        "max_wait_seconds": int(cfg.max_wait_seconds),
        "default_job_timeout_seconds": int(cfg.default_job_timeout_seconds),
        "max_result_bytes": int(cfg.max_result_bytes),
        "auto_use_active_workspace": bool(cfg.auto_use_active_workspace),
        "idle_timeout_seconds": int(cfg.idle_timeout_seconds),
        "max_retained_tasks": int(cfg.max_retained_tasks),
        "max_retained_backups": int(cfg.max_retained_backups),
        "sound_enabled": bool(cfg.sound_enabled),
        "motion_enabled": bool(cfg.motion_enabled),
        "currency": str(cfg.currency or "USD").upper(),
        "fx_rate_cny": float(cfg.fx_rate_cny),
        "allow_model_override": bool(cfg.allow_model_override),
        "max_reasoning_effort": str(cfg.max_reasoning_effort or ""),
        "antigravity_plan_tier": str(cfg.antigravity_plan_tier or ""),
        "projects": projects_obj,
    }
    if cfg.model_pricing:
        data["model_pricing"] = {
            m: {
                "input": float(r["input"]),
                "cached_input": float(r["cached_input"]),
                "output": float(r["output"]),
            }
            for m, r in sorted(cfg.model_pricing.items())
        }
    if cfg.data_dir != default_data_dir():
        data["data_dir"] = str(cfg.data_dir)
    return data


def save_config(cfg: BridgeConfig, path: Path | None = None) -> Path:
    """Atomically persist BridgeConfig to JSON with .bak mirror."""
    cfg_path = path or default_config_path()
    return atomic_write_json(cfg_path, config_to_dict(cfg), backup_bak=True)


def export_portable_config(cfg: BridgeConfig) -> dict[str, Any]:
    """Export schema-versioned portable settings without machine-specific paths or credentials."""
    payload: dict[str, Any] = {
        "schema": "ag-codex-bridge-config/v1",
        "schema_version": 1,
        "settings": {
            "codex_model": cfg.codex_model,
            "codex_extra_args": list(cfg.codex_extra_args),
            "ignore_user_config": bool(cfg.ignore_user_config),
            "default_wait_seconds": int(cfg.default_wait_seconds),
            "max_wait_seconds": int(cfg.max_wait_seconds),
            "default_job_timeout_seconds": int(cfg.default_job_timeout_seconds),
            "max_result_bytes": int(cfg.max_result_bytes),
            "auto_use_active_workspace": bool(cfg.auto_use_active_workspace),
            "idle_timeout_seconds": int(cfg.idle_timeout_seconds),
            "max_retained_tasks": int(cfg.max_retained_tasks),
            "max_retained_backups": int(cfg.max_retained_backups),
            "sound_enabled": bool(cfg.sound_enabled),
            "motion_enabled": bool(cfg.motion_enabled),
            "currency": cfg.currency,
            "fx_rate_cny": cfg.fx_rate_cny,
            "allow_model_override": bool(cfg.allow_model_override),
            "max_reasoning_effort": cfg.max_reasoning_effort,
            "antigravity_plan_tier": str(cfg.antigravity_plan_tier or ""),
        },
        "model_pricing": {
            m: {
                "input": float(r["input"]),
                "cached_input": float(r["cached_input"]),
                "output": float(r["output"]),
            }
            for m, r in sorted(cfg.model_pricing.items())
        },
    }
    return payload


def merge_imported_config(
    cfg: BridgeConfig,
    payload: dict[str, Any],
) -> tuple[BridgeConfig, list[str], list[str]]:
    """Validate and merge a portable config export onto cfg; returns (next_cfg, applied, skipped)."""
    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(raw_bytes) > 131072:
        raise ConfigError("导入配置体积超出 128 KiB 安全上限。")
    if not isinstance(payload, dict):
        raise ConfigError("导入配置必须为 JSON 对象。")

    settings_obj = payload.get("settings")
    if not isinstance(settings_obj, dict):
        settings_obj = payload

    applied: list[str] = []
    skipped: list[str] = []
    updates: dict[str, Any] = {}

    for ignored_key in ("codex_exe", "data_dir", "projects"):
        if ignored_key in payload or ignored_key in settings_obj:
            skipped.append(ignored_key)

    if "codex_model" in settings_obj:
        m = settings_obj["codex_model"]
        if isinstance(m, str) and (not m or re.fullmatch(r"[A-Za-z0-9._:/-]+", m.strip())):
            updates["codex_model"] = m.strip()
            applied.append("codex_model")
        else:
            skipped.append("codex_model")

    if "codex_extra_args" in settings_obj:
        args = settings_obj["codex_extra_args"]
        if isinstance(args, list) and all(isinstance(x, str) for x in args):
            updates["codex_extra_args"] = tuple(args)
            applied.append("codex_extra_args")
        else:
            skipped.append("codex_extra_args")

    for bkey in ("ignore_user_config", "auto_use_active_workspace"):
        if bkey in settings_obj:
            if isinstance(settings_obj[bkey], bool):
                updates[bkey] = settings_obj[bkey]
                applied.append(bkey)
            else:
                skipped.append(bkey)

    int_bounds = {
        "default_wait_seconds": (0, 120),
        "max_wait_seconds": (5, 120),
        "default_job_timeout_seconds": (10, 3600),
        "max_result_bytes": (4096, 262144),
    }
    for ikey, (lo, hi) in int_bounds.items():
        if ikey in settings_obj:
            val = settings_obj[ikey]
            if type(val) is int and lo <= val <= hi:
                updates[ikey] = val
                applied.append(ikey)
            else:
                skipped.append(ikey)

    try:
        op_vals = validate_operational_settings(settings_obj)
    except ConfigError:
        op_vals = {}
        for k in (
            *STORAGE_AND_IDLE_DEFAULTS.keys(),
            "sound_enabled",
            "motion_enabled",
            "allow_model_override",
            "currency",
            "fx_rate_cny",
            "max_reasoning_effort",
            "antigravity_plan_tier",
        ):
            if k in settings_obj:
                try:
                    single = validate_operational_settings({k: settings_obj[k]})
                    updates.update(single)
                    applied.append(k)
                except ConfigError:
                    skipped.append(k)
    else:
        for k, v in op_vals.items():
            updates[k] = v
            applied.append(k)

    pricing_in = payload.get("model_pricing")
    if pricing_in is not None:
        try:
            updates["model_pricing"] = _parse_pricing_raw(pricing_in)
            applied.append("model_pricing")
        except ConfigError:
            skipped.append("model_pricing")

    next_cfg = replace(cfg, **updates) if updates else cfg
    if next_cfg.default_wait_seconds > next_cfg.max_wait_seconds:
        next_cfg = replace(next_cfg, default_wait_seconds=next_cfg.max_wait_seconds)
    return next_cfg, applied, skipped
