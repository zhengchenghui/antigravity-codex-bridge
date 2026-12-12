"""Passive read-only reader for local Antigravity quota (official agy CLI + local DB + snapshots)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .antigravity_local_db import read_local_antigravity_usage_events
from .atomic_io import atomic_write_json

GROUP_ORDER = {"gemini": 0, "claude": 1, "argon": 2}
MAX_CURVE_POINTS = 20
AGY_CLI_SYNTHETIC_EMAIL = "local@antigravity"
AGY_CLI_TTL_SECONDS = 180.0
MAX_CLI_CURVE_POINTS = 24

DEFAULT_AGY_PRICING: dict[str, dict[str, float]] = {
    "gemini-4-carbon": {"input": 4.0, "cache": 0.2, "output": 20.0},
    "gemini-4-argon": {"input": 4.0, "cache": 0.2, "output": 20.0},
    "gemini-4-neon": {"input": 3.0, "cache": 0.15, "output": 15.0},
    "gemini-4-hydrogen": {"input": 1.5, "cache": 0.075, "output": 7.5},
    "gemini-3.8-flash": {"input": 0.75, "cache": 0.075, "output": 3.75},
    "gemini-3.7-flash": {"input": 0.75, "cache": 0.075, "output": 3.75},
    "gemini-3.6-flash": {"input": 0.75, "cache": 0.075, "output": 3.75},
    "gemini-3.5-flash": {"input": 0.75, "cache": 0.075, "output": 3.75},
    "gemini-3.1-pro": {"input": 2.0, "cache": 0.2, "output": 12.0},
    "gpt-oss-120b": {"input": 0.15, "cache": 0.075, "output": 0.6},
    "claude-opus-5-5": {"input": 4.0, "cache": 0.2, "output": 20.0},
    "claude-sonnet-5-5": {"input": 2.0, "cache": 0.1, "output": 10.0},
    "claude-haiku-5-5": {"input": 0.1, "cache": 0.01, "output": 0.5},
    "claude-opus-5": {"input": 5.0, "cache": 0.5, "output": 25.0},
    "claude-sonnet-5": {"input": 2.0, "cache": 0.2, "output": 10.0},
    "claude-opus-4-8": {"input": 5.0, "cache": 0.5, "output": 25.0},
    "claude-opus-4-7": {"input": 5.0, "cache": 0.5, "output": 25.0},
    "claude-opus-4-6": {"input": 5.0, "cache": 0.5, "output": 25.0},
    "claude-sonnet-4-6": {"input": 3.0, "cache": 0.3, "output": 15.0},
    "claude-haiku-4-5": {"input": 1.0, "cache": 0.05, "output": 5.0},
    "claude-opus-4-5": {"input": 5.5, "cache": 0.55, "output": 27.5},
    "claude-sonnet-4-5": {"input": 3.3, "cache": 0.33, "output": 16.5},
}

_USAGE_NORMALIZED_CACHE: dict[tuple[str, int, int, tuple[Any, ...]], list[dict[str, Any]]] = {}
_MIRROR_STAMP_CACHE: dict[str, tuple[int, int]] = {}
_MIRROR_FILENAMES = (
    "quota-snapshots.json",
    "quota-samples.json",
    "account-timeline.json",
    "fx-rate.json",
    "pricing.json",
)
_AGY_CLI_LOCK = threading.Lock()
_AGY_CLI_BG_INFLIGHT = False
_AGY_CLI_MEM_SNAPSHOT: dict[str, Any] | None = None


def resolve_agy_exe() -> Path | None:
    """Locate the official local Antigravity CLI executable (agy / agy.exe)."""
    override = os.environ.get("AG_ANTIGRAVITY_CLI_EXE", "").strip()
    if override.lower() in ("none", "0", "false", "disabled"):
        return None
    if override:
        p = Path(override)
        return p if p.is_file() else None

    for cmd_name in ("agy.exe", "agy") if os.name == "nt" else ("agy",):
        hit = shutil.which(cmd_name)
        if hit:
            p = Path(hit)
            if p.is_file():
                return p

    candidates: list[Path] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidates.append(Path(local_app) / "agy" / "bin" / "agy.exe")
        candidates.append(Path.home() / ".gemini" / "antigravity" / "bin" / "agy.exe")
    else:
        candidates.append(Path.home() / ".local" / "bin" / "agy")
        candidates.append(Path.home() / ".gemini" / "antigravity" / "bin" / "agy")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _parse_iso_to_epoch_ms(raw: Any) -> int | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return int(raw * 1000) if raw < 10_000_000_000 else int(raw)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ms = int(dt.timestamp() * 1000.0)
        return ms if ms > 0 else None
    except ValueError:
        return None


def _parse_agy_cli_usage_output(stdout_text: str) -> list[dict[str, Any]] | None:
    """Parse JSON stdout from official `agy usage --json` into normalized group dicts."""
    if not isinstance(stdout_text, str) or not stdout_text.strip():
        return None
    brace_idx = stdout_text.find("{")
    if brace_idx < 0:
        return None
    try:
        payload = json.loads(stdout_text[brace_idx:])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None

    cmd_data = ((payload.get("command") or {}).get("data") or {}) if isinstance(payload.get("command"), dict) else {}
    raw_groups = cmd_data.get("groups") if isinstance(cmd_data, dict) else None
    if not isinstance(raw_groups, list):
        raw_groups = payload.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        return None

    out_groups: list[dict[str, Any]] = []
    for grp in raw_groups:
        if not isinstance(grp, dict):
            continue
        display_name = str(grp.get("name") or grp.get("displayName") or "").strip()
        raw_buckets = grp.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        buckets: list[dict[str, Any]] = []
        for b in raw_buckets:
            if not isinstance(b, dict) or b.get("disabled") is True:
                continue
            bid = str(b.get("id") or b.get("bucketId") or "").strip()
            raw_frac = b.get("remaining_fraction") if "remaining_fraction" in b else b.get("remainingFraction")
            frac = _clamp_fraction(raw_frac)
            if not bid or frac is None:
                continue
            reset_ms = (
                _parse_iso_to_epoch_ms(b.get("reset_time"))
                if "reset_time" in b
                else _parse_iso_to_epoch_ms(b.get("resetTimeMs"))
            )
            if frac >= 1.0 and not b.get("reset_time") and not b.get("description"):
                reset_ms = None
            win_raw = str(b.get("window") or "").strip().lower()
            win = "weekly" if (win_raw == "weekly" or "weekly" in bid.lower()) else "5h"
            buckets.append({
                "bucketId": bid,
                "window": win,
                "remainingFraction": round(frac, 4),
                "resetTimeMs": reset_ms,
            })
        if buckets:
            out_groups.append({"displayName": display_name, "buckets": buckets})
    return out_groups or None


def _run_agy_cli_usage_json(agy_exe: Path, timeout_s: float = 15.0) -> list[dict[str, Any]] | None:
    """Invoke official `agy usage --json` without console flash and parse quota groups."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [str(agy_exe), "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return _parse_agy_cli_usage_output(proc.stdout)


def _update_cli_curves(
    existing_curves: dict[str, Any] | None,
    groups: list[dict[str, Any]],
    obs_ms: int,
) -> dict[str, list[dict[str, Any]]]:
    cutoff_ms = obs_ms - 10 * 86_400_000
    clean: dict[str, list[dict[str, Any]]] = {}
    if isinstance(existing_curves, dict):
        for k, raw_pts in existing_curves.items():
            if not isinstance(k, str) or not isinstance(raw_pts, list):
                continue
            pts: list[dict[str, Any]] = []
            for pt in raw_pts:
                if not isinstance(pt, dict):
                    continue
                at_ms = pt.get("atMs")
                frac = _clamp_fraction(pt.get("fraction"))
                if isinstance(at_ms, (int, float)) and not isinstance(at_ms, bool) and at_ms >= cutoff_ms and frac is not None:
                    pts.append({"atMs": int(at_ms), "fraction": round(frac, 4)})
            if pts:
                clean[k] = pts[-MAX_CLI_CURVE_POINTS:]

    for grp in groups:
        for b in grp.get("buckets") or []:
            bid = str(b.get("bucketId") or "")
            frac = _clamp_fraction(b.get("remainingFraction"))
            if not bid or frac is None:
                continue
            key = f"{bid}::{b.get('resetTimeMs') or 0}"
            pts = list(clean.get(key, []))
            pt_obj = {"atMs": obs_ms, "fraction": round(frac, 4)}
            if not pts:
                pts = [pt_obj]
            elif obs_ms > pts[-1]["atMs"]:
                if abs(pts[-1]["fraction"] - pt_obj["fraction"]) >= 0.001 or (obs_ms - pts[-1]["atMs"]) >= 600_000:
                    pts.append(pt_obj)
                elif len(pts) >= 2 and abs(pts[-2]["fraction"] - pts[-1]["fraction"]) < 0.001:
                    pts[-1] = pt_obj
                else:
                    pts.append(pt_obj)
            if len(pts) > MAX_CLI_CURVE_POINTS:
                pts = [pts[0], *pts[-(MAX_CLI_CURVE_POINTS - 1) :]]
            clean[key] = pts
    return clean


def _fetch_or_load_agy_cli_snapshot(
    cache_dir: Path | None,
    now_s: float,
    *,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    """Return fresh or cached `agy usage --json` snapshot with non-blocking background refresh."""
    global _AGY_CLI_BG_INFLIGHT, _AGY_CLI_MEM_SNAPSHOT

    disk_path = (cache_dir / "agy-cli-quota.json") if cache_dir is not None else None
    cached: dict[str, Any] | None = None
    if disk_path is not None and disk_path.is_file():
        raw_disk = _read_json_safe(disk_path)
        if isinstance(raw_disk, dict):
            cached = raw_disk
    if cached is None and _AGY_CLI_MEM_SNAPSHOT is not None:
        cached = _AGY_CLI_MEM_SNAPSHOT

    has_cached = (
        isinstance(cached, dict)
        and isinstance(cached.get("groups"), list)
        and bool(cached.get("groups"))
        and isinstance(cached.get("observedAt"), (int, float))
    )
    now_ms = now_s * 1000.0
    age_s = ((now_ms - float(cached["observedAt"])) / 1000.0) if has_cached else 1e9  # type: ignore[index]
    any_expired = False
    if has_cached:
        for grp in cached["groups"]:  # type: ignore[index]
            for b in (grp.get("buckets") or []) if isinstance(grp, dict) else []:
                rst = b.get("resetTimeMs") if isinstance(b, dict) else None
                rem_f = b.get("remainingFraction") if isinstance(b, dict) else None
                if isinstance(rst, (int, float)) and now_ms >= float(rst) and isinstance(rem_f, (int, float)) and rem_f < 1.0:
                    any_expired = True
                    break

    needs_refresh = (not has_cached) or force_refresh or (age_s > AGY_CLI_TTL_SECONDS) or (any_expired and age_s > 30.0)
    if not needs_refresh:
        return cached

    agy_exe = resolve_agy_exe()
    if agy_exe is None:
        return cached if has_cached else None

    def _perform_fetch(prev_snap: dict[str, Any] | None) -> dict[str, Any] | None:
        global _AGY_CLI_MEM_SNAPSHOT
        groups = _run_agy_cli_usage_json(agy_exe)
        if not groups:
            return None
        obs_ms = int(time.time() * 1000.0)
        curves = _update_cli_curves(prev_snap.get("curves") if isinstance(prev_snap, dict) else None, groups, obs_ms)
        next_snap = {"observedAt": obs_ms, "groups": groups, "curves": curves}
        _AGY_CLI_MEM_SNAPSHOT = next_snap
        if disk_path is not None:
            try:
                atomic_write_json(disk_path, next_snap, indent=None)
            except OSError:
                pass
        return next_snap

    if (not has_cached) or force_refresh:
        with _AGY_CLI_LOCK:
            if not force_refresh and disk_path is not None and disk_path.is_file():
                recheck = _read_json_safe(disk_path)
                if isinstance(recheck, dict) and isinstance(recheck.get("observedAt"), (int, float)):
                    if (time.time() * 1000.0 - float(recheck["observedAt"])) / 1000.0 <= AGY_CLI_TTL_SECONDS:
                        return recheck
            fresh = _perform_fetch(cached)
            return fresh or (cached if has_cached else None)

    with _AGY_CLI_LOCK:
        if not _AGY_CLI_BG_INFLIGHT:
            _AGY_CLI_BG_INFLIGHT = True

            def _bg_worker() -> None:
                global _AGY_CLI_BG_INFLIGHT
                try:
                    _perform_fetch(cached)
                finally:
                    with _AGY_CLI_LOCK:
                        _AGY_CLI_BG_INFLIGHT = False

            threading.Thread(target=_bg_worker, name="cb-agy-cli-quota", daemon=True).start()

    return cached


def _data_dir() -> Path:
    override = os.environ.get("AG_POWERTOOLS_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".gemini" / "antigravity" / "plugin_data" / "agy-powertools"


def _clamp_fraction(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if f != f:  # NaN
        return None
    return max(0.0, min(1.0, f))


def _extract_plan_label(snap: dict[str, Any]) -> str | None:
    """Passively extract an optional non-secret plan/tier name from a snapshot entry."""
    for key in ("planName", "plan_name", "plan", "tierName", "tier_name", "subscriptionTier", "tier", "userTier"):
        val = snap.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            sub = val.get("name") or val.get("label") or val.get("displayName")
            if isinstance(sub, str) and sub.strip():
                return sub.strip()
    return None


def _infer_plan_from_groups(parsed_groups: list[dict[str, Any]]) -> str | None:
    """Infer Google AI subscription tier passively from weekly quota token/USD capacity."""
    max_est_tokens = 0.0
    max_est_usd = 0.0
    for grp in parsed_groups:
        sec = grp.get("secondary")
        if not isinstance(sec, dict):
            continue
        cal = sec.get("calibration")
        est_tokens: float | None = None
        if isinstance(cal, dict):
            raw_tok = cal.get("estimate_tokens")
            if isinstance(raw_tok, (int, float)) and not isinstance(raw_tok, bool) and raw_tok > 0:
                est_tokens = float(raw_tok)
            raw_usd = cal.get("estimate_usd")
            if isinstance(raw_usd, (int, float)) and not isinstance(raw_usd, bool) and raw_usd > 0:
                max_est_usd = max(max_est_usd, float(raw_usd))
        if est_tokens is None:
            used_pct = sec.get("used_percent")
            obs_tok = sec.get("observed_tokens")
            if (
                isinstance(used_pct, (int, float))
                and not isinstance(used_pct, bool)
                and used_pct >= 5.0
                and isinstance(obs_tok, (int, float))
                and not isinstance(obs_tok, bool)
                and obs_tok > 0
            ):
                est_tokens = float(obs_tok) / (float(used_pct) / 100.0)
        if est_tokens is not None:
            max_est_tokens = max(max_est_tokens, est_tokens)

    if max_est_tokens >= 300_000_000 or max_est_usd >= 250.0:
        return "Google AI Ultra"
    if max_est_tokens >= 60_000_000 or max_est_usd >= 50.0:
        return "Google AI Pro"
    return None


def _iso_from_ms(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc).isoformat()


def _group_meta(display_name: str, bucket_ids: list[str], index: int) -> tuple[str, str]:
    combined = f"{display_name} {' '.join(bucket_ids)}".lower()
    if "argon" in combined:
        return "argon", "Argon"
    if any(tok in combined for tok in ("claude", "gpt", "openai")) or re.search(r"\b3p\b", combined):
        return "claude", "Claude / GPT"
    if "gemini" in combined:
        return "gemini", "Gemini"
    slug = re.sub(r"[^a-z0-9]+", "-", display_name.lower()).strip("-")
    label = display_name.strip() or f"Pool {index + 1}"
    return (slug or f"group-{index}"), label


def _read_json_safe(path: Path) -> Any:
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError):
        return None


def read_cached_fx_rate(data_dir: Path | None = None) -> dict[str, Any] | None:
    """Passively read cached USD->CNY rate from agy-powertools fx-rate.json without network."""
    root = data_dir or _data_dir()
    if not root.exists() or not root.is_dir():
        return None
    raw = _read_json_safe(root / "fx-rate.json")
    if not isinstance(raw, dict):
        return None

    rate: float | None = None
    for key in ("usdToCny", "usd_to_cny", "rate", "cny", "CNY"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val == val and 1.0 < float(val) < 100.0:
            rate = float(val)
            break
    if rate is None and isinstance(raw.get("rates"), dict):
        val = raw["rates"].get("CNY") or raw["rates"].get("cny")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val == val and 1.0 < float(val) < 100.0:
            rate = float(val)
    if rate is None:
        return None

    updated_raw = raw.get("updatedAt") or raw.get("updated_at") or raw.get("fetchedAt") or raw.get("timestamp")
    updated_at: str | None = None
    if isinstance(updated_raw, (int, float)) and not isinstance(updated_raw, bool) and updated_raw > 0:
        ms = int(updated_raw * 1000) if updated_raw < 10_000_000_000 else int(updated_raw)
        updated_at = _iso_from_ms(ms)
    elif isinstance(updated_raw, str) and updated_raw.strip():
        updated_at = updated_raw.strip()

    return {
        "usd_to_cny": round(rate, 4),
        "updated_at": updated_at,
        "source": str(raw.get("source") or "agy-powertools/fx-rate.json"),
    }


def _cp_fraction(cp: dict[str, Any]) -> float | None:
    frac = _clamp_fraction(cp.get("fraction") if "fraction" in cp else cp.get("remainingFraction"))
    if frac is not None:
        return frac
    pct = cp.get("remainingPercent")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool) and pct == pct:
        return max(0.0, min(1.0, float(pct) / 100.0))
    return None


def calibrate_bucket_capacity(
    sample: dict[str, Any] | None,
    remaining_pct: float,
    *,
    min_drop_pct: float = 4.0,
) -> dict[str, Any] | None:
    """Estimate full 100%-bucket token/USD capacity from clean observation segments."""
    if not isinstance(sample, dict):
        return None
    checkpoints = sample.get("checkpoints")
    if not isinstance(checkpoints, list) or not checkpoints:
        return None

    valid_cps = [cp for cp in checkpoints if isinstance(cp, dict)]
    if not valid_cps:
        return None

    clean_drop_pct = 0.0
    clean_tokens = 0
    clean_cost = 0.0
    external_drops = 0

    cps_with_frac = [cp for cp in valid_cps if _cp_fraction(cp) is not None]
    if len(cps_with_frac) >= 2:
        for prev, curr in zip(cps_with_frac, cps_with_frac[1:]):
            f_prev = _cp_fraction(prev)
            f_curr = _cp_fraction(curr)
            assert f_prev is not None and f_curr is not None
            # Quota reset between checkpoints breaks continuity
            if f_curr > f_prev + 0.05:
                continue
            drop_pct = max(0.0, (f_prev - f_curr) * 100.0)
            prev_tok = int(prev.get("observedTokens") or 0) if isinstance(prev.get("observedTokens"), (int, float)) else 0
            curr_tok = int(curr.get("observedTokens") or 0) if isinstance(curr.get("observedTokens"), (int, float)) else 0
            prev_cost = float(prev.get("observedCost") or 0.0) if isinstance(prev.get("observedCost"), (int, float)) else 0.0
            curr_cost = float(curr.get("observedCost") or 0.0) if isinstance(curr.get("observedCost"), (int, float)) else 0.0
            prev_req = int(prev.get("observedRequests") or 0) if isinstance(prev.get("observedRequests"), (int, float)) else 0
            curr_req = int(curr.get("observedRequests") or 0) if isinstance(curr.get("observedRequests"), (int, float)) else 0

            dtok = max(0, curr_tok - prev_tok)
            dcost = max(0.0, curr_cost - prev_cost)
            dreq = max(0, curr_req - prev_req)
            flagged_ext = bool(curr.get("externalDrop") or curr.get("isGap") or curr.get("dirty"))
            unexplained_drop = drop_pct > 1.5 and dtok == 0 and dcost == 0.0 and dreq == 0
            if flagged_ext or unexplained_drop:
                external_drops += 1
                continue
            if drop_pct > 0 and (dtok > 0 or dcost > 0.0):
                clean_drop_pct += drop_pct
                clean_tokens += dtok
                clean_cost += dcost
    else:
        last_cp = valid_cps[-1]
        external_drops = int(last_cp.get("externalDrops") or 0) if isinstance(last_cp.get("externalDrops"), (int, float)) else 0
        obs_tok = last_cp.get("observedTokens")
        obs_cost = last_cp.get("observedCost")
        used_pct = max(0.0, min(100.0, 100.0 - float(remaining_pct)))
        if isinstance(obs_tok, (int, float)) and not isinstance(obs_tok, bool) and obs_tok > 0:
            clean_tokens = int(obs_tok)
        if isinstance(obs_cost, (int, float)) and not isinstance(obs_cost, bool) and obs_cost > 0:
            clean_cost = float(obs_cost)
        if clean_tokens > 0 or clean_cost > 0.0:
            clean_drop_pct = used_pct

    if clean_drop_pct < min_drop_pct or (clean_tokens <= 0 and clean_cost <= 0.0):
        return None

    scale = 100.0 / clean_drop_pct
    est_tokens = round(clean_tokens * scale) if clean_tokens > 0 else None
    est_usd = round(clean_cost * scale, 2) if clean_cost > 0.0 else None
    rem_frac = max(0.0, min(1.0, float(remaining_pct) / 100.0))
    rem_tokens = round(est_tokens * rem_frac) if est_tokens is not None else None
    rem_usd = round(est_usd * rem_frac, 2) if est_usd is not None else None

    if clean_drop_pct >= 20.0 and external_drops == 0:
        confidence = "high"
    elif clean_drop_pct >= 8.0 and external_drops <= 1:
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "estimate_tokens": est_tokens,
        "estimate_usd": est_usd,
        "remaining_tokens": rem_tokens,
        "remaining_usd": rem_usd,
        "confidence": confidence,
        "clean_drop_pct": round(clean_drop_pct, 1),
        "external_drops": external_drops,
    }


def compute_burst_burn_meta(
    used_points: list[tuple[float, float]],
    remaining_pct: float,
    resets_at_epoch: float | None,
    now_epoch: float,
    *,
    window_seconds: int = 18000,
) -> dict[str, Any]:
    """Compute recent burst burn velocity (% per hour) and exhaustion ETA from chronological points."""
    cleaned: list[tuple[float, float]] = []
    for ts, used in used_points:
        if (
            isinstance(ts, (int, float))
            and isinstance(used, (int, float))
            and not isinstance(ts, bool)
            and not isinstance(used, bool)
            and ts == ts
            and used == used
        ):
            cleaned.append((float(ts), max(0.0, min(100.0, float(used)))))

    cleaned.sort(key=lambda item: item[0])
    # Strip points from prior reset cycles (walk backwards until used drops significantly)
    cycle_tail: list[tuple[float, float]] = []
    for pt in reversed(cleaned):
        if cycle_tail and pt[1] > cycle_tail[-1][1] + 2.0:
            break
        cycle_tail.append(pt)
    cycle_tail.reverse()

    if len(cycle_tail) < 2:
        return {
            "burn_pct_per_hour": None,
            "eta_seconds": None,
            "will_last_until_reset": None,
            "sample_span_seconds": 0.0,
        }

    # Prefer recent burst horizon (up to 2h for 5h window, up to 12h for weekly), else full cycle tail
    latest_ts, latest_used = cycle_tail[-1]
    horizon_s = 12 * 3600 if window_seconds >= 86400 else 2 * 3600
    recent = [pt for pt in cycle_tail if latest_ts - pt[0] <= horizon_s]
    anchor_pts = recent if len(recent) >= 2 and (recent[-1][0] - recent[0][0]) >= 15.0 else cycle_tail

    start_ts, start_used = anchor_pts[0]
    span_s = max(0.0, latest_ts - start_ts)
    if span_s < 15.0:
        return {
            "burn_pct_per_hour": None,
            "eta_seconds": None,
            "will_last_until_reset": None,
            "sample_span_seconds": round(span_s, 1),
        }

    delta_used = max(0.0, latest_used - start_used)
    burn_rate = round(delta_used / (span_s / 3600.0), 2)
    time_to_reset = max(0.0, resets_at_epoch - now_epoch) if resets_at_epoch is not None else None

    if remaining_pct <= 0.0:
        eta_seconds: int | None = 0
        will_last: bool | None = False if time_to_reset is not None else None
    elif burn_rate <= 0.01:
        eta_seconds = None
        will_last = True if time_to_reset is not None else None
    else:
        eta_raw = (remaining_pct / burn_rate) * 3600.0
        eta_seconds = int(min(365 * 86400, round(eta_raw)))
        will_last = (eta_seconds >= time_to_reset) if time_to_reset is not None else None

    return {
        "burn_pct_per_hour": burn_rate,
        "eta_seconds": eta_seconds,
        "will_last_until_reset": will_last,
        "sample_span_seconds": round(span_s, 1),
    }


def _select_sample(
    candidates: list[dict[str, Any]],
    reset_ms: int | None,
) -> dict[str, Any] | None:
    if not candidates:
        return None
    if reset_ms is not None:
        matched = [
            c for c in candidates
            if isinstance(c.get("resetTimeMs"), (int, float))
            and abs(float(c["resetTimeMs"]) - reset_ms) <= 60_000
        ]
        if matched:
            return max(matched, key=lambda c: int(c.get("lastAt") or 0))
    active = [c for c in candidates if c.get("active") is True]
    pool = active or candidates
    return max(pool, key=lambda c: int(c.get("lastAt") or 0))


def _normalize_bucket(
    raw: dict[str, Any],
    observed_at_ms: int,
    now_epoch: float,
    samples_by_id: dict[str, list[dict[str, Any]]],
    email: str,
) -> dict[str, Any] | None:
    bucket_id = str(raw.get("bucketId") or "").strip()
    if not bucket_id or raw.get("disabled") is True:
        return None

    frac = _clamp_fraction(raw.get("remainingFraction"))
    if frac is not None:
        remaining_pct = round(frac * 100.0, 1)
    elif isinstance(raw.get("remainingPercent"), (int, float)) and not isinstance(raw.get("remainingPercent"), bool):
        remaining_pct = round(max(0.0, min(100.0, float(raw["remainingPercent"]))), 1)
    else:
        return None

    used_pct = round(max(0.0, min(100.0, 100.0 - remaining_pct)), 1)
    win = "weekly" if raw.get("window") == "weekly" or "weekly" in bucket_id.lower() else "5h"
    window_minutes = 10080 if win == "weekly" else 300

    raw_reset = raw.get("resetTimeMs")
    if isinstance(raw_reset, bool) or not isinstance(raw_reset, (int, float)) or raw_reset <= 0:
        reset_ms: int | None = None
    else:
        reset_ms = int(raw_reset)
    resets_at = round(reset_ms / 1000.0, 3) if reset_ms is not None else None
    is_stale = bool(
        resets_at is not None
        and resets_at <= now_epoch
        and (observed_at_ms / 1000.0) < resets_at
    )

    sample = _select_sample(samples_by_id.get(f"{email}::{bucket_id}".lower(), []), reset_ms)
    curve: list[list[float]] = []
    observed_requests: int | None = None
    observed_tokens: int | None = None
    observed_cost: float | None = None

    if sample:
        raw_curve = sample.get("curve") if isinstance(sample.get("curve"), list) else []
        for pt in raw_curve[-MAX_CURVE_POINTS:]:
            if not isinstance(pt, dict):
                continue
            pt_ms = pt.get("atMs")
            pt_frac = _clamp_fraction(pt.get("fraction"))
            if isinstance(pt_ms, (int, float)) and not isinstance(pt_ms, bool) and pt_frac is not None:
                curve.append([int(pt_ms), round(pt_frac * 100.0, 1)])
        checkpoints = sample.get("checkpoints") if isinstance(sample.get("checkpoints"), list) else []
        if checkpoints and isinstance(checkpoints[-1], dict):
            cp = checkpoints[-1]
            if isinstance(cp.get("observedRequests"), (int, float)) and not isinstance(cp.get("observedRequests"), bool):
                observed_requests = max(0, int(cp["observedRequests"]))
            if isinstance(cp.get("observedTokens"), (int, float)) and not isinstance(cp.get("observedTokens"), bool):
                observed_tokens = max(0, int(cp["observedTokens"]))
            if isinstance(cp.get("observedCost"), (int, float)) and not isinstance(cp.get("observedCost"), bool):
                observed_cost = round(max(0.0, float(cp["observedCost"])), 2)

    calibration = calibrate_bucket_capacity(sample, remaining_pct)
    used_pts = [
        (float(pt[0]) / 1000.0, round(max(0.0, min(100.0, 100.0 - float(pt[1]))), 2))
        for pt in curve
        if len(pt) == 2
    ]
    if not used_pts and observed_at_ms > 0:
        used_pts = [(observed_at_ms / 1000.0, used_pct)]
    burn_meta = compute_burst_burn_meta(
        used_pts,
        remaining_pct,
        resets_at,
        now_epoch,
        window_seconds=window_minutes * 60,
    )

    return {
        "bucket_id": bucket_id,
        "window": win,
        "window_minutes": window_minutes,
        "remaining_percent": remaining_pct,
        "used_percent": used_pct,
        "resets_at": resets_at,
        "is_stale": is_stale,
        "curve": curve,
        "observed_requests": observed_requests,
        "observed_tokens": observed_tokens,
        "observed_cost": observed_cost,
        "calibration": calibration,
        "burn_pct_per_hour": burn_meta["burn_pct_per_hour"],
        "eta_seconds": burn_meta["eta_seconds"],
        "will_last_until_reset": burn_meta["will_last_until_reset"],
    }


def _mirror_agy_files(src_dir: Path, mirror_dir: Path) -> None:
    """Safely mirror passive non-secret snapshot/pricing JSON files to Codex Bridge's own dir."""
    for fname in _MIRROR_FILENAMES:
        src = src_dir / fname
        dst = mirror_dir / fname
        try:
            if not src.is_file():
                continue
            st = src.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            key = str(src)
            if _MIRROR_STAMP_CACHE.get(key) == stamp and dst.is_file():
                continue
            payload = _read_json_safe(src)
            if payload is None:
                continue
            atomic_write_json(dst, payload, indent=None)
            _MIRROR_STAMP_CACHE[key] = stamp
        except OSError:
            continue


def _parse_quota_snapshot_dir(
    root: Path | None,
    now_s: float,
    *,
    source: str,
    snapshots_raw: dict[str, Any],
    fx_cache: dict[str, Any] | None,
    preloaded_samples: list[dict[str, Any]] | None = None,
    source_file: str = "quota-snapshots.json",
) -> dict[str, Any]:
    samples_raw = preloaded_samples if preloaded_samples is not None else (_read_json_safe(root / "quota-samples.json") if root is not None else None)
    samples_by_id: dict[str, list[dict[str, Any]]] = {}
    if isinstance(samples_raw, list):
        for entry in samples_raw:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("id") or "").strip().lower()
            if sid:
                samples_by_id.setdefault(sid, []).append(entry)

    timeline_raw = _read_json_safe(root / "account-timeline.json") if root is not None else None
    timeline_emails: list[str] = []
    if isinstance(timeline_raw, list):
        for item in timeline_raw:
            if isinstance(item, dict):
                em = str(item.get("email") or "").strip().lower()
                if em:
                    timeline_emails.append(em)

    accounts: list[dict[str, Any]] = []
    for raw_key, snap in snapshots_raw.items():
        if not isinstance(snap, dict):
            continue
        email = str(snap.get("email") or raw_key or "").strip().lower()
        obs_raw = snap.get("observedAt")
        if not email or isinstance(obs_raw, bool) or not isinstance(obs_raw, (int, float)) or obs_raw <= 0:
            continue
        observed_at_ms = int(obs_raw)
        raw_groups = snap.get("groups")
        if not isinstance(raw_groups, list):
            continue

        parsed_groups: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for idx, grp in enumerate(raw_groups):
            if not isinstance(grp, dict):
                continue
            display_name = str(grp.get("displayName") or "").strip()
            raw_buckets = grp.get("buckets") if isinstance(grp.get("buckets"), list) else []
            bucket_ids = [str(b.get("bucketId") or "") for b in raw_buckets if isinstance(b, dict)]
            base_key, short_name = _group_meta(display_name, bucket_ids, idx)
            key = base_key
            if key in seen_keys:
                key = f"{base_key}-{idx}"
            seen_keys.add(key)

            primary: dict[str, Any] | None = None
            secondary: dict[str, Any] | None = None
            for b_raw in raw_buckets:
                if not isinstance(b_raw, dict):
                    continue
                norm = _normalize_bucket(b_raw, observed_at_ms, now_s, samples_by_id, email)
                if norm is None:
                    continue
                if norm["window"] == "weekly" and secondary is None:
                    secondary = norm
                elif norm["window"] == "5h" and primary is None:
                    primary = norm

            if primary is None and secondary is None:
                continue

            parsed_groups.append({
                "key": key,
                "display_name": display_name or short_name,
                "short_name": short_name,
                "primary": primary,
                "secondary": secondary,
            })

        if not parsed_groups:
            continue

        parsed_groups.sort(key=lambda g: (GROUP_ORDER.get(g["key"], 99), g["display_name"]))
        explicit_plan = _extract_plan_label(snap)
        inferred_plan = None if explicit_plan else _infer_plan_from_groups(parsed_groups)
        accounts.append({
            "email": email,
            "observed_at": _iso_from_ms(observed_at_ms),
            "observed_at_ms": observed_at_ms,
            "plan_label": explicit_plan or inferred_plan,
            "plan_source": "snapshot" if explicit_plan else ("inferred" if inferred_plan else None),
            "groups": parsed_groups,
        })

    if not accounts:
        return {
            "available": False,
            "source": source,
            "reason": "Antigravity 额度快照中没有有效的分组数据",
            "accounts": [],
            "groups": [],
        }

    by_email = {acc["email"]: acc for acc in accounts}
    active_email = ""
    for candidate in reversed(timeline_emails):
        if candidate in by_email:
            active_email = candidate
            break
    if not active_email:
        active_email = max(accounts, key=lambda a: a["observed_at_ms"])["email"]

    accounts.sort(key=lambda a: (0 if a["email"] == active_email else 1, -a["observed_at_ms"]))
    active_acc = by_email[active_email]

    return {
        "available": True,
        "optional_missing": False,
        "source": source,
        "source_file": source_file,
        "observed_at": active_acc["observed_at"],
        "observed_at_ms": active_acc["observed_at_ms"],
        "active_email": active_email,
        "accounts": accounts,
        "groups": active_acc["groups"],
        "fx_cache": fx_cache,
    }


def _build_cli_quota_snapshot(
    cli_data: dict[str, Any],
    now_s: float,
    fx_cache: dict[str, Any] | None,
) -> dict[str, Any]:
    obs_ms = int(cli_data["observedAt"])
    groups = cli_data["groups"]
    curves_map = cli_data.get("curves") if isinstance(cli_data.get("curves"), dict) else {}
    synthetic_samples: list[dict[str, Any]] = []
    for key, pts in curves_map.items():
        if not isinstance(key, str) or "::" not in key or not isinstance(pts, list):
            continue
        bid, rst_str = key.split("::", 1)
        try:
            rst_ms = int(rst_str)
        except ValueError:
            rst_ms = 0
        synthetic_samples.append({
            "id": f"{AGY_CLI_SYNTHETIC_EMAIL}::{bid}",
            "resetTimeMs": rst_ms if rst_ms > 0 else None,
            "active": True,
            "lastAt": obs_ms,
            "curve": pts,
        })

    parsed = _parse_quota_snapshot_dir(
        None,
        now_s,
        source="agy-cli",
        snapshots_raw={
            AGY_CLI_SYNTHETIC_EMAIL: {
                "email": AGY_CLI_SYNTHETIC_EMAIL,
                "observedAt": obs_ms,
                "groups": groups,
            }
        },
        fx_cache=fx_cache,
        preloaded_samples=synthetic_samples,
        source_file="agy usage --json",
    )
    if parsed.get("available"):
        parsed["from_mirror"] = False
    return parsed


def enrich_antigravity_snapshot_with_local_db(
    agy_snap: dict[str, Any],
    *,
    now_epoch: float | None = None,
    conversations_dirs: list[Path] | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Enrich live Antigravity quota buckets with local SQLite observed requests/tokens, burn curves & tier."""
    if not isinstance(agy_snap, dict) or not agy_snap.get("available"):
        return agy_snap

    raw_events = read_local_antigravity_usage_events(
        conversations_dirs=conversations_dirs,
        cache_dir=cache_dir,
    )
    if not raw_events:
        return agy_snap

    rates, _, _, _ = _load_agy_pricing(_data_dir())
    entries = _normalize_usage_items(raw_events, rates)
    if not entries:
        return agy_snap

    now_s = float(now_epoch) if now_epoch is not None else time.time()
    now_ms = now_s * 1000.0
    obs_ms = float(agy_snap.get("observed_at_ms") or now_ms)

    for acc in agy_snap.get("accounts") or []:
        if not isinstance(acc, dict):
            continue
        acc_obs_ms = float(acc.get("observed_at_ms") or obs_ms)
        for grp in acc.get("groups") or []:
            if not isinstance(grp, dict):
                continue
            gkey = str(grp.get("key") or "")
            p_entries = [e for e in entries if e["pool_key"] == gkey]
            for slot_name, span_s in (("primary", 5 * 3600.0), ("secondary", 7 * 86400.0)):
                b = grp.get(slot_name)
                if not isinstance(b, dict):
                    continue
                rst = b.get("resets_at")
                if isinstance(rst, (int, float)) and not b.get("is_stale"):
                    win_start_ms = (float(rst) - span_s) * 1000.0
                    win_end_ms = min(float(rst) * 1000.0, now_ms + 60_000.0)
                else:
                    win_start_ms = (now_s - span_s) * 1000.0
                    win_end_ms = now_ms + 60_000.0

                win_entries = sorted(
                    (e for e in p_entries if win_start_ms <= e["ts_ms"] <= win_end_ms),
                    key=lambda x: x["ts_ms"],
                )
                req_cnt = len(win_entries)
                tok_sum = sum(e["total_tok"] for e in win_entries)
                cost_sum = round(sum(e["cost"] for e in win_entries), 4)

                if b.get("observed_requests") is None and req_cnt > 0:
                    b["observed_requests"] = req_cnt
                if b.get("observed_tokens") is None and tok_sum > 0:
                    b["observed_tokens"] = tok_sum
                if b.get("observed_cost") is None and cost_sum > 0:
                    b["observed_cost"] = round(cost_sum, 2)

                rem_pct = float(b.get("remaining_percent") or 0.0)
                used_pct = float(b.get("used_percent") or 0.0)
                if b.get("calibration") is None and used_pct >= 4.0 and (tok_sum > 0 or cost_sum > 0):
                    b["calibration"] = calibrate_bucket_capacity(
                        {
                            "checkpoints": [
                                {
                                    "observedRequests": b.get("observed_requests") or req_cnt,
                                    "observedTokens": b.get("observed_tokens") or tok_sum,
                                    "observedCost": b.get("observed_cost") or cost_sum,
                                }
                            ]
                        },
                        rem_pct,
                    )

                # Reconstruct monotonic burn curve from local DB cost timeline when < 2 points exist
                existing_curve = b.get("curve") if isinstance(b.get("curve"), list) else []
                if len(existing_curve) < 2 and used_pct >= 0.5 and len(win_entries) >= 1 and (cost_sum > 0 or tok_sum > 0):
                    total_weight = cost_sum if cost_sum > 0 else float(tok_sum)
                    n_steps = min(14, len(win_entries))
                    step_stride = max(1, len(win_entries) // n_steps)
                    reconstructed: list[list[float]] = [[int(win_start_ms), 100.0]]
                    cum_w = 0.0
                    for idx_e, ev in enumerate(win_entries):
                        cum_w += ev["cost"] if cost_sum > 0 else float(ev["total_tok"])
                        if (idx_e + 1) % step_stride == 0 or idx_e == len(win_entries) - 1:
                            frac_used = min(1.0, cum_w / total_weight) if total_weight > 0 else 1.0
                            pt_rem = round(max(rem_pct, min(100.0, 100.0 - frac_used * used_pct)), 1)
                            pt_ts = int(ev["ts_ms"])
                            if pt_ts > reconstructed[-1][0]:
                                reconstructed.append([pt_ts, pt_rem])
                    if int(acc_obs_ms) > reconstructed[-1][0]:
                        reconstructed.append([int(acc_obs_ms), round(rem_pct, 1)])
                    else:
                        reconstructed[-1][1] = round(rem_pct, 1)
                    if len(reconstructed) >= 2:
                        b["curve"] = reconstructed[-MAX_CURVE_POINTS:]
                        used_pts = [
                            (float(pt[0]) / 1000.0, round(max(0.0, min(100.0, 100.0 - float(pt[1]))), 2))
                            for pt in b["curve"]
                        ]
                        burn_meta = compute_burst_burn_meta(
                            used_pts,
                            rem_pct,
                            float(rst) if isinstance(rst, (int, float)) else None,
                            now_s,
                            window_seconds=int(span_s),
                        )
                        b["burn_pct_per_hour"] = burn_meta["burn_pct_per_hour"]
                        b["eta_seconds"] = burn_meta["eta_seconds"]
                        b["will_last_until_reset"] = burn_meta["will_last_until_reset"]

        if not acc.get("plan_label"):
            inferred = _infer_plan_from_groups(acc.get("groups") or [])
            if not inferred:
                cut_7d = (now_s - 7 * 86400.0) * 1000.0
                tok_7d = sum(e["total_tok"] for e in entries if e["ts_ms"] >= cut_7d)
                cost_7d = sum(e["cost"] for e in entries if e["ts_ms"] >= cut_7d)
                if tok_7d >= 250_000_000 or cost_7d >= 180.0:
                    inferred = "Google AI Ultra"
                elif tok_7d >= 50_000_000 or cost_7d >= 35.0:
                    inferred = "Google AI Pro"
            if inferred:
                acc["plan_label"] = inferred
                acc["plan_source"] = "inferred"

    if agy_snap.get("accounts"):
        agy_snap["groups"] = agy_snap["accounts"][0].get("groups") or []
    return agy_snap


def read_antigravity_quota_snapshot(
    data_dir: Path | None = None,
    now_epoch: float | None = None,
    mirror_dir: Path | None = None,
    *,
    allow_agy_cli: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Read Antigravity quota via official `agy usage --json` CLI or passive snapshot files."""
    root = data_dir or _data_dir()
    now_s = float(now_epoch) if now_epoch is not None else time.time()
    fx_cache = read_cached_fx_rate(data_dir=root) if (root.exists() and root.is_dir()) else None
    if fx_cache is None and mirror_dir is not None and mirror_dir.is_dir():
        fx_cache = read_cached_fx_rate(data_dir=mirror_dir)

    explicit_pt_override = bool(data_dir is not None or os.environ.get("AG_POWERTOOLS_DATA_DIR", "").strip())

    # 1. Default standalone runtime: prefer official first-party `agy usage --json`
    if allow_agy_cli and not explicit_pt_override:
        cli_data = _fetch_or_load_agy_cli_snapshot(mirror_dir, now_s, force_refresh=force_refresh)
        if cli_data is not None:
            parsed_cli = _build_cli_quota_snapshot(cli_data, now_s, fx_cache)
            if parsed_cli.get("available"):
                return parsed_cli

    # 2. Passive snapshot directory (explicit test dir or agy-powertools if present)
    if root.exists() and root.is_dir():
        snapshots_raw = _read_json_safe(root / "quota-snapshots.json")
        if isinstance(snapshots_raw, dict) and snapshots_raw:
            parsed = _parse_quota_snapshot_dir(
                root,
                now_s,
                source="agy-powertools",
                snapshots_raw=snapshots_raw,
                fx_cache=fx_cache,
            )
            if parsed.get("available"):
                if mirror_dir is not None:
                    _mirror_agy_files(root, mirror_dir)
                    parsed["from_mirror"] = False
                return parsed
            if mirror_dir is None and not allow_agy_cli:
                return parsed

    # 3. Fallback to official `agy usage --json` even if AG_POWERTOOLS_DATA_DIR was set but empty
    if allow_agy_cli and explicit_pt_override and data_dir is None:
        cli_data = _fetch_or_load_agy_cli_snapshot(mirror_dir, now_s, force_refresh=force_refresh)
        if cli_data is not None:
            parsed_cli = _build_cli_quota_snapshot(cli_data, now_s, fx_cache)
            if parsed_cli.get("available"):
                return parsed_cli

    # 4. Fallback to Codex Bridge's own mirror backup
    if mirror_dir is not None and mirror_dir.exists() and mirror_dir.is_dir():
        mirror_snapshots = _read_json_safe(mirror_dir / "quota-snapshots.json")
        if isinstance(mirror_snapshots, dict) and mirror_snapshots:
            parsed_mirror = _parse_quota_snapshot_dir(
                mirror_dir,
                now_s,
                source="codex-bridge-mirror",
                snapshots_raw=mirror_snapshots,
                fx_cache=fx_cache,
            )
            if parsed_mirror.get("available"):
                parsed_mirror["from_mirror"] = True
                parsed_mirror["mirror_note"] = (
                    "已使用 Codex Bridge 本地备份快照（外部快照源已移除，过期窗口请参考下方本地实测用量）"
                )
                return parsed_mirror

    if not root.exists() or not root.is_dir():
        out: dict[str, Any] = {
            "available": False,
            "optional_missing": True,
            "source": "agy-powertools",
            "reason": "未启用 Antigravity 额度数据源（可选数据源：未安装 agy-powertools 时不影响 Codex 功能）",
            "accounts": [],
            "groups": [],
            "fx_cache": None,
        }
        if mirror_dir is not None:
            out["from_mirror"] = False
        return out

    out = {
        "available": False,
        "optional_missing": False,
        "source": "agy-powertools",
        "reason": "本机暂无 Antigravity 额度快照（quota-snapshots.json 为空或尚未生成）",
        "accounts": [],
        "groups": [],
        "fx_cache": fx_cache,
    }
    if mirror_dir is not None:
        out["from_mirror"] = False
    return out


def _canonical_agy_model(raw_model: str, response_model: str) -> tuple[str, str]:
    """Normalize Antigravity model variants into a canonical slug and clean display name."""
    raw = str(raw_model or "").strip()
    resp = str(response_model or "").strip()
    base_display = re.sub(r"\s*\([^)]*\)\s*$", "", raw).strip() if raw else ""

    slug_src = (resp or base_display or raw or "antigravity-unknown").lower()
    slug = re.sub(r"\s+", "-", slug_src)
    slug = re.sub(r"-tiered-[a-z0-9-]+$", "", slug)
    slug = re.sub(r"-(?:xhigh|high|medium|low|thinking|fast)$", "", slug)
    slug = slug.strip("-") or "antigravity-unknown"

    if base_display:
        display_name = base_display
    else:
        parts = [p.capitalize() if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", p) else p for p in slug.split("-")]
        display_name = " ".join(parts)
    return slug, display_name


def _load_agy_pricing(root: Path) -> tuple[dict[str, dict[str, float]], str | None, str | None, tuple[Any, ...]]:
    """Load passive Antigravity model pricing rates from pricing.json merged over defaults."""
    rates = {k: dict(v) for k, v in DEFAULT_AGY_PRICING.items()}
    pricing_path = root / "pricing.json"
    sig: tuple[Any, ...] = (str(pricing_path), 0, 0)
    source: str | None = "builtin-fallback"
    checked_at: str | None = None
    try:
        if pricing_path.is_file():
            st = pricing_path.stat()
            sig = (str(pricing_path), st.st_mtime_ns, st.st_size)
            raw = _read_json_safe(pricing_path)
            if isinstance(raw, dict):
                source = str(raw.get("source") or "agy-powertools/pricing.json")
                checked_at = str(raw.get("checkedAt") or "") or None
                for entry in raw.get("rates") or []:
                    if not isinstance(entry, dict):
                        continue
                    m = str(entry.get("model") or "").strip().lower()
                    if not m:
                        continue
                    try:
                        r_in = float(entry["input"])
                        r_cache = float(entry["cache"])
                        r_out = float(entry["output"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if r_in >= 0 and r_cache >= 0 and r_out >= 0:
                        rates[m] = {"input": r_in, "cache": r_cache, "output": r_out}
    except OSError:
        pass
    return rates, source, checked_at, sig


def _lookup_agy_rate(slug: str, rates: dict[str, dict[str, float]]) -> dict[str, float]:
    """Match normalized slug to model rate table (supporting '.' / '-' equivalence)."""
    norm_slug = slug.lower()
    dash_slug = norm_slug.replace(".", "-")
    for key in sorted(rates.keys(), key=len, reverse=True):
        if key in norm_slug or key in dash_slug or key.replace(".", "-") in dash_slug:
            return rates[key]
    if "flash" in norm_slug:
        return rates.get("gemini-3.8-flash", {"input": 0.75, "cache": 0.075, "output": 3.75})
    if "opus" in norm_slug:
        return rates.get("claude-opus-4-6", {"input": 5.0, "cache": 0.5, "output": 25.0})
    if "sonnet" in norm_slug:
        return rates.get("claude-sonnet-4-6", {"input": 3.0, "cache": 0.3, "output": 15.0})
    if "haiku" in norm_slug:
        return rates.get("claude-haiku-4-5", {"input": 1.0, "cache": 0.05, "output": 5.0})
    return rates.get("gemini-4-hydrogen", {"input": 1.5, "cache": 0.075, "output": 7.5})


def _normalize_usage_items(
    raw: list[dict[str, Any]],
    rates: dict[str, dict[str, float]],
) -> list[dict[str, Any]]:
    def _nonneg_int(val: Any) -> int:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val != val:
            return 0
        return max(0, int(val))

    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ts_raw = item.get("timestampMs")
        if isinstance(ts_raw, bool) or not isinstance(ts_raw, (int, float)) or ts_raw <= 0 or ts_raw != ts_raw:
            continue
        ts_ms = float(ts_raw)
        slug, display_name = _canonical_agy_model(
            str(item.get("model") or ""),
            str(item.get("responseModel") or ""),
        )
        rate = _lookup_agy_rate(slug, rates)

        fresh_in = _nonneg_int(item.get("inputTokens"))
        cache_read = _nonneg_int(item.get("cacheReadTokens"))
        total_in = fresh_in + cache_read
        out_tok = _nonneg_int(item.get("outputTokens"))
        think_tok = _nonneg_int(item.get("thinkingTokens"))
        total_tok = total_in + out_tok

        cost_usd = (fresh_in * rate["input"] + cache_read * rate["cache"] + out_tok * rate["output"]) / 1_000_000.0
        saved_usd = (cache_read * max(0.0, rate["input"] - rate["cache"])) / 1_000_000.0

        dur_raw = item.get("durationMs")
        dur_s = (
            float(dur_raw) / 1000.0
            if isinstance(dur_raw, (int, float)) and not isinstance(dur_raw, bool) and dur_raw >= 0
            else None
        )
        tps_raw = item.get("tps")
        tps = (
            float(tps_raw)
            if isinstance(tps_raw, (int, float)) and not isinstance(tps_raw, bool) and 0 < tps_raw < 5000
            else None
        )
        status = str(item.get("status") or "success").strip().lower()
        proj = str(item.get("projectName") or "").strip() or "(未归属)"

        explicit_pool = str(item.get("poolKey") or "").strip().lower()
        if explicit_pool in ("gemini", "claude", "argon"):
            pool_key = explicit_pool
        else:
            combined_model = f"{slug} {display_name}".lower()
            if any(tok in combined_model for tok in ("claude", "gpt", "openai")):
                pool_key = "claude"
            elif "argon" in combined_model:
                pool_key = "argon"
            else:
                pool_key = "gemini"

        entries.append({
            "ts_ms": ts_ms,
            "slug": slug,
            "display_name": display_name,
            "pool_key": pool_key,
            "project": proj,
            "fresh_in": fresh_in,
            "cache_read": cache_read,
            "total_in": total_in,
            "out": out_tok,
            "think": think_tok,
            "total_tok": total_tok,
            "cost": cost_usd,
            "saved": saved_usd,
            "dur_s": dur_s,
            "tps": tps,
            "ok": status in ("success", "ok", "completed", ""),
        })
    return entries


def _load_normalized_usage_entries(
    usage_path: Path,
    rates: dict[str, dict[str, float]],
    pricing_sig: tuple[Any, ...],
) -> list[dict[str, Any]] | None:
    try:
        if not usage_path.is_file():
            return None
        st = usage_path.stat()
        cache_key = (str(usage_path), st.st_mtime_ns, st.st_size, pricing_sig)
    except OSError:
        return None

    cached = _USAGE_NORMALIZED_CACHE.get(cache_key)
    if cached is not None:
        return cached

    raw = _read_json_safe(usage_path)
    if not isinstance(raw, list):
        return None

    entries = _normalize_usage_items(raw, rates)
    if len(_USAGE_NORMALIZED_CACHE) >= 8:
        _USAGE_NORMALIZED_CACHE.clear()
    _USAGE_NORMALIZED_CACHE[cache_key] = entries
    return entries


def _pct_delta(cur: float, prev: float) -> float | None:
    if prev <= 0:
        return None if cur <= 0 else 100.0
    return round(((cur - prev) / prev) * 100.0, 1)


def _aggregate_agy_range(
    entries: list[dict[str, Any]],
    range_key: str,
    start_ms: float,
    end_ms: float,
) -> dict[str, Any]:
    sub = [e for e in entries if e["ts_ms"] >= start_ms] if range_key != "all" else entries
    n_bins = 14
    span_ms = max(3_600_000.0, end_ms - start_ms)
    req_bins = [0] * n_bins
    tok_bins = [0] * n_bins
    cost_bins = [0.0] * n_bins

    is_7d_grid = range_key in ("7d", "quota_cycle")
    today_start = datetime.fromtimestamp(end_ms / 1000.0).replace(hour=0, minute=0, second=0, microsecond=0)
    first_day_date = (today_start - timedelta(days=6)).date()
    step_day_ms = max(86_400_000.0, (end_ms - start_ms) / 30.0)
    hm_cells: dict[tuple[int, int], list[float]] = {}

    hourly = [{"hour": h, "requests": 0, "tokens": 0, "cost_usd": 0.0} for h in range(24)]
    model_agg: dict[str, dict[str, Any]] = {}
    proj_agg: dict[str, dict[str, Any]] = {}

    requests = 0
    completed = 0
    fresh_in = 0
    cached_in = 0
    total_in = 0
    out_tok = 0
    think_tok = 0
    total_tok = 0
    cost_usd = 0.0
    saved_usd = 0.0
    dur_sum = 0.0
    dur_cnt = 0
    tps_sum = 0.0
    tps_cnt = 0

    for e in sub:
        requests += 1
        if e["ok"]:
            completed += 1
        fresh_in += e["fresh_in"]
        cached_in += e["cache_read"]
        total_in += e["total_in"]
        out_tok += e["out"]
        think_tok += e["think"]
        total_tok += e["total_tok"]
        cost_usd += e["cost"]
        saved_usd += e["saved"]
        if e["dur_s"] is not None:
            dur_sum += e["dur_s"]
            dur_cnt += 1
        if e["tps"] is not None:
            tps_sum += e["tps"]
            tps_cnt += 1

        b_idx = min(n_bins - 1, max(0, int(((e["ts_ms"] - start_ms) / span_ms) * n_bins)))
        req_bins[b_idx] += 1
        tok_bins[b_idx] += e["total_tok"]
        cost_bins[b_idx] += e["cost"]

        dt = datetime.fromtimestamp(e["ts_ms"] / 1000.0)
        hr_slot = hourly[dt.hour]
        hr_slot["requests"] += 1
        hr_slot["tokens"] += e["total_tok"]
        hr_slot["cost_usd"] += e["cost"]

        if is_7d_grid:
            day_off = (dt.date() - first_day_date).days
            if 0 <= day_off < 7:
                c_idx = day_off * 8 + (dt.hour // 3)
                r_idx = min(5, ((dt.hour % 3) * 60 + dt.minute) // 30)
                cell = hm_cells.get((r_idx, c_idx))
                if cell is None:
                    hm_cells[(r_idx, c_idx)] = [1, e["total_tok"], e["cost"]]
                else:
                    cell[0] += 1
                    cell[1] += e["total_tok"]
                    cell[2] += e["cost"]
        else:
            day_idx = min(29, max(0, int((e["ts_ms"] - start_ms) / step_day_ms)))
            c_idx = day_idx * 2 + (1 if dt.hour >= 12 else 0)
            r_idx = min(5, (dt.hour % 12) // 2)
            cell = hm_cells.get((r_idx, c_idx))
            if cell is None:
                hm_cells[(r_idx, c_idx)] = [1, e["total_tok"], e["cost"]]
            else:
                cell[0] += 1
                cell[1] += e["total_tok"]
                cell[2] += e["cost"]

        slug = e["slug"]
        m = model_agg.get(slug)
        if m is None:
            m = {
                "model": slug,
                "display_name": e["display_name"],
                "requests": 0,
                "completed": 0,
                "failed": 0,
                "fresh_input_tokens": 0,
                "cached_input_tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
                "durs": [],
                "tps_sum": 0.0,
                "tps_cnt": 0,
            }
            model_agg[slug] = m
        m["requests"] += 1
        if e["ok"]:
            m["completed"] += 1
        else:
            m["failed"] += 1
        m["fresh_input_tokens"] += e["fresh_in"]
        m["cached_input_tokens"] += e["cache_read"]
        m["input_tokens"] += e["total_in"]
        m["output_tokens"] += e["out"]
        m["thinking_tokens"] += e["think"]
        m["total_tokens"] += e["total_tok"]
        m["cost_usd"] += e["cost"]
        m["saved_usd"] += e["saved"]
        if e["dur_s"] is not None:
            m["durs"].append(e["dur_s"])
        if e["tps"] is not None:
            m["tps_sum"] += e["tps"]
            m["tps_cnt"] += 1

        proj = e["project"]
        p = proj_agg.get(proj)
        if p is None:
            p = {"project_id": proj, "requests": 0, "tokens": 0, "cost_usd": 0.0, "saved_usd": 0.0}
            proj_agg[proj] = p
        p["requests"] += 1
        p["tokens"] += e["total_tok"]
        p["cost_usd"] += e["cost"]
        p["saved_usd"] += e["saved"]

    models_out: list[dict[str, Any]] = []
    for m in sorted(model_agg.values(), key=lambda x: x["total_tokens"], reverse=True):
        durs = sorted(m["durs"])
        p50 = round(durs[len(durs) // 2], 1) if durs else None
        req_m = m["requests"]
        in_m = m["input_tokens"]
        models_out.append({
            "model": m["model"],
            "display_name": m["display_name"],
            "requests": req_m,
            "completed": m["completed"],
            "failed": m["failed"],
            "input_tokens": in_m,
            "fresh_input_tokens": m["fresh_input_tokens"],
            "cached_input_tokens": m["cached_input_tokens"],
            "output_tokens": m["output_tokens"],
            "thinking_tokens": m["thinking_tokens"],
            "total_tokens": m["total_tokens"],
            "cache_hit_rate": round((m["cached_input_tokens"] / in_m) * 100.0, 1) if in_m > 0 else 0.0,
            "cost_usd": round(m["cost_usd"], 4),
            "saved_usd": round(m["saved_usd"], 4),
            "avg_cost_usd": round(m["cost_usd"] / req_m, 4) if req_m > 0 else 0.0,
            "avg_tps": round(m["tps_sum"] / m["tps_cnt"], 1) if m["tps_cnt"] > 0 else None,
            "p50_latency_s": p50,
        })

    projects_out = [
        {
            "project_id": p["project_id"],
            "requests": p["requests"],
            "tokens": p["tokens"],
            "cost_usd": round(p["cost_usd"], 4),
            "saved_usd": round(p["saved_usd"], 4),
        }
        for p in sorted(proj_agg.values(), key=lambda x: x["tokens"], reverse=True)
    ]

    for h_slot in hourly:
        h_slot["cost_usd"] = round(h_slot["cost_usd"], 4)

    heatmap_list = [
        [r_idx, c_idx, int(vals[0]), int(vals[1]), round(float(vals[2]), 4)]
        for (r_idx, c_idx), vals in sorted(hm_cells.items())
    ]

    return {
        "start_ms": int(start_ms),
        "end_ms": int(end_ms),
        "requests": requests,
        "completed": completed,
        "failed": requests - completed,
        "input_tokens": total_in,
        "fresh_input_tokens": fresh_in,
        "cached_input_tokens": cached_in,
        "output_tokens": out_tok,
        "thinking_tokens": think_tok,
        "total_tokens": total_tok,
        "cache_hit_rate": round((cached_in / total_in) * 100.0, 1) if total_in > 0 else 0.0,
        "cost_usd": round(cost_usd, 4),
        "saved_usd": round(saved_usd, 4),
        "avg_cost_usd": round(cost_usd / requests, 4) if requests > 0 else 0.0,
        "avg_tps": round(tps_sum / tps_cnt, 1) if tps_cnt > 0 else None,
        "avg_duration_s": round(dur_sum / dur_cnt, 1) if dur_cnt > 0 else None,
        "bins": {
            "requests": req_bins,
            "tokens": tok_bins,
            "cost_usd": [round(v, 4) for v in cost_bins],
        },
        "models": models_out,
        "projects": projects_out,
        "heatmap": heatmap_list,
        "hourly_rhythm": hourly,
    }


def _summarize_pool_window(pool_entries: list[dict[str, Any]]) -> dict[str, Any]:
    reqs = len(pool_entries)
    fresh = sum(e["fresh_in"] for e in pool_entries)
    cached = sum(e["cache_read"] for e in pool_entries)
    tot_in = fresh + cached
    tok = sum(e["total_tok"] for e in pool_entries)
    cost = round(sum(e["cost"] for e in pool_entries), 4)
    saved = round(sum(e["saved"] for e in pool_entries), 4)
    hit = round((cached / tot_in) * 100.0, 1) if tot_in > 0 else 0.0
    return {
        "requests": reqs,
        "total_tokens": tok,
        "cache_hit_rate": hit,
        "cost_usd": cost,
        "saved_usd": saved,
    }


def read_antigravity_usage_analytics(
    data_dir: Path | None = None,
    now_epoch: float | None = None,
    cycle_start_epoch: float | None = None,
    conversations_dirs: list[Path] | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Read Antigravity usage directly from local conversation DBs or passive Powertools cache."""
    root = data_dir or _data_dir()
    rates, pricing_source, pricing_checked_at, pricing_sig = _load_agy_pricing(root)
    if pricing_source == "builtin-fallback" and cache_dir is not None:
        mirror_root = cache_dir / "agy_mirror"
        if (mirror_root / "pricing.json").is_file():
            rates, pricing_source, pricing_checked_at, pricing_sig = _load_agy_pricing(mirror_root)

    entries: list[dict[str, Any]] | None = None
    source = "agy-powertools"
    source_file = "usage-history-cache.json"

    if conversations_dirs is not None:
        local_raw = read_local_antigravity_usage_events(
            conversations_dirs=conversations_dirs,
            cache_dir=cache_dir,
        )
        if not local_raw:
            return {"available": False, "optional_missing": True, "ranges": {}}
        entries = _normalize_usage_items(local_raw, rates)
        source = "antigravity-local-db"
        source_file = "conversations/*.db"
    elif data_dir is None:
        local_raw = read_local_antigravity_usage_events(cache_dir=cache_dir)
        if local_raw:
            entries = _normalize_usage_items(local_raw, rates)
            source = "antigravity-local-db"
            source_file = "conversations/*.db"
        else:
            if not root.exists() or not root.is_dir():
                return {"available": False, "optional_missing": True, "ranges": {}}
            usage_path = root / "usage-history-cache.json"
            if not usage_path.is_file():
                return {"available": False, "optional_missing": False, "ranges": {}}
            entries = _load_normalized_usage_entries(usage_path, rates, pricing_sig)
    else:
        if not root.exists() or not root.is_dir():
            return {"available": False, "optional_missing": True, "ranges": {}}
        usage_path = root / "usage-history-cache.json"
        if not usage_path.is_file():
            return {"available": False, "optional_missing": False, "ranges": {}}
        entries = _load_normalized_usage_entries(usage_path, rates, pricing_sig)

    if not entries:
        return {"available": False, "optional_missing": False, "ranges": {}}

    now_s = float(now_epoch) if now_epoch is not None else time.time()
    now_ms = now_s * 1000.0
    oldest_ms = min(e["ts_ms"] for e in entries)
    latest_ms = max(e["ts_ms"] for e in entries)

    cycle_start_ms = (
        float(cycle_start_epoch) * 1000.0
        if cycle_start_epoch is not None and cycle_start_epoch > 0
        else now_ms - 7 * 86_400_000.0
    )

    cut_5h_ms = now_ms - 5 * 3_600_000.0
    cut_7d_ms = now_ms - 7 * 86_400_000.0
    cut_14d_ms = now_ms - 14 * 86_400_000.0
    cut_30d_ms = now_ms - 30 * 86_400_000.0

    ranges = {
        "quota_cycle": _aggregate_agy_range(entries, "quota_cycle", cycle_start_ms, now_ms),
        "7d": _aggregate_agy_range(entries, "7d", cut_7d_ms, now_ms),
        "30d": _aggregate_agy_range(entries, "30d", cut_30d_ms, now_ms),
        "all": _aggregate_agy_range(entries, "all", oldest_ms, now_ms),
    }

    prev_entries = [e for e in entries if cut_14d_ms <= e["ts_ms"] < cut_7d_ms]
    prev_req = len(prev_entries)
    prev_tok = sum(e["total_tok"] for e in prev_entries)
    prev_cost = sum(e["cost"] for e in prev_entries)
    prev_saved = sum(e["saved"] for e in prev_entries)

    cur_7d = ranges["7d"]
    wow_deltas = {
        "requests_pct": _pct_delta(cur_7d["requests"], prev_req),
        "tokens_pct": _pct_delta(cur_7d["total_tokens"], prev_tok),
        "cost_pct": _pct_delta(cur_7d["cost_usd"], prev_cost),
        "saved_pct": _pct_delta(cur_7d["saved_usd"], prev_saved),
    }

    pool_labels = [("gemini", "Gemini"), ("claude", "Claude / GPT")]
    if any(e["pool_key"] == "argon" for e in entries):
        pool_labels.append(("argon", "Argon"))
    local_pools: dict[str, dict[str, Any]] = {}
    for pk, plabel in pool_labels:
        p_entries = [e for e in entries if e["pool_key"] == pk]
        local_pools[pk] = {
            "label": plabel,
            "h5": _summarize_pool_window([e for e in p_entries if e["ts_ms"] >= cut_5h_ms]),
            "d7": _summarize_pool_window([e for e in p_entries if e["ts_ms"] >= cut_7d_ms]),
        }

    inferred_plan_label: str | None = None
    if cur_7d["total_tokens"] >= 250_000_000 or cur_7d["cost_usd"] >= 180.0:
        inferred_plan_label = "Google AI Ultra"
    elif cur_7d["total_tokens"] >= 50_000_000 or cur_7d["cost_usd"] >= 35.0:
        inferred_plan_label = "Google AI Pro"

    return {
        "available": True,
        "optional_missing": False,
        "source": source,
        "source_file": source_file,
        "total_entries": len(entries),
        "latest_timestamp_ms": int(latest_ms),
        "pricing_source": pricing_source,
        "pricing_checked_at": pricing_checked_at,
        "inferred_plan_label": inferred_plan_label,
        "prev_7d": {
            "requests": prev_req,
            "tokens": prev_tok,
            "cost_usd": round(prev_cost, 4),
            "saved_usd": round(prev_saved, 4),
        },
        "wow_deltas": wow_deltas,
        "local_pools": local_pools,
        "ranges": ranges,
    }
