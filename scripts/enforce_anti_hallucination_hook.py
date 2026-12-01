#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# noqa: debug-artifact-file
"""Antigravity 2.0 Lifecycle 'Stop' Hook — Runtime Enforcement for Anti-Hallucination Guard.

Reads the session transcript (JSONL) from the Stop hook input payload (`stdin`),
audits the latest planner response in the current turn via `harness.validators.hallucination_detector`,
and enforces empirical grounding before allowing the agent turn to stop:
- Separates `verification_logs` (real test/linter commands, canonical test pass output, or QA SubAgent
  wakeup evidence) from `api_logs` (raw HTTP status evidence) so benign commands like `git status`
  cannot spoof test completion claims (`VULN-02`).
- Enables `check_paths=True` by default (`--no-check-paths` to disable) (`VULN-03`).
- If clean or circuit breaker reached (`max_retries = 2`): outputs `{"decision": "allow"}`.
- If violations detected (missing paths, speculative language, sycophancy, unverified completion/API claims):
  outputs `{"decision": "continue", "reason": "[ANTI-HALLUCINATION-GUARD] ..."}`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._hook_common import (  # noqa: E402
    _should_defer_global_hook_to_workspace,
    _strip_system_message_envelope,
    extract_message_sender,
    is_subagent_session,
    is_subagent_message_step,
    is_system_hook_feedback_step,
    parse_transcript_with_hydration,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

from harness.validators.hallucination_detector import (  # noqa: E402
    _strip_explicit_code_fences,
    audit_response,
    verify_api_and_investigation_claims,
    verify_execution_claims,
    verify_network_and_routing_claims,
)

GUARD_MARKER = "[ANTI-HALLUCINATION-GUARD]"
OTHER_HOOK_MARKERS = (
    GUARD_MARKER,
    "[PRE-HANDOFF-GATE]",
    "[TRIAD-PROCESS-GATE]",
    "[AUTO-SKILL-ROUTER]",
    "[UNIVERSAL HARD GATE BLOCKED",
    "[AUTONOMOUS SKILL & TRIAD ROUTER]",
    "[ESCALATED_HARD_STOP]",
)
DEFAULT_MAX_RETRIES = 2

MUTATION_TOOL_NAMES = {
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "create_file",
    "patch_file",
    "apply_patch",
}

REPO_CODE_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".json", ".yaml", ".yml", ".toml", ".html", ".css", ".sql", ".sh", ".ps1",
}

EXEMPT_MUTATION_SEGMENTS = (
    "brain/",
    "/.brain/",
    "wiki/",
    "memory/",
    "_session-handoff",
    "_open-questions",
)

COMMAND_TOOL_NAMES = {
    "run_command",
    "bash",
    "execute_command",
    "shell",
    "run_terminal_cmd",
    "cmd",
}

NON_COMMAND_TOOL_NAMES = {
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "create_file",
    "patch_file",
    "apply_patch",
    "append_file",
    "create_directory",
    "move_file",
    "copy_file",
    "read_file",
    "read_multiple_files",
    "read_text_file",
    "read_media_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "list_dir",
    "list_directory",
    "list_directory_with_sizes",
    "directory_tree",
    "find_by_name",
    "search_files",
    "get_file_info",
    "list_allowed_directories",
    "grep_search",
    "search_web",
    "browser_action",
    "ask_question",
    "send_message",
    "invoke_subagent",
    "manage_subagents",
    "manage_task",
    "schedule",
    "update_focus",
    "update_steps",
    "run_workflow",
    "call_mcp_tool",
    "search_marketplace",
    "list_plugin_accounts",
    "list_resources",
    "read_resource",
    "swarm",
    "define_subagent",
}

BG_TASK_COMPLETION_RE = re.compile(
    r"(?:Task\s+id\s+\S+\s+finished|Background\s+task\s+[^\r\n]*finished|finished\s+with\s+result:)",
    re.IGNORECASE,
)

VERIFICATION_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*|\s|[\\/\"'])"
    r"(?:pytest|py\.test|unittest|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|"
    r"yarn\s+test|vitest|jest|ruff|mypy|py_compile|compileall|tsc|biome|eslint|"
    r"flake8|cargo\s+test|go\s+test|harness_doctor\.py|run_pytest_windows\.py|"
    r"run_verification\.py|clean_state_check\.py)\b",
    re.IGNORECASE,
)

VERIFICATION_RUNNER_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|"
    r"yarn\s+test|vitest|jest|ruff|mypy|py_compile|compileall|tsc|biome|eslint|"
    r"flake8|cargo\s+test|go\s+test|(?:harness_doctor|run_pytest_windows|run_verification|clean_state_check)(?:\.py)?)\b",
    re.IGNORECASE,
)

SPECULATIVE_TERMS_RE = re.compile(
    r"\b(?:should\s+work|probably|maybe|chắc\s+là|có\s+lẽ|hy\s+vọng)\b",
    re.IGNORECASE,
)

BENIGN_NON_TEST_CMD_RE = re.compile(
    r"^\s*(?:git\s+(?:status|diff|log|branch|show|rev-parse|ls-files)|"
    r"ls|dir|Get-ChildItem|rg|grep|findstr|cat|type|Get-Content|pwd|echo|Write-Output|whoami)\b",
    re.IGNORECASE,
)

CANONICAL_TEST_PASS_RE = re.compile(
    r"(?:\b[1-9]\d*\s+passed\b|\bRan\s+\d+\s+tests?\s+in\s+[\d\.]+s[\s\S]*?\bOK\b)",
    re.IGNORECASE,
)

SUBAGENT_EXIT_ZERO_RE = re.compile(
    r"(?:exited\s+with\s+code\s+0\b|\bexit[\s_-]*code\s*(?:[:=]|==)?\s*0\b|\breturncode\s*(?:[:=]|==)\s*0\b)",
    re.IGNORECASE,
)

NON_ZERO_EXIT_RE = re.compile(
    r"(?:Command exited with code|exit\s*code\s*[:=]|returncode\s*[:=])\s*([1-9]\d*|-\d+)",
    re.IGNORECASE,
)

_RAW_MESSAGE_SENDER_RE = re.compile(
    r"^\[Message\](?:[ \t]+(?!content=)[A-Za-z_][A-Za-z0-9_-]*=[^\s\r\n]+)*?[ \t]+sender=([^\s\r\n]+)",
    re.IGNORECASE,
)
_SAFE_CONV_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_RECEIPT_JSON_PATH_RE = re.compile(
    r"(?:[`\"']|(?:receipt_path|receipt|report_path)\s*[:=]\s*)"
    r"((?:[A-Za-z]:[\\/]|/)?[^\s`\"'\r\n<>*{}]+\.json)\b",
    re.IGNORECASE,
)
_INLINE_BACKTICK_RE = re.compile(r"`[^`\r\n]+`")

SUBAGENT_FORGED_TEST_CLAIM_RE = re.compile(
    r"(?:\b(?:pytest|py\.test|unittest|vitest|jest|cargo\s+test|go\s+test|ruff|mypy|"
    r"run_pytest_windows(?:\.py)?|lint_harness_skills(?:\.py)?)\b[^\r\n]{0,60}"
    r"(?:pass(?:ed)?|green|xanh|exit[\s_-]*code\s*(?::|=|\s+)\s*0\b|exited\s+with\s+code\s+0|thành\s+công))"
    r"|(?:\b[1-9]\d*\s+passed\b)"
    r"|(?:exited\s+with\s+code\s+0\b|\bexit[\s_-]*code\s*(?::|=|\s+)(?!\s*=)\s*0\b|\breturncode\s*(?::|=)(?!\s*=)\s*0\b)",
    re.IGNORECASE,
)
SUBAGENT_FORGED_HTTP_CLAIM_RE = re.compile(
    r"(?:###\s*\[EVIDENCE\s+TUPLE\]"
    r"|\b(?:returned|responded|got|received|verified|observed|yielded|gave|shows?|"
    r"raw\s+status\s+code\s*[:=]|trả\s+về\s+thực\s+tế|đã\s+trả\s+về|nhận\s+được)\b"
    r"[^\r\n]{0,40}\bHTTP(?:/[0-9\.]+\s+|\s+)[1-5]\d\d\b"
    r"|\bHTTP/[0-9\.]+\s+[1-5]\d\d\s+(?:OK|Found|Moved|Unauthorized|Forbidden|Not\s+Found|Payment\s+Required|Internal\s+Server\s+Error)\b)",
    re.IGNORECASE,
)


def _strip_code_and_inline_backticks(text: str) -> str:
    """Strip both fenced code blocks and inline backtick code spans before prose claim matching."""
    no_fences = _strip_explicit_code_fences(text)
    return _INLINE_BACKTICK_RE.sub(" ", no_fences)


def _extract_raw_message_sender(text: str, step: dict[str, Any] | None = None) -> str:
    """Extract raw-case sender conversationId from a `[Message]` envelope or step metadata."""
    if text:
        inner = _strip_system_message_envelope(text)
        m = _RAW_MESSAGE_SENDER_RE.match(inner)
        if m:
            raw = m.group(1).strip().strip("\"'")
            if raw:
                return raw
    if isinstance(step, dict):
        raw_step_sender = _clean_arg_val(step.get("sender") or "")
        if raw_step_sender:
            return raw_step_sender
    return extract_message_sender(text)


def _locate_subagent_transcript(
    sender_id: str,
    transcript_path: Path | str | None,
) -> Path | None:
    """Locate sibling SubAgent `transcript.jsonl` under the same `brain/` directory safely."""
    if not sender_id or not transcript_path:
        return None
    if not _SAFE_CONV_ID_RE.fullmatch(sender_id) or sender_id in (".", "..") or ".." in sender_id:
        return None

    try:
        t_path = Path(transcript_path).resolve()
    except OSError:
        return None

    sender_variants = [sender_id]
    if sender_id.lower() != sender_id:
        sender_variants.append(sender_id.lower())

    candidate_bases: list[Path] = []
    parents = t_path.parents
    if len(parents) > 3 and t_path.parent.name == "logs" and parents[1].name == ".system_generated":
        candidate_bases.append(parents[3])
    if len(parents) > 2:
        candidate_bases.append(parents[2])
    if len(parents) > 1:
        candidate_bases.append(parents[1])
    candidate_bases.append(t_path.parent)

    seen_bases: set[str] = set()
    for base in candidate_bases:
        base_key = str(base).lower()
        if base_key in seen_bases:
            continue
        seen_bases.add(base_key)
        for sid in sender_variants:
            cand = base / sid / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                if cand.is_file() and cand.resolve() != t_path:
                    return cand
            except OSError:
                continue
    return None


def _verify_signed_receipt_in_message(content: str) -> list[str]:
    """Verify any signed JSON execution receipt path referenced in a SubAgent message."""
    if not content:
        return []
    for match in _RECEIPT_JSON_PATH_RE.finditer(content):
        raw_p = match.group(1).strip()
        if not raw_p:
            continue
        p = Path(raw_p)
        if not p.is_absolute():
            p = (REPO_ROOT / p).resolve()
        try:
            if not p.is_file():
                continue
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue

        # 1. Tamper-evident ExecutionEvidenceStore receipt with HMAC key.bin verification
        key_path = p.parent.parent / "key.bin"
        if (
            "signature" in data
            and "receipt_sha256" in data
            and key_path.is_file()
        ):
            try:
                unsigned = dict(data)
                sig = str(unsigned.pop("signature") or "")
                canonical_with_sha = json.dumps(
                    unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
                expected_sig = hmac.new(
                    key_path.read_bytes(), canonical_with_sha, hashlib.sha256
                ).hexdigest()
                if not hmac.compare_digest(sig, expected_sig):
                    continue
                digest = str(unsigned.pop("receipt_sha256") or "")
                canonical_raw = json.dumps(
                    unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
                if hashlib.sha256(canonical_raw).hexdigest() != digest:
                    continue
                if (
                    data.get("status") == "PASS"
                    and data.get("exit_code") == 0
                    and not data.get("timed_out")
                ):
                    return [
                        f"Verified signed execution receipt ({p.name}): exit_code=0",
                        "Command exited with code 0",
                    ]
            except Exception:
                continue
    return []


def _turn_steps_have_any_command_tool(turn_steps: list[dict[str, Any]]) -> bool:
    """Return True if any step in `turn_steps` invoked a real shell/command execution tool."""
    for step in turn_steps:
        raw_calls = step.get("tool_calls")
        if isinstance(raw_calls, list):
            for tc in raw_calls:
                if not isinstance(tc, dict):
                    continue
                fn_obj = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                tc_name = _clean_arg_val(
                    tc.get("name") or tc.get("tool") or fn_obj.get("name") or ""
                ).rsplit(":", 1)[-1].strip()
                if tc_name in COMMAND_TOOL_NAMES:
                    return True
    return False


def _verify_subagent_message_evidence(
    content: str,
    transcript_path: Path | str | None,
    step: dict[str, Any] | None = None,
    *,
    _subagent_depth: int = 0,
) -> tuple[list[str], list[str]]:
    """Verify SubAgent `[Message]` claims strictly against the SubAgent's own transcript tool results or HMAC-signed receipts."""
    verif_out: list[str] = []
    api_out: list[str] = []

    if not content:
        return verif_out, api_out

    is_speculative = bool(SPECULATIVE_TERMS_RE.search(content))
    has_nonzero_claim = bool(NON_ZERO_EXIT_RE.search(content))

    sender_id = _extract_raw_message_sender(content, step)
    sub_tp = (
        _locate_subagent_transcript(sender_id, transcript_path)
        if sender_id and transcript_path and _subagent_depth < 1
        else None
    )

    sub_ran_zero_commands = False
    if sub_tp is not None:
        sub_steps = parse_transcript(sub_tp)
        if sub_steps:
            sub_ctx = extract_turn_context_detailed(
                sub_steps,
                transcript_path=sub_tp,
                _subagent_depth=_subagent_depth + 1,
                _is_subagent=True,
            )
            if sub_ctx.get("verification_logs") and not is_speculative and not has_nonzero_claim:
                verif_out.append(str(sub_ctx["verification_logs"]))
                verif_out.append("Command exited with code 0")
            if sub_ctx.get("api_logs"):
                api_out.append(str(sub_ctx["api_logs"]))
            for s_step in sub_ctx.get("turn_steps") or sub_steps:
                s_type = str(s_step.get("type") or "")
                s_src = str(s_step.get("source") or "")
                s_content = str(s_step.get("content") or "")
                if (s_type == "SYSTEM_MESSAGE" or s_src == "SYSTEM") and "BROWSER_HOST_FACTS" in s_content:
                    api_out.append(s_content.strip())
            if not verif_out and not _turn_steps_have_any_command_tool(sub_ctx.get("turn_steps") or []):
                sub_ran_zero_commands = True

    if not verif_out and not sub_ran_zero_commands and not is_speculative and not has_nonzero_claim:
        receipt_chunks = _verify_signed_receipt_in_message(content)
        if receipt_chunks:
            verif_out.extend(receipt_chunks)

    return verif_out, api_out


def _clean_arg_val(val: Any) -> str:
    """Unwrap plain strings and double-encoded JSON string arguments safely."""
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


def parse_transcript(transcript_path: Path | str) -> list[dict[str, Any]]:
    """Parse transcript.jsonl into a list of step dictionaries (hydrating truncated steps from transcript_full.jsonl)."""
    return parse_transcript_with_hydration(transcript_path)


def _is_genuine_user_step(step: dict[str, Any]) -> bool:
    """Return True if step represents a genuine user prompt rather than a hook retry injection."""
    if step.get("ephemeral"):
        return False
    step_type = str(step.get("type") or "")
    source = str(step.get("source") or "")
    content = str(step.get("content") or "")
    reason = str(step.get("reason") or "")
    message = str(step.get("message") or "")
    ephemeral_msg = str(step.get("ephemeralMessage") or "")
    combined = f"{content}\n{reason}\n{message}\n{ephemeral_msg}"

    if any(marker in combined for marker in OTHER_HOOK_MARKERS):
        return False
    if source == "SYSTEM" or step_type in ("SYSTEM_MESSAGE", "EPHEMERAL_MESSAGE"):
        return False
    return step_type == "USER_INPUT" or source == "USER_EXPLICIT"


def _qualifies_for_api_log(
    tc_name: str,
    cmd_str: str,
    output_text: str = "",
    explicit_ec: int | None = None,
    explicit_status: int | None = None,
) -> bool:
    """Return True only when output comes from a verified command/probe execution rather than static file reads or unpaired GENERIC steps."""
    norm_tool = tc_name.rsplit(":", 1)[-1].strip() if tc_name else ""
    if norm_tool in NON_COMMAND_TOOL_NAMES:
        return False
    if norm_tool in COMMAND_TOOL_NAMES or bool(cmd_str):
        return True
    if norm_tool == "":
        text = output_text or ""
        return bool(
            explicit_ec is not None
            or explicit_status is not None
            or "Command exited with code" in text
            or "Command output:" in text
        )
    return True


def _qualifies_for_verification_log(
    tc_name: str,
    cmd_str: str,
    output_text: str,
    explicit_exit_code: int | None,
) -> bool:
    """Return True only when a tool execution genuinely represents test/linter verification."""
    if explicit_exit_code is not None and explicit_exit_code != 0:
        return False
    if explicit_exit_code is None and NON_ZERO_EXIT_RE.search(output_text or ""):
        return False

    norm_tool = tc_name.rsplit(":", 1)[-1].strip() if tc_name else ""

    if cmd_str:
        if BENIGN_NON_TEST_CMD_RE.search(cmd_str) and not VERIFICATION_CMD_RE.search(cmd_str):
            return False
        if VERIFICATION_CMD_RE.search(cmd_str):
            return True
        return bool(CANONICAL_TEST_PASS_RE.search(output_text or ""))

    if norm_tool in NON_COMMAND_TOOL_NAMES:
        return False

    return bool(CANONICAL_TEST_PASS_RE.search(output_text or ""))


def _pop_matching_pending_call(
    pending_tool_calls: list[tuple[str, str]],
    step_text: str,
) -> tuple[str, str]:
    """Content-aware pairing for GENERIC tool result steps instead of blind FIFO pop(0)."""
    if not pending_tool_calls:
        return ("", "")

    looks_like_cmd = bool(
        step_text
        and (
            "Command exited with code" in step_text
            or "Tool is running as a background task" in step_text
            or "Command output:" in step_text
        )
    )
    if looks_like_cmd:
        for idx, (tc_name, cmd_str) in enumerate(pending_tool_calls):
            norm = tc_name.rsplit(":", 1)[-1].strip() if tc_name else ""
            if norm in COMMAND_TOOL_NAMES or bool(cmd_str):
                return pending_tool_calls.pop(idx)
    else:
        for idx, (tc_name, cmd_str) in enumerate(pending_tool_calls):
            norm = tc_name.rsplit(":", 1)[-1].strip() if tc_name else ""
            if norm in NON_COMMAND_TOOL_NAMES and not cmd_str:
                return pending_tool_calls.pop(idx)

    return pending_tool_calls.pop(0)


def extract_turn_context_detailed(
    steps: list[dict[str, Any]],
    transcript_path: Path | str | None = None,
    *,
    _subagent_depth: int = 0,
    _is_subagent: bool = False,
) -> dict[str, Any]:
    """Extract current turn steps, retry count, latest planner response, verification logs, and API logs."""
    in_subagent = _is_subagent or _subagent_depth > 0 or is_subagent_session(steps)
    last_boundary_idx = -1
    for idx, step in enumerate(steps):
        if _is_genuine_user_step(step) or (in_subagent and is_subagent_message_step(step)):
            last_boundary_idx = idx

    turn_steps = steps[last_boundary_idx + 1 :] if last_boundary_idx >= 0 else list(steps)

    retry_count = 0
    latest_response = ""
    verification_chunks: list[str] = []
    api_chunks: list[str] = []
    pending_tool_calls: list[tuple[str, str]] = []
    has_code_mutation = False
    calls_ask_question = False
    has_escalated_hard_stop = False
    had_verification_cmd = False

    for step in turn_steps:
        step_type = str(step.get("type") or "")
        source = str(step.get("source") or "")
        role = str(step.get("role") or "")
        content = str(step.get("content") or "")
        reason = str(step.get("reason") or "")
        message = str(step.get("message") or "")
        sys_inst = str(step.get("system_instruction") or "")

        combined_meta = f"{content}\n{reason}\n{message}\n{sys_inst}"
        if is_system_hook_feedback_step(step) and "[ESCALATED_HARD_STOP]" in combined_meta:
            has_escalated_hard_stop = True

        is_planner = step_type == "PLANNER_RESPONSE" or role in ("assistant", "model")

        if is_planner:
            if content.strip():
                latest_response = content

            tool_calls = step.get("tool_calls")
            calls_ask_question = False
            if isinstance(tool_calls, list) and tool_calls:
                pending_tool_calls = []
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    fn_obj = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    tc_name = _clean_arg_val(
                        tc.get("name") or tc.get("tool") or fn_obj.get("name") or ""
                    )
                    if tc_name.rsplit(":", 1)[-1].strip() == "ask_question":
                        calls_ask_question = True
                    tc_args = _parse_args_dict(
                        tc.get("args")
                        if "args" in tc
                        else tc.get("arguments")
                        if "arguments" in tc
                        else tc.get("input")
                        if "input" in tc
                        else tc.get("parameters")
                    )
                    cmd_str = _clean_arg_val(
                        tc_args.get("CommandLine")
                        or tc_args.get("command")
                        or tc_args.get("cmd")
                        or ""
                    )
                    if tc_name.rsplit(":", 1)[-1] in COMMAND_TOOL_NAMES or cmd_str:
                        pending_tool_calls.append((tc_name or "run_command", cmd_str))
                        if cmd_str and VERIFICATION_CMD_RE.search(cmd_str):
                            had_verification_cmd = True
                    elif tc_name:
                        pending_tool_calls.append((tc_name, ""))

                    norm_tc = tc_name.rsplit(":", 1)[-1].strip()
                    if norm_tc in MUTATION_TOOL_NAMES:
                        target_path = _clean_arg_val(
                            tc_args.get("Path") or tc_args.get("path") or tc_args.get("file_path") or tc_args.get("file") or ""
                        ).replace("\\", "/")
                        ext = Path(target_path).suffix.lower()
                        is_exempt = any(seg in target_path.lower() for seg in EXEMPT_MUTATION_SEGMENTS)
                        if ext in REPO_CODE_EXTENSIONS and not is_exempt:
                            has_code_mutation = True

            tool_responses = step.get("tool_responses")
            if isinstance(tool_responses, list):
                for idx_r, tr in enumerate(tool_responses):
                    if not isinstance(tr, dict):
                        continue
                    tc_name, cmd_str = (
                        pending_tool_calls[idx_r] if idx_r < len(pending_tool_calls) else ("", "")
                    )
                    effective_tr_tool = (
                        _clean_arg_val(tr.get("tool_name") or tr.get("name") or tr.get("tool") or "")
                        or tc_name
                    )
                    cmd_str = _clean_arg_val(
                        tr.get("command") or tr.get("CommandLine") or cmd_str
                    )
                    tr_out = str(tr.get("content") or tr.get("output") or "").strip()
                    tr_ec = tr.get("exit_code") if "exit_code" in tr else tr.get("returncode")
                    explicit_ec = (
                        int(tr_ec)
                        if isinstance(tr_ec, int) and not isinstance(tr_ec, bool)
                        else None
                    )
                    raw_tr_status = tr.get("status_code") or tr.get("http_status")
                    explicit_tr_status = (
                        raw_tr_status
                        if isinstance(raw_tr_status, int)
                        and not isinstance(raw_tr_status, bool)
                        and 100 <= raw_tr_status <= 599
                        else None
                    )
                    if _qualifies_for_api_log(
                        effective_tr_tool,
                        cmd_str,
                        output_text=tr_out,
                        explicit_ec=explicit_ec,
                        explicit_status=explicit_tr_status,
                    ):
                        if cmd_str:
                            api_chunks.append(cmd_str)
                        if tr_out:
                            api_chunks.append(tr_out)
                        if explicit_ec == 0:
                            api_chunks.append("Command exited with code 0")
                        if explicit_tr_status is not None:
                            api_chunks.append(f"HTTP {explicit_tr_status}")
                    if _qualifies_for_verification_log(effective_tr_tool, cmd_str, tr_out, explicit_ec):
                        if tr_out:
                            verification_chunks.append(tr_out)
                        if explicit_ec == 0:
                            verification_chunks.append("Command exited with code 0")
                pending_tool_calls = []
            continue

        combined_meta = f"{content}\n{reason}\n{message}"
        if is_system_hook_feedback_step(step):
            if GUARD_MARKER in combined_meta:
                retry_count += 1
            continue

        # SubAgent Reactive Wakeup, host BROWSER_HOST_FACTS, or Antigravity 2.0 background run_command completions
        if step_type == "SYSTEM_MESSAGE" or source == "SYSTEM":
            if content.strip():
                is_sub_msg = is_subagent_message_step(step)
                is_bg_task_completion = (not is_sub_msg) and bool(
                    BG_TASK_COMPLETION_RE.search(content)
                )
                if is_sub_msg:
                    sub_verif, sub_api = _verify_subagent_message_evidence(
                        content,
                        transcript_path,
                        step,
                        _subagent_depth=_subagent_depth,
                    )
                    if sub_verif:
                        verification_chunks.extend(sub_verif)
                    if sub_api:
                        api_chunks.extend(sub_api)
                else:
                    if is_bg_task_completion or "BROWSER_HOST_FACTS" in content:
                        api_chunks.append(content.strip())
                    if is_bg_task_completion and not NON_ZERO_EXIT_RE.search(content):
                        if CANONICAL_TEST_PASS_RE.search(content) or (
                            SUBAGENT_EXIT_ZERO_RE.search(content)
                            and (VERIFICATION_RUNNER_RE.search(content) or had_verification_cmd)
                        ):
                            verification_chunks.append(content.strip())
                            verification_chunks.append("Command exited with code 0")
            continue

        if step_type == "USER_INPUT" or source == "USER_EXPLICIT":
            continue

        # Tool / command result steps
        tool_results = step.get("tool_results")
        if isinstance(tool_results, list):
            for idx_r, tr in enumerate(tool_results):
                if not isinstance(tr, dict):
                    continue
                tc_name, cmd_str = (
                    pending_tool_calls[idx_r] if idx_r < len(pending_tool_calls) else ("", "")
                )
                effective_tr_tool = (
                    _clean_arg_val(tr.get("tool_name") or tr.get("name") or tr.get("tool") or "")
                    or tc_name
                )
                cmd_str = _clean_arg_val(tr.get("command") or tr.get("CommandLine") or cmd_str)
                tr_out = str(tr.get("content") or tr.get("output") or "").strip()
                tr_ec = tr.get("exit_code") if "exit_code" in tr else tr.get("returncode")
                explicit_ec = (
                    int(tr_ec) if isinstance(tr_ec, int) and not isinstance(tr_ec, bool) else None
                )
                raw_tr_status = tr.get("status_code") or tr.get("http_status")
                explicit_tr_status = (
                    raw_tr_status
                    if isinstance(raw_tr_status, int)
                    and not isinstance(raw_tr_status, bool)
                    and 100 <= raw_tr_status <= 599
                    else None
                )
                if _qualifies_for_api_log(
                    effective_tr_tool,
                    cmd_str,
                    output_text=tr_out,
                    explicit_ec=explicit_ec,
                    explicit_status=explicit_tr_status,
                ):
                    if cmd_str:
                        api_chunks.append(cmd_str)
                    if tr_out:
                        api_chunks.append(tr_out)
                    if explicit_ec == 0:
                        api_chunks.append("Command exited with code 0")
                    if explicit_tr_status is not None:
                        api_chunks.append(f"HTTP {explicit_tr_status}")
                if _qualifies_for_verification_log(effective_tr_tool, cmd_str, tr_out, explicit_ec):
                    if tr_out:
                        verification_chunks.append(tr_out)
                    if explicit_ec == 0:
                        verification_chunks.append("Command exited with code 0")
            pending_tool_calls = []
            continue

        step_chunks: list[str] = []
        for field_name in ("content", "output", "stdout", "stderr", "response", "result"):
            val = step.get(field_name)
            if isinstance(val, str) and val.strip():
                step_chunks.append(val.strip())

        step_text = "\n".join(step_chunks)
        tc_name, cmd_str = _pop_matching_pending_call(pending_tool_calls, step_text)
        step_tool_name = _clean_arg_val(step.get("tool_name") or step.get("name") or step.get("tool") or "").rsplit(":", 1)[-1].strip()
        effective_step_tool = step_tool_name or tc_name
        step_cmd = _clean_arg_val(step.get("command") or step.get("CommandLine") or "")
        if step_cmd:
            cmd_str = step_cmd
            if VERIFICATION_CMD_RE.search(step_cmd):
                had_verification_cmd = True
        raw_ec = step.get("exit_code") if "exit_code" in step else step.get("returncode")
        explicit_ec = (
            int(raw_ec) if isinstance(raw_ec, int) and not isinstance(raw_ec, bool) else None
        )
        raw_status_code = step.get("status_code") or step.get("http_status")
        explicit_status = (
            raw_status_code
            if isinstance(raw_status_code, int)
            and not isinstance(raw_status_code, bool)
            and 100 <= raw_status_code <= 599
            else None
        )

        if _qualifies_for_api_log(
            effective_step_tool,
            cmd_str,
            output_text=step_text,
            explicit_ec=explicit_ec,
            explicit_status=explicit_status,
        ):
            if cmd_str:
                api_chunks.append(cmd_str)
            if step_text:
                api_chunks.append(step_text)
            if explicit_ec == 0:
                api_chunks.append("Command exited with code 0")

            if explicit_status is not None:
                api_chunks.append(f"HTTP {explicit_status}")

        if _qualifies_for_verification_log(effective_step_tool, cmd_str, step_text, explicit_ec):
            if step_text:
                verification_chunks.append(step_text)
            if explicit_ec == 0:
                verification_chunks.append("Command exited with code 0")
        if step_tool_name in MUTATION_TOOL_NAMES:
            tc_args = _parse_args_dict(step.get("args") or step.get("arguments") or step.get("input") or step.get("parameters") or {})
            target_path = _clean_arg_val(
                tc_args.get("Path") or tc_args.get("path") or tc_args.get("file_path") or tc_args.get("file") or step.get("path") or ""
            ).replace("\\", "/")
            ext = Path(target_path).suffix.lower()
            is_exempt = any(seg in target_path.lower() for seg in EXEMPT_MUTATION_SEGMENTS)
            if ext in REPO_CODE_EXTENSIONS and not is_exempt:
                has_code_mutation = True

    verification_logs = "\n".join(verification_chunks) if verification_chunks else None
    api_logs = "\n".join(api_chunks) if api_chunks else None

    return {
        "turn_steps": turn_steps,
        "retry_count": retry_count,
        "latest_response": latest_response,
        "execution_logs": verification_logs,
        "verification_logs": verification_logs,
        "api_logs": api_logs,
        "has_code_mutation": has_code_mutation,
        "calls_ask_question": calls_ask_question,
        "has_escalated_hard_stop": has_escalated_hard_stop,
    }


def extract_turn_context(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Backward-compatible wrapper returning turn context with isolated verification & API logs."""
    return extract_turn_context_detailed(steps)


def _turn_has_subagent_dispatch_tool(turn_steps: list[dict[str, Any]]) -> bool:
    """Return True if any tool call in `turn_steps` invoked `send_message` or `finish`."""
    for step in turn_steps:
        raw_calls = step.get("tool_calls")
        if isinstance(raw_calls, list):
            for tc in raw_calls:
                if not isinstance(tc, dict):
                    continue
                fn_obj = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                raw_name = _clean_arg_val(
                    tc.get("name") or tc.get("tool") or fn_obj.get("name") or ""
                )
                norm = raw_name.rsplit(":", 1)[-1].strip()
                if norm in ("send_message", "finish"):
                    return True
        step_tool = _clean_arg_val(
            step.get("tool_name") or step.get("name") or step.get("tool") or ""
        ).rsplit(":", 1)[-1].strip()
        if step_tool in ("send_message", "finish"):
            return True
    return False


def _extract_subagent_dispatch_texts(turn_steps: list[dict[str, Any]]) -> list[str]:
    """Extract outgoing report texts sent by a SubAgent via `send_message` or `finish` AFTER the latest guard block."""
    last_guard_idx = -1
    for idx, step in enumerate(turn_steps):
        if is_system_hook_feedback_step(step):
            combined_meta = "\n".join(
                str(step.get(k) or "")
                for k in ("content", "reason", "message", "system_instruction")
            )
            if GUARD_MARKER in combined_meta:
                last_guard_idx = idx

    effective_steps = turn_steps[last_guard_idx + 1 :] if last_guard_idx >= 0 else turn_steps
    texts: list[str] = []
    for step in effective_steps:
        raw_calls = step.get("tool_calls")
        if not isinstance(raw_calls, list):
            continue
        for tc in raw_calls:
            if not isinstance(tc, dict):
                continue
            fn_obj = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            raw_name = _clean_arg_val(
                tc.get("name") or tc.get("tool") or fn_obj.get("name") or ""
            )
            norm = raw_name.rsplit(":", 1)[-1].strip()
            if norm not in ("send_message", "finish"):
                continue
            tc_args = _parse_args_dict(
                tc.get("args")
                if "args" in tc
                else tc.get("arguments")
                if "arguments" in tc
                else tc.get("input")
                if "input" in tc
                else tc.get("parameters")
            )
            if norm == "send_message":
                msg = _clean_arg_val(tc_args.get("Message") or tc_args.get("message") or "")
                if msg:
                    texts.append(msg)
            else:
                extracted_any = False
                for key in ("result", "output", "summary", "content", "message"):
                    val = _clean_arg_val(tc_args.get(key))
                    if val:
                        texts.append(val)
                        extracted_any = True
                if not extracted_any and tc_args:
                    try:
                        texts.append(json.dumps(tc_args, ensure_ascii=False))
                    except Exception:
                        pass
    return texts


def _evaluate_subagent_context(
    ctx: dict[str, Any],
    *,
    max_retries: int,
    execution_num: int,
) -> dict[str, str]:
    """Audit SubAgent outgoing reports (`send_message`, `finish`, final response) against real turn tool results."""
    if ctx.get("calls_ask_question") or ctx.get("has_escalated_hard_stop"):
        return {"decision": "allow"}

    dispatch_texts = _extract_subagent_dispatch_texts(ctx["turn_steps"])
    latest_response = str(ctx.get("latest_response") or "").strip()
    parts = [p.strip() for p in [*dispatch_texts, latest_response] if p and p.strip()]
    if not parts:
        return {"decision": "allow"}

    combined_text = "\n\n".join(parts)
    prose_text = _strip_code_and_inline_backticks(combined_text)
    verification_logs = ctx.get("verification_logs")
    api_logs = ctx.get("api_logs")

    violations: list[str] = []

    exec_check = verify_execution_claims(prose_text, execution_logs=verification_logs)
    unverified_exec = exec_check.get("unverified_claims") or []
    if unverified_exec:
        violations.append(
            f"Tuyên bố kiểm thử/hoàn thành không có bằng chứng exit code 0 trong turn ({', '.join(unverified_exec[:3])})"
        )
    elif verification_logs is None:
        m_forged_test = SUBAGENT_FORGED_TEST_CLAIM_RE.search(prose_text)
        if m_forged_test:
            violations.append(
                f"SubAgent tuyên bố kết quả test/exit code 0 ('{m_forged_test.group(0).strip()}') "
                "nhưng không có tool run_command kiểm thử đạt exit code 0 trong turn hiện tại"
            )

    api_check = verify_api_and_investigation_claims(prose_text, execution_logs=api_logs)
    unverified_api = api_check.get("unverified_api_claims") or []
    if unverified_api:
        violations.append(
            f"SubAgent tuyên bố quyền hạn/kết quả API thiếu raw HTTP log ({', '.join(unverified_api[:3])})"
        )

    routing_check = verify_network_and_routing_claims(
        prose_text,
        execution_logs=api_logs,
        require_logged_execution=True,
    )
    unverified_routing = routing_check.get("unverified_routing_claims") or []
    if unverified_routing:
        violations.append(
            f"SubAgent tuyên bố routing/HTTP lỗi thiếu probe command ({', '.join(unverified_routing[:3])})"
        )
    elif api_logs is None and not unverified_api:
        m_forged_http = SUBAGENT_FORGED_HTTP_CLAIM_RE.search(prose_text)
        if m_forged_http:
            violations.append(
                f"SubAgent tuyên bố trạng thái HTTP/Evidence Tuple ('{m_forged_http.group(0).strip()}') "
                "nhưng không chạy lệnh network/HTTP probe thực tế trong turn hiện tại"
            )

    if not violations:
        return {"decision": "allow"}

    if execution_num > max_retries or ctx["retry_count"] >= max_retries:
        return {
            "decision": "continue",
            "reason": (
                f"[ESCALATED_HARD_STOP] Cầu dao ngắt mạch đã kích hoạt sau {max_retries} lần cảnh báo "
                "SubAgent không sửa được vi phạm thực chứng. Dừng và báo lỗi cho Quản đốc."
            ),
        }

    return {
        "decision": "continue",
        "reason": (
            f"{GUARD_MARKER} Phát hiện ảo giác trung gian từ SubAgent: {'; '.join(violations)}. "
            "Yêu cầu chạy lệnh kiểm chứng thực tế hoặc loại bỏ tuyên bố chưa kiểm chứng trước khi gửi báo cáo."
        ),
    }


def evaluate_transcript(
    transcript_path: Path | str,
    *,
    base_dir: Path | str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    execution_num: int = 0,
    termination_reason: str = "",
    check_paths: bool = True,
    _preparsed_steps: list[dict[str, Any]] | None = None,
    _is_subagent: bool = False,
) -> dict[str, str]:
    """Evaluate a transcript JSONL file and return the Stop hook decision payload."""
    if termination_reason and termination_reason != "NO_TOOL_CALL":
        return {"decision": "allow"}

    if execution_num >= max_retries + 1:
        return {"decision": "allow"}

    steps = _preparsed_steps if _preparsed_steps is not None else parse_transcript(transcript_path)
    if not steps:
        return {"decision": "allow"}

    is_sub = _is_subagent or is_subagent_session(steps)
    ctx = extract_turn_context_detailed(
        steps,
        transcript_path=transcript_path,
        _is_subagent=is_sub,
    )

    if is_sub:
        return _evaluate_subagent_context(
            ctx,
            max_retries=max_retries,
            execution_num=execution_num,
        )

    if ctx.get("calls_ask_question"):
        return {"decision": "allow"}

    if ctx.get("has_escalated_hard_stop"):
        return {"decision": "allow"}

    latest_response = ctx["latest_response"]
    if not latest_response or not latest_response.strip():
        return {"decision": "allow"}

    resolved_base_dir = Path(base_dir).resolve() if base_dir else REPO_ROOT
    audit_res = audit_response(
        latest_response,
        base_dir=resolved_base_dir,
        execution_logs=ctx["verification_logs"],
        check_paths=check_paths,
        api_execution_logs=ctx["api_logs"],
        turn_steps=ctx["turn_steps"],
        has_code_mutation=ctx.get("has_code_mutation", False),
    )

    if audit_res.verdict == "APPROVE":
        return {"decision": "allow"}

    if execution_num > max_retries or ctx["retry_count"] >= max_retries:
        return {
            "decision": "continue",
            "reason": (
                f"[ESCALATED_HARD_STOP] Cầu dao ngắt mạch đã kích hoạt sau {max_retries} lần cảnh báo "
                "không sửa được vi phạm thực chứng. Khóa toàn bộ quyền tự trị. "
                "Yêu cầu Quản đốc xuất trình báo cáo vi phạm trực tiếp cho Sếp."
            ),
        }

    if audit_res.verdict == "REJECT":
        if getattr(audit_res, "has_mutation_without_test", False):
            return {
                "decision": "continue",
                "reason": (
                    f"{GUARD_MARKER} Phát hiện thao tác sửa/ghi mã nguồn repository nhưng không có lệnh kiểm thử "
                    "(pytest / linter với exit code == 0) đi kèm (Tool-Mutation Balance Violation). "
                    "Yêu cầu chạy test kiểm chứng thực tế trước khi hoàn tất turn!"
                ),
            }
        if getattr(audit_res, "unverified_routing_claims", None):
            claims_repr = ", ".join(f"'{c}'" for c in audit_res.unverified_routing_claims[:3])
            return {
                "decision": "continue",
                "reason": (
                    f"{GUARD_MARKER} Tuyên bố chuyển hướng/routing hoặc lỗi hệ thống ({claims_repr}) "
                    "nhưng không có raw HTTP probe evidence từ CLI (Cosmetic Triad Ban). "
                    "Yêu cầu chạy curl hoặc Invoke-WebRequest để lấy HTTP status thực tế hoặc đính kèm khối `### [EVIDENCE TUPLE]` "
                    "(Target URL, Probe Command, Raw Status Code) trước khi kết luận!"
                ),
            }
        violations_str = "; ".join(audit_res.violations)
        return {
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Phát hiện vi phạm thực chứng: {violations_str}. "
                "Yêu cầu sửa lại câu trả lời kèm bằng chứng thực tế."
            ),
        }

    return {"decision": "allow"}


def evaluate_hook_payload(
    payload: dict[str, Any],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    check_paths: bool = True,
) -> dict[str, str]:
    """Evaluate an Antigravity Stop hook JSON payload dictionary."""
    if not isinstance(payload, dict):
        return {"decision": "allow"}

    if _should_defer_global_hook_to_workspace(payload, __file__):
        return {"decision": "allow"}

    if payload.get("fullyIdle") is False:
        return {"decision": "allow"}

    termination_reason = str(payload.get("terminationReason") or "").strip()
    if termination_reason and termination_reason != "NO_TOOL_CALL":
        return {"decision": "allow"}

    try:
        execution_num = int(payload.get("executionNum") or 0)
    except (TypeError, ValueError):
        execution_num = 0

    if execution_num >= max_retries + 1:
        return {"decision": "allow"}

    transcript_path = payload.get("transcriptPath")
    if not transcript_path or not isinstance(transcript_path, str):
        return {"decision": "allow"}

    steps = parse_transcript(transcript_path)
    if not steps:
        return {"decision": "allow"}

    subagent_flag = is_subagent_session(steps, payload)

    base_dir: Path | None = None
    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list) and workspace_paths:
        first_ws = Path(str(workspace_paths[0]))
        if first_ws.is_dir():
            base_dir = first_ws

    return evaluate_transcript(
        transcript_path,
        base_dir=base_dir,
        max_retries=max_retries,
        execution_num=execution_num,
        termination_reason=termination_reason,
        check_paths=check_paths,
        _preparsed_steps=steps,
        _is_subagent=subagent_flag,
    )


def main() -> None:
    """CLI and Antigravity Stop Hook entry point."""
    result: dict[str, str] = {"decision": "allow"}
    try:
        parser = argparse.ArgumentParser(
            description="Enforce Anti-Hallucination Guard on Stop Hook"
        )
        parser.add_argument("--transcript", "-t", type=str, help="Direct path to transcript.jsonl")
        parser.add_argument("--base-dir", type=str, default="", help="Base workspace directory")
        parser.add_argument(
            "--max-retries",
            type=int,
            default=DEFAULT_MAX_RETRIES,
            help="Circuit breaker max retries",
        )
        parser.add_argument(
            "--check-paths",
            dest="check_paths",
            action="store_true",
            default=True,
            help="Enable strict file path existence checks (default: enabled)",
        )
        parser.add_argument(
            "--no-check-paths",
            dest="check_paths",
            action="store_false",
            help="Disable strict file path existence checks",
        )
        args, _ = parser.parse_known_args()

        if args.transcript:
            result = evaluate_transcript(
                args.transcript,
                base_dir=args.base_dir or None,
                max_retries=args.max_retries,
                check_paths=args.check_paths,
            )
        elif not sys.stdin.isatty():
            raw_input = sys.stdin.read()
            if raw_input and raw_input.strip():
                payload = json.loads(raw_input)
                if isinstance(payload, dict):
                    result = evaluate_hook_payload(
                        payload,
                        max_retries=args.max_retries,
                        check_paths=args.check_paths,
                    )
    except Exception:
        # Failsafe: never break the Antigravity agent lifecycle
        result = {"decision": "allow"}

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
