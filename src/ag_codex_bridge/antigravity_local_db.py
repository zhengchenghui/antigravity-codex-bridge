"""Passive read-only reader for local Antigravity conversation SQLite databases."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .atomic_io import atomic_write_json

# Verified Antigravity model enum table (standalone mirror of local DB enums).
KNOWN_MODEL_ENUMS: dict[int, str] = {
    342: "GPT-OSS 120B (Medium)",
    1016: "Gemini 3.1 Pro (High)",
    1026: "Claude Opus 4.6 (Thinking)",
    1035: "Claude Sonnet 4.6 (Thinking)",
    1071: "Gemini 3.6 Flash (High)",
    1132: "Gemini 3.5 Flash (High)",
    1298: "Gemini 3.7 Flash",
    1318: "Gemini 3.8 Flash (High)",
    1319: "Gemini 3.8 Flash (Medium)",
    1320: "Gemini 3.8 Flash",
    1401: "Claude Opus 5.5 (Medium)",
    1402: "Claude Opus 5.5 (High)",
    1417: "Gemini 4 Argon (High)",
    1418: "Gemini 4 Argon (Medium)",
    1419: "Gemini 4 Argon (Low)",
    1427: "Gemini 4 Carbon (High)",
    1437: "Gemini 4 Carbon (Medium)",
    1525: "Gemini 4 Hydrogen (High)",
    1526: "Gemini 4 Hydrogen (Medium)",
    1527: "Gemini 4 Hydrogen (Low)",
    1528: "Gemini 4 Hydrogen (XHigh)",
    1530: "Gemini 4 Hydrogen (High)",
    1531: "Gemini 4 Hydrogen (XHigh)",
    1532: "Gemini 4 Neon (High)",
    1533: "Gemini 4 Neon (Medium)",
    1535: "Gemini 4 Neon (XHigh)",
    1537: "Orchestrator (Neon)",
    1667: "Orchestrator (Carbon)",
    1668: "Orchestrator (Argon)",
    1669: "Gemini 4 Hydrogen (Orchestrator)",
}

MAX_STAGED_DB_BYTES = 128 * 1024 * 1024
MAX_STAGING_ATTEMPTS = 3
ROLLBACK_JOURNAL_HEADER_BYTES = 28
MAX_MEM_DB_CACHE = 512

_DB_EVENTS_CACHE: dict[str, tuple[tuple[int, int, int, int], list[dict[str, Any]]]] = {}


def pb_fields(data: bytes | bytearray | memoryview | None) -> dict[int, list[int | bytes]]:
    """Decode raw Protobuf wire bytes into a map of field_number -> list of raw values."""
    if not data:
        return {}
    mv = memoryview(data)
    n = len(mv)
    result: dict[int, list[int | bytes]] = {}
    offset = 0
    try:
        while offset < n:
            key = 0
            shift = 0
            while offset < n and shift < 70:
                byte = mv[offset]
                offset += 1
                key |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            else:
                return {}

            number = key >> 3
            wire = key & 7
            if number <= 0:
                return {}

            val: int | bytes
            if wire == 0:
                raw_int = 0
                shift = 0
                while offset < n and shift < 70:
                    byte = mv[offset]
                    offset += 1
                    raw_int |= (byte & 0x7F) << shift
                    if not (byte & 0x80):
                        break
                    shift += 7
                else:
                    return {}
                if raw_int >= (1 << 63):
                    raw_int -= 1 << 64
                val = raw_int
            elif wire in (1, 2, 5):
                if wire == 2:
                    length = 0
                    shift = 0
                    while offset < n and shift < 70:
                        byte = mv[offset]
                        offset += 1
                        length |= (byte & 0x7F) << shift
                        if not (byte & 0x80):
                            break
                        shift += 7
                    else:
                        return {}
                else:
                    length = 8 if wire == 1 else 4
                if length < 0 or offset + length > n:
                    return {}
                val = bytes(mv[offset : offset + length])
                offset += length
            else:
                return {}

            result.setdefault(number, []).append(val)
    except Exception:
        return {}
    return result


def pb_first(field_map: dict[int, list[int | bytes]], number: int, default: Any = None) -> Any:
    """Return the first decoded value for Protobuf field number or default."""
    vals = field_map.get(number)
    return vals[0] if vals else default


def pb_nested(field_map: dict[int, list[int | bytes]], number: int) -> dict[int, list[int | bytes]]:
    """Decode a nested length-delimited Protobuf submessage."""
    raw = pb_first(field_map, number)
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return pb_fields(raw)
    return {}


def pb_str(field_map: dict[int, list[int | bytes]], number: int) -> str:
    """Return UTF-8 string value for a Protobuf bytes field."""
    raw = pb_first(field_map, number)
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw).decode("utf-8", errors="replace")
    return ""


def pb_ms(data: Any) -> float | None:
    """Decode google.protobuf.Timestamp bytes to Unix epoch milliseconds."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or not data:
        return None
    fmap = pb_fields(data)
    if not fmap:
        return None
    sec = pb_first(fmap, 1, 0)
    nanos = pb_first(fmap, 2, 0)
    if not isinstance(sec, int) or not isinstance(nanos, int):
        return None
    ms = sec * 1000.0 + nanos / 1_000_000.0
    return ms if ms > 0 else None


def pb_step_indices(values: list[int | bytes] | None) -> list[int]:
    """Decode repeated or packed varint step indices."""
    out: list[int] = []
    if not values:
        return out
    for value in values:
        if isinstance(value, int):
            out.append(value)
        elif isinstance(value, (bytes, bytearray, memoryview)):
            cur = 0
            shift = 0
            for byte in value:
                cur |= (byte & 0x7F) << shift
                if byte & 0x80:
                    shift += 7
                else:
                    out.append(cur)
                    cur = 0
                    shift = 0
                    if shift >= 70:
                        break
    return out


def _parse_workspace_name(raw_uri: str) -> str:
    text = str(raw_uri or "").strip()
    if not text:
        return ""
    text = re.sub(r"^file://(?:/(?=[a-zA-Z]:[/\\]))?", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^vscode-remote://[^/]+", "", text, flags=re.IGNORECASE)
    try:
        text = unquote(text)
    except Exception:
        pass
    text = text.replace("\\", "/")
    if re.match(r"^/[a-zA-Z]:(?:/|$)", text):
        text = text[1:]
    if len(text) > 1:
        text = text.rstrip("/")
    segments = [seg for seg in text.split("/") if seg]
    return segments[-1] if segments else text


def decode_workspace_name(blob: bytes | bytearray | memoryview | None) -> str:
    """Extract the primary workspace folder name from trajectory_metadata_blob."""
    if not blob:
        return ""
    root = pb_fields(blob)
    if not root:
        return ""
    for raw in root.get(1) or []:
        if not isinstance(raw, (bytes, bytearray, memoryview)) or not raw:
            continue
        w = pb_fields(raw)
        name = _parse_workspace_name(pb_str(w, 1) or pb_str(w, 2))
        if name:
            return name
    for raw in root.get(7) or []:
        if not isinstance(raw, (bytes, bytearray, memoryview)) or not raw:
            continue
        txt = bytes(raw).decode("utf-8", errors="replace").strip()
        if re.match(r"^(?:file://|vscode-remote://|[a-zA-Z]:[\\/]|/)", txt, flags=re.IGNORECASE):
            name = _parse_workspace_name(txt)
            if name:
                return name
    return ""


def _classify_pool_key(model_name: str, response_model: str = "") -> str:
    combined = f"{model_name} {response_model}".lower()
    if any(tok in combined for tok in ("claude", "gpt", "openai")):
        return "claude"
    if "argon" in combined:
        return "argon"
    return "gemini"


def default_antigravity_conversation_dirs() -> list[Path]:
    """Return existing local Antigravity Desktop and CLI conversation directories."""
    override = os.environ.get("AG_ANTIGRAVITY_APP_DATA_DIR", "").strip()
    app_data = Path(override) if override else (Path.home() / ".gemini" / "antigravity")
    candidates = [
        app_data / "conversations",
        app_data.parent / "antigravity-cli" / "conversations",
    ]
    out: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            if not path.is_dir():
                continue
            key = os.path.normcase(os.path.abspath(str(path)))
            if key in seen:
                continue
            seen.add(key)
            out.append(path)
        except OSError:
            continue
    return out


def _rollback_journal_active(journal_path: Path) -> bool:
    try:
        st = journal_path.lstat()
    except OSError:
        return False
    if not journal_path.is_file():
        return True
    if st.st_size == 0:
        return False
    if st.st_size < ROLLBACK_JOURNAL_HEADER_BYTES:
        return True
    try:
        with open(journal_path, "rb") as fh:
            hdr = fh.read(ROLLBACK_JOURNAL_HEADER_BYTES)
        return len(hdr) < ROLLBACK_JOURNAL_HEADER_BYTES or any(b != 0 for b in hdr)
    except OSError:
        return True


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _open_ro_sqlite(db_path: Path) -> tuple[sqlite3.Connection, tempfile.TemporaryDirectory[str] | None, tuple[int, int, int, int]] | None:
    """Open an Antigravity conversation SQLite DB safely without writing sidecars in source dir."""
    journal_path = db_path.with_name(db_path.name + "-journal")
    if _rollback_journal_active(journal_path):
        return None

    db_stamp = _file_stamp(db_path)
    if db_stamp is None:
        return None
    wal_path = db_path.with_name(db_path.name + "-wal")
    wal_stamp = _file_stamp(wal_path) or (0, 0)
    full_stamp = (db_stamp[0], db_stamp[1], wal_stamp[0], wal_stamp[1])

    if wal_stamp[1] == 0:
        uri = db_path.resolve().as_uri() + "?mode=ro&immutable=1"
        con = sqlite3.connect(uri, uri=True)
        return con, None, full_stamp

    if db_stamp[1] + wal_stamp[1] > MAX_STAGED_DB_BYTES:
        return None

    for _ in range(MAX_STAGING_ATTEMPTS):
        if _rollback_journal_active(journal_path):
            return None
        db_before = _file_stamp(db_path)
        wal_before = _file_stamp(wal_path)
        if db_before is None or wal_before is None or db_before[1] + wal_before[1] > MAX_STAGED_DB_BYTES:
            return None
        td = tempfile.TemporaryDirectory(prefix="cb-agy-ro-")
        try:
            dst = Path(td.name) / "conv.db"
            shutil.copy2(db_path, dst)
            shutil.copy2(wal_path, dst.with_name(dst.name + "-wal"))
            db_after = _file_stamp(db_path)
            wal_after = _file_stamp(wal_path)
            if _rollback_journal_active(journal_path) or db_after != db_before or wal_after != wal_before:
                td.cleanup()
                continue
            con = sqlite3.connect(str(dst))
            con.execute("PRAGMA busy_timeout=1000")
            con.execute("PRAGMA query_only=ON")
            return con, td, (db_before[0], db_before[1], wal_before[0], wal_before[1])
        except Exception:
            td.cleanup()
            continue
    return None


def _positive_elapsed(start_ms: float | None, end_ms: float | None) -> float | None:
    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return None
    return end_ms - start_ms


def _compute_duration_and_tps(
    out_tokens: int,
    ttft_ms: float | None,
    streaming_ms: float | None,
    step_dur_ms: float | None,
) -> tuple[float | None, float | None]:
    duration_ms: float | None
    if step_dur_ms is not None and step_dur_ms > 0:
        duration_ms = step_dur_ms
    elif ttft_ms is not None and streaming_ms is not None and (ttft_ms + streaming_ms) > 0:
        duration_ms = ttft_ms + streaming_ms
    elif streaming_ms is not None and streaming_ms > 0:
        duration_ms = streaming_ms
    elif ttft_ms is not None and ttft_ms > 0:
        duration_ms = ttft_ms
    else:
        duration_ms = None

    tps: float | None = None
    if out_tokens > 0:
        # Exclude TTFT when streamed duration is meaningful so queue wait doesn't distort TPS.
        tps_ms = streaming_ms if (streaming_ms is not None and streaming_ms >= 50.0) else duration_ms
        if tps_ms is not None and tps_ms >= 50.0:
            candidate = out_tokens / (tps_ms / 1000.0)
            if 0.0 < candidate < 5000.0:
                tps = round(candidate, 1)
    return (round(duration_ms, 1) if duration_ms is not None else None), tps


def _read_single_db_events(db_path: Path) -> tuple[tuple[int, int, int, int], list[dict[str, Any]]] | None:
    opened = _open_ro_sqlite(db_path)
    if opened is None:
        return None
    con, td, full_stamp = opened
    events: list[dict[str, Any]] = []
    try:
        tables = {
            str(row[0])
            for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        project_name = ""
        if "trajectory_metadata_blob" in tables:
            try:
                row = con.execute("SELECT data FROM trajectory_metadata_blob WHERE id = 'main'").fetchone()
                if row and row[0]:
                    project_name = decode_workspace_name(row[0])
            except sqlite3.Error:
                pass

        times: dict[int, dict[str, float | None]] = {}
        checkpoint_rows: list[tuple[int, dict[int, list[int | bytes]], dict[str, float | None]]] = []
        if "steps" in tables:
            try:
                cols = {str(r[1]) for r in con.execute("PRAGMA table_info(steps)").fetchall()}
                has_step_type = "step_type" in cols
                query = (
                    "SELECT idx, step_type, metadata FROM steps ORDER BY idx"
                    if has_step_type
                    else "SELECT idx, metadata FROM steps ORDER BY idx"
                )
                for row in con.execute(query):
                    step_idx = int(row[0])
                    step_type = int(row[1]) if (has_step_type and row[1] is not None) else None
                    meta_blob = row[2] if has_step_type else row[1]
                    if not meta_blob:
                        continue
                    fmap = pb_fields(meta_blob)
                    timing = {
                        "created_ms": pb_ms(pb_first(fmap, 1)),
                        "viewable_ms": pb_ms(pb_first(fmap, 6)),
                        "finished_ms": pb_ms(pb_first(fmap, 7)),
                        "completed_ms": pb_ms(pb_first(fmap, 8)),
                        "started_ms": pb_ms(pb_first(fmap, 32)),
                    }
                    times[step_idx] = timing
                    if has_step_type and step_type == 23 and fmap:
                        checkpoint_rows.append((step_idx, fmap, timing))
            except sqlite3.Error:
                pass

        covered_steps: set[int] = set()
        covered_req_ids: set[str] = set()
        gen_models_by_step: list[tuple[int, int, int, str]] = []

        if "gen_metadata" in tables:
            try:
                for gen_idx, data in con.execute("SELECT idx, data FROM gen_metadata ORDER BY idx"):
                    if not data:
                        continue
                    gen = pb_fields(data)
                    if not gen:
                        continue
                    chat = pb_nested(gen, 1)
                    usage = pb_nested(chat, 4)

                    model_enum = int(pb_first(chat, 3, 0) or 0)
                    response_model = pb_str(chat, 19)
                    model_name = pb_str(chat, 21) or response_model or KNOWN_MODEL_ENUMS.get(model_enum, "")
                    error = pb_str(gen, 5)

                    in_tok = max(0, int(pb_first(usage, 2, 0) or 0))
                    out_tok = max(0, int(pb_first(usage, 3, 0) or 0))
                    cache_tok = max(0, int(pb_first(usage, 5, 0) or 0))
                    think_tok = max(0, int(pb_first(usage, 9, 0) or 0))

                    step_indices = pb_step_indices(gen.get(2))
                    for si in step_indices:
                        covered_steps.add(si)

                    request_id = ""
                    for entry_bytes in chat.get(20) or []:
                        if isinstance(entry_bytes, (bytes, bytearray, memoryview)):
                            entry = pb_fields(entry_bytes)
                            if pb_str(entry, 1) == "request_id":
                                request_id = pb_str(entry, 2)
                                break
                    if request_id:
                        covered_req_ids.add(request_id)

                    resolved_model = model_name or KNOWN_MODEL_ENUMS.get(model_enum, "")
                    if resolved_model:
                        max_step = max(step_indices) if step_indices else -1
                        gen_models_by_step.append((max_step, int(gen_idx), model_enum, resolved_model))

                    if not (model_name or error or in_tok > 0 or cache_tok > 0 or out_tok > 0):
                        continue

                    ts_candidates = [
                        t["created_ms"] if t["created_ms"] is not None else t["started_ms"]
                        for si in step_indices
                        for t in (times.get(si),)
                        if t is not None and (t["created_ms"] is not None or t["started_ms"] is not None)
                    ]
                    if not ts_candidates:
                        continue
                    timestamp_ms = min(ts_candidates)  # type: ignore[type-var]

                    gen_ttft = pb_ms(pb_first(chat, 11))
                    gen_streaming = pb_ms(pb_first(chat, 12))
                    single_timing = times.get(step_indices[0]) if (len(step_indices) == 1 and (gen_ttft is None or gen_streaming is None)) else None
                    start_t = (single_timing["created_ms"] or single_timing["started_ms"]) if single_timing else None
                    end_t = (single_timing["finished_ms"] or single_timing["completed_ms"]) if single_timing else None
                    ttft_ms = gen_ttft if gen_ttft is not None else _positive_elapsed(start_t, single_timing["viewable_ms"] if single_timing else None)
                    streaming_ms = gen_streaming if gen_streaming is not None else _positive_elapsed(single_timing["viewable_ms"] if single_timing else None, end_t)
                    step_dur_ms = _positive_elapsed(start_t, end_t)
                    duration_ms, tps = _compute_duration_and_tps(out_tok, ttft_ms, streaming_ms, step_dur_ms)

                    status = "error" if error else ("success" if out_tok > 0 else "recorded")
                    events.append({
                        "timestampMs": round(float(timestamp_ms), 1),
                        "model": model_name,
                        "responseModel": response_model,
                        "projectName": project_name,
                        "inputTokens": in_tok,
                        "cacheReadTokens": cache_tok,
                        "outputTokens": out_tok,
                        "thinkingTokens": think_tok,
                        "durationMs": duration_ms,
                        "tps": tps,
                        "status": status,
                        "poolKey": _classify_pool_key(model_name, response_model),
                    })
            except sqlite3.Error:
                pass

        for step_idx, meta_fields, timing in checkpoint_rows:
            if step_idx in covered_steps:
                continue
            usage_9 = pb_nested(meta_fields, 9) if 9 in meta_fields else {}
            has_u9 = bool(
                usage_9
                and (
                    (pb_first(usage_9, 2, 0) or 0) > 0
                    or (pb_first(usage_9, 3, 0) or 0) > 0
                    or (pb_first(usage_9, 5, 0) or 0) > 0
                )
            )
            usage = usage_9 if has_u9 else pb_nested(pb_nested(meta_fields, 28), 2)
            if not usage:
                continue

            model_enum = int(pb_first(usage, 1, 0) or 0)
            in_tok = max(0, int(pb_first(usage, 2, 0) or 0))
            out_tok = max(0, int(pb_first(usage, 3, 0) or 0))
            cache_tok = max(0, int(pb_first(usage, 5, 0) or 0))
            think_tok = max(0, int(pb_first(usage, 9, 0) or 0))
            if in_tok <= 0 and out_tok <= 0 and cache_tok <= 0:
                continue

            req_id = pb_str(usage, 7) or pb_str(usage, 11) or pb_str(meta_fields, 35)
            if req_id and req_id in covered_req_ids:
                continue
            if req_id:
                covered_req_ids.add(req_id)

            anchor_start = timing["created_ms"] if timing["created_ms"] is not None else timing["started_ms"]
            anchor_end = timing["completed_ms"] if timing["completed_ms"] is not None else timing["finished_ms"]
            ts_ms = anchor_start if anchor_start is not None else anchor_end
            if ts_ms is None:
                continue

            best_tuple: tuple[int, int, str] | None = None
            match_tuple: tuple[int, int, str] | None = None
            for s_max, g_idx, m_enum, m_name in gen_models_by_step:
                if s_max < 0 or s_max >= step_idx:
                    continue
                cand = (s_max, g_idx, m_name)
                if best_tuple is None or (s_max, g_idx) > (best_tuple[0], best_tuple[1]):
                    best_tuple = cand
                if model_enum and m_enum == model_enum:
                    if match_tuple is None or (s_max, g_idx) > (match_tuple[0], match_tuple[1]):
                        match_tuple = cand

            cp_model = (
                (match_tuple[2] if match_tuple else "")
                or KNOWN_MODEL_ENUMS.get(model_enum, "")
                or (best_tuple[2] if best_tuple else "")
            )
            step_dur_ms = _positive_elapsed(anchor_start, anchor_end)
            duration_ms, tps = _compute_duration_and_tps(out_tok, None, None, step_dur_ms)
            events.append({
                "timestampMs": round(float(ts_ms), 1),
                "model": cp_model,
                "responseModel": "",
                "projectName": project_name,
                "inputTokens": in_tok,
                "cacheReadTokens": cache_tok,
                "outputTokens": out_tok,
                "thinkingTokens": think_tok,
                "durationMs": duration_ms,
                "tps": tps,
                "status": "success" if out_tok > 0 else "recorded",
                "poolKey": _classify_pool_key(cp_model),
            })
    finally:
        try:
            con.close()
        except Exception:
            pass
        if td is not None:
            try:
                td.cleanup()
            except Exception:
                pass

    return full_stamp, events


def read_local_antigravity_usage_events(
    conversations_dirs: list[Path] | None = None,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Read and increment-cache usage events directly from local Antigravity conversation DBs."""
    dirs = default_antigravity_conversation_dirs() if conversations_dirs is None else [
        p for p in conversations_dirs if p.is_dir()
    ]
    if not dirs:
        return []

    disk_cache_path = (cache_dir / "agy_local_usage_cache.json") if cache_dir is not None else None
    disk_dbs: dict[str, dict[str, Any]] = {}
    disk_dirty = False
    if disk_cache_path is not None and disk_cache_path.is_file():
        try:
            raw_disk = json.loads(disk_cache_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw_disk, dict) and raw_disk.get("version") == 1 and isinstance(raw_disk.get("dbs"), dict):
                disk_dbs = raw_disk["dbs"]
        except (OSError, ValueError, TypeError):
            disk_dbs = {}

    db_files: list[Path] = []
    for d in dirs:
        try:
            db_files.extend(sorted(d.glob("*.db")))
        except OSError:
            continue

    active_keys: set[str] = set()
    all_events: list[dict[str, Any]] = []

    for db_path in db_files:
        key = os.path.normcase(os.path.abspath(str(db_path)))
        active_keys.add(key)

        db_stamp = _file_stamp(db_path)
        if db_stamp is None:
            continue
        wal_stamp = _file_stamp(db_path.with_name(db_path.name + "-wal")) or (0, 0)
        cur_stamp = (db_stamp[0], db_stamp[1], wal_stamp[0], wal_stamp[1])

        mem_hit = _DB_EVENTS_CACHE.get(key)
        if mem_hit is not None and mem_hit[0] == cur_stamp:
            all_events.extend(mem_hit[1])
            continue

        disk_entry = disk_dbs.get(key)
        if isinstance(disk_entry, dict) and tuple(disk_entry.get("stamp") or ()) == cur_stamp and isinstance(disk_entry.get("events"), list):
            cached_events = disk_entry["events"]
            if len(_DB_EVENTS_CACHE) >= MAX_MEM_DB_CACHE:
                _DB_EVENTS_CACHE.clear()
            _DB_EVENTS_CACHE[key] = (cur_stamp, cached_events)
            all_events.extend(cached_events)
            continue

        try:
            parsed = _read_single_db_events(db_path)
        except Exception:
            parsed = None

        if parsed is None:
            if mem_hit is not None:
                all_events.extend(mem_hit[1])
            elif isinstance(disk_entry, dict) and isinstance(disk_entry.get("events"), list):
                all_events.extend(disk_entry["events"])
            continue

        parsed_stamp, events = parsed
        if len(_DB_EVENTS_CACHE) >= MAX_MEM_DB_CACHE:
            _DB_EVENTS_CACHE.clear()
        _DB_EVENTS_CACHE[key] = (parsed_stamp, events)
        disk_dbs[key] = {"stamp": list(parsed_stamp), "events": events}
        disk_dirty = True
        all_events.extend(events)

    stale_disk_keys = [k for k in list(disk_dbs.keys()) if k not in active_keys]
    if stale_disk_keys:
        for k in stale_disk_keys:
            disk_dbs.pop(k, None)
        disk_dirty = True

    if disk_dirty and disk_cache_path is not None:
        try:
            atomic_write_json(disk_cache_path, {"version": 1, "dbs": disk_dbs}, indent=None)
        except OSError:
            pass

    return all_events
