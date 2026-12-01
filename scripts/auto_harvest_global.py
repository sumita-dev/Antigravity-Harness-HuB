#!/usr/bin/env python3
"""Auto Harvest Global Code Patterns.

Antigravity Lifecycle Hook script executed on 'Stop' event.
Analyzes session transcript (jsonl), detects resolved code errors,
extracts learned patterns, and persists them safely under L3 Human Gate:
1. Default mode: writes pending candidates to <global_config>/global_code_patterns.staging.json
   and tracks per-conversation step cursors in <global_config>/harvest_cursors.json.
   NEVER auto-writes to <global_config>/rules/learned_code_rules.md.
2. Explicit `--promote` / `promote=True` mode: promotes patterns to
   <global_config>/global_code_patterns.json and renders
   <global_config>/rules/learned_code_rules.md with a hard cap <= 12,000 bytes.

Adheres strictly to the Antigravity Hook contract.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import uuid
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._hook_common import (  # noqa: E402
    _should_defer_global_hook_to_workspace,
    parse_transcript_with_hydration,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

DEFAULT_MAX_PATTERNS = 50
MAX_RULES_MARKDOWN_BYTES = 12_000
STAGING_PATTERNS_FILENAME = "global_code_patterns.staging.json"
PATTERNS_FILENAME = "global_code_patterns.json"
CURSORS_FILENAME = "harvest_cursors.json"

_EXCLUDED_FIX_DIR_SEGMENTS = frozenset({
    "scratch",
    "brain",
    ".brain",
    "wiki",
    "memory",
})


def get_config_dir(override_dir: str | None = None) -> Path:
    """Determine the Antigravity global configuration directory."""
    if override_dir:
        return Path(override_dir).resolve()
    env_dir = os.environ.get("ANTIGRAVITY_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return (Path.home() / ".gemini" / "config").resolve()


def _clean_arg_val(val: Any) -> str:
    """Unwrap plain strings and double-encoded JSON string arguments from Antigravity transcripts."""
    if val is None:
        return ""
    if isinstance(val, (int, float, bool)):
        return str(val)
    if not isinstance(val, str):
        try:
            return json.dumps(val, ensure_ascii=False)
        except Exception:
            return str(val)

    s = val.strip()
    for _ in range(2):
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                decoded = json.loads(s)
                if isinstance(decoded, str):
                    s = decoded.strip()
                    continue
            except Exception:
                pass
        break
    return s


def _parse_args_dict(raw_args: Any) -> dict[str, Any]:
    """Normalize tool call arguments whether stored as a dict or JSON-encoded string."""
    cur = raw_args
    for _ in range(2):
        if isinstance(cur, dict):
            return cur
        if isinstance(cur, str) and cur.strip():
            try:
                cur = json.loads(cur)
                continue
            except Exception:
                break
        break
    return cur if isinstance(cur, dict) else {}


def sanitize_text(text: str) -> str:
    """Sanitize machine-specific and user-specific paths for privacy and portability."""
    if not text:
        return ""
    # Normalize Windows user paths: C:\Users\<name>\... -> ~/...
    text = re.sub(r"[A-Za-z]:\\Users\\[^\s\\\"\'\(\)\[\]]+", "~", text)
    # Normalize Unix user paths: /home/<name>/... or /Users/<name>/... -> ~/...
    text = re.sub(r"/(?:home|Users)/[^\s/\"\'\(\)\[\]]+", "~", text)
    return text.strip()


def _is_real_source_fix_file(path_str: str) -> bool:
    """Return True if path_str refers to a real source file (excluding reports/artifacts/wiki/memory/*.md)."""
    if not path_str or not path_str.strip():
        return False
    norm = path_str.strip().replace("\\", "/")
    low = norm.lower()
    if low.endswith(".md"):
        return False
    parts = [p.lower() for p in norm.split("/") if p]
    if any(part in _EXCLUDED_FIX_DIR_SEGMENTS for part in parts):
        return False
    return True


def parse_transcript(transcript_path: Path) -> list[dict[str, Any]]:
    """Parse transcript.jsonl into a list of step dictionaries (hydrating truncated steps if needed)."""
    return parse_transcript_with_hydration(transcript_path)


def is_command_failure(status: str, content: str, error: str) -> bool:
    """Determine whether a tool execution resulted in a code or command error."""
    if status == "ERROR":
        return True
    if error and error.strip():
        return True
    if not content:
        return False

    # Non-zero exit code check
    exit_match = re.search(r"(?:The\s+)?command exited with code\s+([1-9]\d*)", content, re.IGNORECASE)
    if exit_match:
        return True

    # Python traceback detection
    if "Traceback (most recent call last):" in content:
        return True

    # Test failure detection (pytest, unittest, jest, etc.)
    if re.search(r"\b(?:FAILED|FAILURES|ERRORS)\b.*(?:tests?|test_|\.py|\.js|\.ts)", content, re.IGNORECASE):
        return True

    # Python exception detection
    if re.search(r"\b[A-Za-z0-9_.]*(?:Error|Exception)\b:\s*.+", content):
        return True

    return False


def extract_error_details(content: str, error: str) -> tuple[str, str]:
    """Extract error type and root cause message from step content/error."""
    combined = sanitize_text((error or "") + "\n" + (content or ""))

    # 1. Standard Python / Runtime exceptions: e.g. ModuleNotFoundError: No module named 'x'
    exc_match = re.search(r"\b([A-Za-z0-9_.]*(?:Error|Exception))\b:\s*(.+)", combined)
    if exc_match:
        err_type = exc_match.group(1).split(".")[-1]
        cause_line = exc_match.group(2).strip().splitlines()[0]
        return err_type, cause_line[:250]

    # 2. Pytest FAILED line
    pytest_match = re.search(r"FAILED\s+([^\s]+)(?:\s+-\s+(.+))?", combined)
    if pytest_match:
        err_type = "AssertionError" if "assert" in combined.lower() else "TestFailure"
        detail = pytest_match.group(2) or pytest_match.group(1)
        return err_type, detail.strip().splitlines()[0][:250]

    # 3. Non-zero exit code
    exit_match = re.search(r"(?:The\s+)?command exited with code\s+([1-9]\d*)", combined, re.IGNORECASE)
    if exit_match:
        code = exit_match.group(1)
        first_line = ""
        for line in combined.splitlines():
            line_str = line.strip()
            if (
                line_str
                and not line_str.startswith("Created At")
                and not line_str.startswith("Completed At")
                and not re.match(r"^(?:The\s+)?command exited", line_str, re.IGNORECASE)
            ):
                first_line = line_str
                break
        detail = first_line if first_line else f"Command exited with code {code}"
        return f"CommandExitCode{code}", detail[:250]

    if error:
        return "RuntimeError", sanitize_text(error).splitlines()[0][:250]

    return "ExecutionError", "Command execution failed"


_WORKSPACE_SPECIFIC_PATTERNS = (
    re.compile(r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\b(?::\d+)?|\[::1\](?::\d+)?", re.IGNORECASE),
    re.compile(r"(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_-]{30,}|Bearer\s+[A-Za-z0-9._-]{20,}|password\s*=)", re.IGNORECASE),
    re.compile(r"\b(?:JIRA-\d+|PR\s*#\d+)\b", re.IGNORECASE),
    re.compile(r"(?:[A-Za-z]:\\|[A-Za-z]:/|/tmp/)", re.IGNORECASE),
    re.compile(r"\b(?:VTN-BrowserPC|Secondbrain|AntiGravity)\b", re.IGNORECASE),
    re.compile(r"<SYSTEM_MESSAGE>", re.IGNORECASE),
    re.compile(r"[\\/]\.gemini[\\/]antigravity[\\/]brain[\\/]", re.IGNORECASE),
)


def is_workspace_specific(text: str) -> bool:
    """Detect workspace-specific facts (loopback, real secrets, local tickets, raw drive/repo paths)."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _WORKSPACE_SPECIFIC_PATTERNS)


def has_valid_triad_schema(pattern: dict[str, Any]) -> bool:
    """Verify that a pattern contains non-empty string cue, lesson, and evidence fields."""
    for field in ("cue", "lesson", "evidence"):
        val = pattern.get(field)
        if not isinstance(val, str) or not val.strip():
            return False
    return True


def build_triad_fields(
    err_type: str,
    cause: str,
    fix_text: str,
    verify_cmd: str,
    unique_files: list[str],
    conversation_id: str,
) -> dict[str, str]:
    """Build Triad Lesson Schema fields (cue, lesson, evidence) for a resolved pattern."""
    cue = f"[{err_type}] {cause} (cmd: {verify_cmd})" if verify_cmd else f"[{err_type}] {cause}"
    files_str = ",".join(unique_files) if unique_files else "none"
    evidence = (
        f"Resolved via {verify_cmd or 'code_modification'} (exit=0); "
        f"files={files_str}; conv={conversation_id}"
    )
    return {
        "cue": cue,
        "lesson": fix_text,
        "evidence": evidence,
    }


def make_dedup_key(error_type: str, cause: str) -> str:
    """Generate a stable deduplication key for error patterns."""
    norm = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", cause)
    norm = re.sub(r"\bline \d+\b", "line X", norm, flags=re.IGNORECASE)
    norm = re.sub(r"\s+", " ", norm).strip().lower()
    return f"{error_type.strip().lower()}::{norm[:120]}"


def _is_pattern_workspace_specific(pat: dict[str, Any]) -> bool:
    """Check whether any core field of a pattern contains workspace-specific facts."""
    fields_to_check = [
        str(pat.get("cause", "")),
        str(pat.get("fix", "")),
        str(pat.get("command", "")),
        str(pat.get("cue", "")),
        str(pat.get("lesson", "")),
        " ".join(str(f) for f in (pat.get("files_modified") or [])),
    ]
    return any(is_workspace_specific(text) for text in fields_to_check if text)


def _build_resolved_pattern(
    ae: dict[str, Any],
    conversation_id: str,
    verify_cmd: str = "",
) -> dict[str, Any] | None:
    """Construct a resolved pattern dict with Triad schema, returning None if workspace-specific."""
    files = [f["file"] for f in ae["fixes"] if f.get("file") and _is_real_source_fix_file(f["file"])]
    unique_files = list(dict.fromkeys(files))
    if not unique_files:
        return None
    descs = [f["description"] for f in ae["fixes"] if f.get("description")]
    fix_text = "; ".join(descs[:3]) if descs else "Fixed via code modification"
    cmd = verify_cmd or ae.get("command", "")
    triad = build_triad_fields(
        err_type=ae["error_type"],
        cause=ae["cause"],
        fix_text=fix_text,
        verify_cmd=cmd,
        unique_files=unique_files,
        conversation_id=conversation_id,
    )
    pat: dict[str, Any] = {
        "id": f"pat_{uuid.uuid4().hex[:8]}",
        "error_type": ae["error_type"],
        "cause": ae["cause"],
        "fix": fix_text,
        "command": cmd,
        "files_modified": unique_files,
        "timestamp": ae.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        "conversation_id": conversation_id,
        "occurrences": 1,
        **triad,
    }
    if _is_pattern_workspace_specific(pat):
        return None
    return pat


def _get_step_index(step: dict[str, Any], fallback_idx: int) -> int:
    raw = step.get("step_index")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return fallback_idx


COMMAND_EXECUTION_TOOLS = frozenset({
    "run_command",
    "execute_command",
    "shell",
    "bash",
    "powershell",
    "terminal",
})


def _extract_tc_id(obj: dict[str, Any]) -> str:
    return _clean_arg_val(
        obj.get("tool_call_id")
        or obj.get("toolCallId")
        or obj.get("call_id")
        or obj.get("callId")
        or obj.get("id")
        or ""
    )


def _match_pending_tool_call(
    step: dict[str, Any],
    pending_calls: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pair a GENERIC/TOOL_RESPONSE step with its originating tool call via tool_call_id or FIFO index."""
    if not pending_calls:
        return None

    step_call_id = _clean_arg_val(
        step.get("tool_call_id")
        or step.get("toolCallId")
        or step.get("call_id")
        or step.get("callId")
        or ""
    )
    if step_call_id:
        for entry in pending_calls:
            if not entry["consumed"] and entry["id"] and entry["id"] == step_call_id:
                entry["consumed"] = True
                return entry["tc"]
        for entry in pending_calls:
            if entry["id"] and entry["id"] == step_call_id:
                return entry["tc"]

    step_tool_hint = _clean_arg_val(
        step.get("tool_name") or step.get("tool") or step.get("name") or ""
    ).rsplit(":", 1)[-1].strip().lower()
    if step_tool_hint:
        for entry in pending_calls:
            if not entry["consumed"] and entry["name_low"] == step_tool_hint:
                entry["consumed"] = True
                return entry["tc"]

    for entry in pending_calls:
        if not entry["consumed"]:
            entry["consumed"] = True
            return entry["tc"]

    return pending_calls[-1]["tc"] if len(pending_calls) == 1 else None


def harvest_patterns_from_steps(
    steps: list[dict[str, Any]],
    conversation_id: str = "",
    *,
    min_step_index: int | None = None,
) -> list[dict[str, Any]]:
    """Analyze step history and identify resolved code error patterns."""
    resolved_patterns: list[dict[str, Any]] = []
    active_errors: list[dict[str, Any]] = []
    pending_tool_calls: list[dict[str, Any]] = []

    for i, step in enumerate(steps):
        eff_idx = _get_step_index(step, i)
        if min_step_index is not None and eff_idx <= min_step_index:
            continue

        step_type = str(step.get("type") or "")
        source = str(step.get("source") or "")
        status = str(step.get("status") or "")
        content = str(step.get("content") or "")
        err_msg = str(step.get("error") or "")
        created_at = str(step.get("created_at") or "")

        # Skip SYSTEM_MESSAGE and any content containing <SYSTEM_MESSAGE>
        if (
            step_type == "SYSTEM_MESSAGE"
            or source == "SYSTEM"
            or "<SYSTEM_MESSAGE>" in content
            or "<SYSTEM_MESSAGE>" in err_msg
        ):
            continue

        if step_type == "USER_INPUT":
            pending_tool_calls = []
            continue

        # Look for code editing actions in PLANNER_RESPONSE and track parallel tool calls in FIFO/ID order
        if step_type == "PLANNER_RESPONSE":
            tool_calls = step.get("tool_calls", [])
            pending_tool_calls = []
            if not isinstance(tool_calls, list):
                continue
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                tc_name = _clean_arg_val(tc.get("name", "")).rsplit(":", 1)[-1].strip()
                pending_tool_calls.append({
                    "tc": tc,
                    "id": _extract_tc_id(tc),
                    "name_low": tc_name.lower(),
                    "consumed": False,
                })
                args = _parse_args_dict(tc.get("args", {}))
                if tc_name in (
                    "replace_file_content",
                    "write_to_file",
                    "edit_file",
                    "write_file",
                    "multi_replace_file_content",
                    "apply_patch",
                ):
                    raw_target = _clean_arg_val(
                        args.get("Path") or args.get("TargetFile") or args.get("file_path") or ""
                    )
                    target_file = sanitize_text(raw_target)
                    if not _is_real_source_fix_file(target_file):
                        continue
                    raw_instruction = _clean_arg_val(
                        args.get("Instruction") or args.get("Description") or args.get("toolSummary") or ""
                    )
                    instruction = sanitize_text(raw_instruction)
                    fix_desc = instruction if instruction else f"Modified file `{target_file}`"
                    for ae in active_errors:
                        ae["fixes"].append({
                            "file": target_file,
                            "description": fix_desc,
                            "timestamp": created_at,
                        })

        # Check tool execution results in GENERIC or TOOL_RESPONSE steps
        elif step_type in ("GENERIC", "TOOL_RESPONSE") or content or err_msg:
            prev_tool_call = _match_pending_tool_call(step, pending_tool_calls)

            step_explicit_tool = _clean_arg_val(
                step.get("tool_name") or step.get("tool") or step.get("name") or ""
            ).rsplit(":", 1)[-1].strip()
            tool_name = (
                _clean_arg_val(prev_tool_call.get("name", "")).rsplit(":", 1)[-1].strip()
                if isinstance(prev_tool_call, dict)
                else step_explicit_tool
            )
            tool_args = (
                _parse_args_dict(prev_tool_call.get("args", {}))
                if isinstance(prev_tool_call, dict)
                else {}
            )
            cmd_line = sanitize_text(_clean_arg_val(tool_args.get("CommandLine") or tool_args.get("command") or ""))

            # Only run is_command_failure on command-execution tools (run_command/shell), NEVER on read_file
            is_cmd_tool = tool_name.lower() in COMMAND_EXECUTION_TOOLS
            failed = is_command_failure(status, content, err_msg) if is_cmd_tool else False

            if failed:
                err_type, cause = extract_error_details(content, err_msg)
                active_errors.append({
                    "error_type": err_type,
                    "cause": cause,
                    "command": cmd_line,
                    "step_index": eff_idx,
                    "timestamp": created_at,
                    "fixes": [],
                })
            else:
                # Only resolve errors when a subsequent run_command verification succeeds (exit code 0)
                # AND at least one real source file was modified.
                if active_errors:
                    has_explicit_exit_zero = bool(
                        re.search(r"(?:The\s+)?command exited with code\s+0\b", content, re.IGNORECASE)
                    )
                    is_success_run_cmd = is_cmd_tool or (not tool_name and has_explicit_exit_zero)
                    if is_success_run_cmd:
                        verify_cmd = cmd_line if is_cmd_tool else ""
                        remaining_errors: list[dict[str, Any]] = []
                        for ae in active_errors:
                            if ae["fixes"]:
                                pat = _build_resolved_pattern(ae, conversation_id, verify_cmd=verify_cmd)
                                if pat is not None:
                                    resolved_patterns.append(pat)
                            else:
                                remaining_errors.append(ae)
                        active_errors = remaining_errors

    return resolved_patterns


def render_rules_markdown(
    md_path: Path,
    patterns: list[dict[str, Any]],
    *,
    max_bytes: int = MAX_RULES_MARKDOWN_BYTES,
) -> None:
    """Render learned patterns into a clean Antigravity markdown rule capped at <= max_bytes."""
    header_lines = [
        "---",
        "description: Learned code rules and error preventions captured automatically",
        "---",
        "",
        "# Learned Code Rules & Best Practices",
        "",
        "> Tự động tổng hợp và cập nhật bởi Auto Code Harvester từ các phiên sửa lỗi code thực tế.",
        "",
    ]

    if not patterns:
        output_text = "\n".join(header_lines + ["*Chưa có mẫu lỗi nào được ghi nhận.*"]).strip() + "\n"
    else:
        chunks = ["\n".join(header_lines)]
        current_bytes = len(chunks[0].encode("utf-8"))
        for idx, pat in enumerate(patterns, 1):
            err_type = pat.get("error_type", "UnknownError")
            cause = pat.get("cause", "N/A")
            fix = pat.get("fix", "N/A")
            cmd = pat.get("command", "")
            files = pat.get("files_modified", [])
            occ = pat.get("occurrences", 1)
            ts = pat.get("timestamp", "")
            cid = pat.get("conversation_id", "")

            block_lines = [
                f"### {idx}. [{err_type}]",
                f"- **Nguyên nhân:** `{cause}`",
                f"- **Cách khắc phục:** {fix}",
            ]
            cue = pat.get("cue")
            if isinstance(cue, str) and cue.strip():
                block_lines.append(f"- **Cue:** `{cue}`")
            lesson = pat.get("lesson")
            if isinstance(lesson, str) and lesson.strip():
                block_lines.append(f"- **Lesson:** {lesson}")
            evidence = pat.get("evidence")
            if isinstance(evidence, str) and evidence.strip():
                block_lines.append(f"- **Evidence:** `{evidence}`")
            if cmd:
                block_lines.append(f"- **Lệnh liên quan:** `{cmd}`")
            if files:
                file_str = ", ".join(f"`{f}`" for f in files)
                block_lines.append(f"- **Tệp can thiệp:** {file_str}")
            cid_str = f" | Conv: `{cid}`" if cid else ""
            block_lines.append(f"- **Tần suất & Thời gian:** {occ} lần | Lần cuối: {ts}{cid_str}")
            block_lines.append("")

            block_text = "\n".join(block_lines)
            block_bytes = len(("\n" + block_text).encode("utf-8"))
            if max_bytes > 0 and current_bytes + block_bytes + 1 > max_bytes:
                break
            chunks.append(block_text)
            current_bytes += block_bytes

        output_text = "\n".join(chunks).strip() + "\n"
        if max_bytes > 0 and len(output_text.encode("utf-8")) > max_bytes:
            encoded = output_text.encode("utf-8")[: max_bytes - 1]
            output_text = encoded.decode("utf-8", errors="ignore").rstrip() + "\n"

    md_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_md = md_path.with_suffix(".tmp")
    with open(tmp_md, "w", encoding="utf-8", newline="\n") as f:
        f.write(output_text)
    tmp_md.replace(md_path)


def _read_pattern_list(json_path: Path) -> list[dict[str, Any]]:
    if not json_path.exists():
        return []
    try:
        with open(json_path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
            if isinstance(data, list):
                return [p for p in data if isinstance(p, dict)]
            if isinstance(data, dict) and isinstance(data.get("patterns"), list):
                return [p for p in data["patterns"] if isinstance(p, dict)]
    except Exception:
        return []
    return []


def _merge_patterns(
    existing_patterns: list[dict[str, Any]],
    new_patterns: list[dict[str, Any]],
    max_patterns: int,
) -> list[dict[str, Any]]:
    pattern_map: dict[str, dict[str, Any]] = {}
    for pat in existing_patterns:
        if _is_pattern_workspace_specific(pat):
            continue
        k = make_dedup_key(pat.get("error_type", ""), pat.get("cause", ""))
        pattern_map[k] = dict(pat)

    for pat in new_patterns:
        if _is_pattern_workspace_specific(pat):
            continue
        k = make_dedup_key(pat.get("error_type", ""), pat.get("cause", ""))
        if k in pattern_map:
            cur = pattern_map[k]
            cur["occurrences"] = cur.get("occurrences", 1) + pat.get("occurrences", 1)
            cur["timestamp"] = pat.get("timestamp", cur.get("timestamp"))
            if pat.get("fix") and len(pat["fix"]) > len(cur.get("fix", "")):
                cur["fix"] = pat["fix"]
            merged_files = list(dict.fromkeys(cur.get("files_modified", []) + pat.get("files_modified", [])))
            cur["files_modified"] = merged_files
            if pat.get("conversation_id"):
                cur["conversation_id"] = pat["conversation_id"]
            for triad_key in ("cue", "lesson", "evidence"):
                new_val = pat.get(triad_key)
                cur_val = cur.get(triad_key, "")
                if isinstance(new_val, str) and new_val.strip():
                    if not isinstance(cur_val, str) or len(new_val) >= len(cur_val):
                        cur[triad_key] = new_val
        else:
            pattern_map[k] = dict(pat)

    all_patterns = list(pattern_map.values())
    all_patterns.sort(key=lambda p: (p.get("occurrences", 1), p.get("timestamp", "")), reverse=True)
    return all_patterns[:max_patterns]


def _write_pattern_store(json_path: Path, patterns: list[dict[str, Any]]) -> None:
    tmp_json = json_path.with_suffix(".tmp")
    with open(tmp_json, "w", encoding="utf-8", newline="\n") as f:
        json.dump(
            {
                "version": 1,
                "total": len(patterns),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "patterns": patterns,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )
    tmp_json.replace(json_path)


def save_patterns(
    config_dir: Path,
    new_patterns: list[dict[str, Any]],
    max_patterns: int = DEFAULT_MAX_PATTERNS,
    *,
    promote: bool = False,
) -> None:
    """Persist learned patterns safely.

    Default (`promote=False`): writes pending candidates to `global_code_patterns.staging.json`
    and NEVER touches `rules/learned_code_rules.md`.
    Explicit (`promote=True`): merges into `global_code_patterns.json` and renders
    `rules/learned_code_rules.md` capped at <= 12,000 bytes.
    """
    filtered_new = [p for p in new_patterns if not _is_pattern_workspace_specific(p)]
    if not filtered_new:
        return

    config_dir.mkdir(parents=True, exist_ok=True)
    staging_path = config_dir / STAGING_PATTERNS_FILENAME

    if not promote:
        existing_staged = _read_pattern_list(staging_path)
        capped_staged = _merge_patterns(existing_staged, filtered_new, max_patterns)
        _write_pattern_store(staging_path, capped_staged)
        return

    json_path = config_dir / PATTERNS_FILENAME
    existing_promoted = _read_pattern_list(json_path)
    capped_patterns = _merge_patterns(existing_promoted, filtered_new, max_patterns)
    _write_pattern_store(json_path, capped_patterns)

    rules_dir = config_dir / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    md_path = rules_dir / "learned_code_rules.md"
    render_rules_markdown(md_path, capped_patterns, max_bytes=MAX_RULES_MARKDOWN_BYTES)


def promote_staged_patterns(
    config_dir: Path,
    max_patterns: int = DEFAULT_MAX_PATTERNS,
) -> list[dict[str, Any]]:
    """Explicitly promote patterns from staging JSON into global JSON and capped markdown rules."""
    staging_path = config_dir / STAGING_PATTERNS_FILENAME
    staged = _read_pattern_list(staging_path)
    if not staged:
        return []
    save_patterns(config_dir, staged, max_patterns=max_patterns, promote=True)
    _write_pattern_store(staging_path, [])
    return _read_pattern_list(config_dir / PATTERNS_FILENAME)


def _load_cursors(config_dir: Path) -> dict[str, int]:
    cursor_path = config_dir / CURSORS_FILENAME
    if not cursor_path.is_file():
        return {}
    try:
        data = json.loads(cursor_path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return {
                str(k): int(v)
                for k, v in data.items()
                if isinstance(v, int) and not isinstance(v, bool)
            }
    except Exception:
        pass
    return {}


def _save_cursors(config_dir: Path, cursors: dict[str, int]) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    cursor_path = config_dir / CURSORS_FILENAME
    tmp_path = cursor_path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cursors, f, indent=2, ensure_ascii=False)
    tmp_path.replace(cursor_path)


def harvest_from_transcript(
    transcript_path: Path,
    conversation_id: str = "",
    config_dir: Path | None = None,
    max_patterns: int = DEFAULT_MAX_PATTERNS,
    *,
    promote: bool = False,
) -> list[dict[str, Any]]:
    """Process a single transcript file incrementally and persist any new patterns discovered."""
    if not transcript_path.is_file():
        return []

    target_config_dir = config_dir or get_config_dir()
    steps = parse_transcript(transcript_path)
    if not steps:
        return []

    cursors = _load_cursors(target_config_dir) if conversation_id else {}
    last_harvested_idx = cursors.get(conversation_id) if conversation_id else None
    max_step_idx = max(_get_step_index(s, idx) for idx, s in enumerate(steps))

    if last_harvested_idx is not None and max_step_idx <= last_harvested_idx:
        return []

    patterns = harvest_patterns_from_steps(
        steps,
        conversation_id=conversation_id,
        min_step_index=last_harvested_idx,
    )
    if patterns:
        save_patterns(target_config_dir, patterns, max_patterns=max_patterns, promote=promote)

    if conversation_id:
        cursors[conversation_id] = max_step_idx
        _save_cursors(target_config_dir, cursors)

    return patterns


def main() -> None:
    """CLI and Hook entry point. Guarantees safe zero-exit with JSON output."""
    try:
        parser = argparse.ArgumentParser(description="Auto Harvest Global Code Patterns Hook")
        parser.add_argument("--transcript", "-t", type=str, help="Direct path to transcript.jsonl")
        parser.add_argument("--conversation-id", "-c", type=str, default="", help="Conversation ID")
        parser.add_argument("--config-dir", type=str, default="", help="Override config dir")
        parser.add_argument(
            "--promote",
            action="store_true",
            default=False,
            help="Explicitly promote patterns to global_code_patterns.json and rules/learned_code_rules.md",
        )
        args, _ = parser.parse_known_args()

        transcript_arg = args.transcript
        conv_id = args.conversation_id
        override_config = args.config_dir or None
        promote_flag = bool(args.promote)

        if not transcript_arg:
            if not sys.stdin.isatty():
                try:
                    raw_input = sys.stdin.read()
                    if raw_input and raw_input.strip():
                        payload = json.loads(raw_input)
                        if isinstance(payload, dict):
                            if _should_defer_global_hook_to_workspace(payload, __file__):
                                print(json.dumps({}))
                                return
                            transcript_arg = payload.get("transcriptPath")
                            if not conv_id:
                                conv_id = payload.get("conversationId", "")
                except Exception:
                    pass

        cfg_dir = get_config_dir(override_config)
        if transcript_arg:
            t_path = Path(transcript_arg)
            harvest_from_transcript(
                t_path,
                conversation_id=conv_id,
                config_dir=cfg_dir,
                promote=promote_flag,
            )
        elif promote_flag:
            promote_staged_patterns(cfg_dir)

    except Exception:
        pass

    print(json.dumps({}))


if __name__ == "__main__":
    main()
