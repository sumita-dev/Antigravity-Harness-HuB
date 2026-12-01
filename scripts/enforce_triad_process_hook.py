#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# noqa: debug-artifact-file
"""Antigravity 2.0 Lifecycle 'Stop' Hook — Dynamic Triad & SubAgent Process Gate.

Enforces Chief Orchestrator coordination invariants at Stop time using pure Python stdlib:
1. Check 1 (Mandatory SubAgent Delegation — Rule 1.5 / VULN-01A):
   Blocks Root Orchestrator direct mutations on non-exempt repository/project files
   when zero `invoke_subagent` calls were made in the current turn.
   Exempts SubAgent sessions (`Builder`, `Creator`, `QA`), artifact directories (`brain/`),
   Obsidian Second Brain (`Obsidian/`, `wiki/`, `memory/`), and `.brain/`.
2. Reactive Wakeup & Human Gate Preservation (Rules 1.4, 1.8):
   Immediately returns `{"decision": "allow"}` when `fullyIdle is False`, when any
   `invoke_subagent` call is awaiting Reactive Wakeup, or when the latest planner step
   calls `ask_question`.
3. Check 2 (Dynamic Triad Completeness & SubAgent Lifecycle Closure — Rules 1.1, 1.14 / VULN-01B):
   - App Maker (`Builder`/`Maker`/`Coder`/`Implementer`) requires `Code Critic` + `QA Auditor`
     (or `QA Auditor` on explicit Tier-2 / Fast-Track / Hotfix turns).
   - Marketing Creator (`Creator`/`Scriptwriter`/`Copywriter`/`Writer`) requires
     `Web Researcher` + `Compliance Critic`.
   - Any turn with completed `invoke_subagent` calls must invoke
     `manage_subagents(Action="kill_all")` at or after the last `invoke_subagent` step.
4. Circuit Breaker (`max_retries = 2`):
   Allows stop when `executionNum > max_retries` or `[TRIAD-PROCESS-GATE]` count in turn
   reaches `max_retries` to prevent infinite loops.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.parse

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._hook_common import (  # noqa: E402
    ANCHORED_USER_SUBAGENT_PREFIXES,
    SUBAGENT_HEADER_MARKERS,
    USER_REQUEST_BLOCK_RE,
    _extract_message_body,
    _should_defer_global_hook_to_workspace,
    _strip_system_message_envelope,
    extract_message_sender,
    is_external_non_triad_workspace,
    is_subagent_message_step,
    is_subagent_session,
    is_system_hook_feedback_step,
    parse_transcript_with_hydration,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

GUARD_MARKER = "[TRIAD-PROCESS-GATE]"
OTHER_HOOK_MARKERS = (
    GUARD_MARKER,
    "[ANTI-HALLUCINATION-GUARD]",
    "[PRE-HANDOFF-GATE]",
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

EXEMPT_BASENAMES = {
    "_session-handoff.md",
    "_open-questions.md",
    "memory.md",
}

LEARN_APPROVED_META_BASENAMES = {
    "skill.md",
    "gemini.md",
    "agents.md",
    ".gitignore",
}
LEARN_CODE_EXT_RE = re.compile(
    r"\b[\w./\\-]+\.(?:py|pyi|js|jsx|ts|tsx|mjs|cjs|ps1|sh|go|rs)\b",
    re.IGNORECASE,
)

READ_FILE_ERROR_RE = re.compile(
    r"(?:Error:|does\s+not\s+exist|FileNotFoundError|No\s+such\s+file|"
    r"cannot\s+find\s+the\s+path|cannot\s+find\s+the\s+file|"
    r"file\s+not\s+found|is\s+a\s+directory|permission\s+denied)",
    re.IGNORECASE,
)
VERDICT_REJECT_RE = re.compile(
    r"\bverdict[\*_`\"']*\s*[:=][\s\*_`\"']*(?:REJECT|REJECTED|FAIL|FAILED)\b",
    re.IGNORECASE,
)
VERDICT_APPROVE_RE = re.compile(
    r"\bverdict[\*_`\"']*\s*[:=][\s\*_`\"']*(?:APPROVE|APPROVED|PASS|PASSED)\b",
    re.IGNORECASE,
)
_PRIOR_VERDICT_REF_RE = re.compile(
    r"\(\s*[^()\r\n]{0,60}\b(?:prior|previous|earlier|old|former|resolved|fixed|trước\s+đó|vòng\s+trước)\b"
    r"[^()\r\n]{0,40}\bverdict[\*_`\"']*\s*[:=][^()\r\n]*\)",
    re.IGNORECASE,
)

EXEMPT_PATH_SEGMENTS = (
    "/.gemini/antigravity/brain/",
    "/antigravity/brain/",
    "/.brain/",
    "/obsidian/",
    "/wiki/",
    "/memory/",
)

_TEMPLATE_PATH_CHARS = ("<", ">", "*", "{", "}")

REPORT_PATH_KV_RE = re.compile(
    r"(?i)\b(?:report_path|report|báo\s*cáo)\s*[:=]\s*[`\"']?([^\s`\"'\r\n<>*{}]+(?:\.md|\.json|\.txt|\.log|\.html|\.csv))[`\"']?"
)
REPORT_PATH_LINK_RE = re.compile(
    r"\[(?:report|báo\s*cáo|spec)\]\((?:file:///?)?([^\s\)\r\n<>*{}]+(?:\.md|\.json|\.txt|\.log|\.html|\.csv))\)",
    re.IGNORECASE,
)
REPORT_PATH_TOKEN_RE = re.compile(
    r"[`\"']((?:[A-Za-z]:[\\/]|/|(?:\.gemini|brain|\.brain|artifacts)[\\/])[^\s`\"'\r\n<>*{}]+(?:\.md|\.json|\.txt|\.log|\.html|\.csv))[`\"']",
    re.IGNORECASE,
)

DESIGN_REVIEWER_RE = re.compile(
    r"\b(?:design[\s_-]*reviewer|design[\s_-]*critic|architectural[\s_-]*reviewer)\b",
    re.IGNORECASE,
)
CODE_CRITIC_RE = re.compile(
    r"\b(?:code[\s_-]*critic|code[\s_-]*reviewer|critic)\b",
    re.IGNORECASE,
)
COMPLIANCE_CRITIC_RE = re.compile(
    r"\b(?:compliance[\s_-]*critic|policy[\s_-]*critic|compliance[\s_-]*auditor)\b",
    re.IGNORECASE,
)
CONTENT_CRITIC_RE = re.compile(
    r"\b(?:content[\s_-]*critic|content[\s_-]*reviewer|angle[\s_-]*critic)\b",
    re.IGNORECASE,
)
E2E_ENGINEER_RE = re.compile(
    r"\b(?:e2e[\s_-]*engineer|e2e[\s_-]*maker|playwright[\s_-]*engineer)\b",
    re.IGNORECASE,
)
E2E_CRITIC_RE = re.compile(
    r"\b(?:e2e[\s_-]*critic|e2e[\s_-]*reviewer)\b",
    re.IGNORECASE,
)
APP_MAKER_RE = re.compile(
    r"\b(?:builder|maker|coder|implementer|developer|e2e[\s_-]*engineer|"
    r"(?:(?:software|backend|frontend|fullstack|full[\s_-]*stack|app|systems?|platform|devops|ml|ai|data|security|core|lead|principal|senior)[\s_-]+)?engineer)\b",
    re.IGNORECASE,
)
SUBAGENT_MUTATION_REPORT_RE = re.compile(
    r"\b(?:edited|modified|wrote|updated|implemented|patched|created|"
    r"đã\s+(?:sửa|chỉnh\s+sửa|cập\s+nhật|tạo|viết))\b[^\r\n]{0,120}"
    r"\b(?:files?|tệp|modules?|\.(?:py|ts|tsx|js|jsx|go|rs|java|cs))\b",
    re.IGNORECASE,
)
# Excludes Design_Reviewer and Content_Critic to prevent App Triad bypass
EXEC_CRITIC_RE = re.compile(
    r"\b(?:code[\s_-]*critic|compliance[\s_-]*critic|code[\s_-]*reviewer|critic|e2e[\s_-]*critic)\b",
    re.IGNORECASE,
)
QA_AUDITOR_RE = re.compile(
    r"\b(?:qa[\s_-]*auditor|qa|auditor|checker|verifier)\b",
    re.IGNORECASE,
)
WORKSPACE_SYNC_CMD_RE = re.compile(
    r"\b(?:git\s+(?:checkout|merge|cherry-pick|worktree|pull)|sync_workspace_for_qa|sync_qa_branch|sync_qa_workspace)\b",
    re.IGNORECASE,
)
MKT_CREATOR_RE = re.compile(
    r"\b(?:creator|scriptwriter|copywriter|writer)\b",
    re.IGNORECASE,
)
RESEARCHER_RE = re.compile(
    r"\b(?:researcher|web[\s_-]*researcher|scout)\b",
    re.IGNORECASE,
)
ARCHITECT_RE = re.compile(
    r"\b(?:architect|system[\s_-]*architect|solution[\s_-]*architect)\b",
    re.IGNORECASE,
)
TIER2_FAST_TRACK_RE = re.compile(
    r"\b(?:tier[\s_-]*2|fast[\s_-]*track|hotfix)\b",
    re.IGNORECASE,
)
YOU_ARE_LINE_RE = re.compile(r"(?im)^\s*you\s+are\b[^\r\n]*")
FIXED_PREFIX_BLOCK_RE = re.compile(
    r"#\s*FIXED\s+PREFIX:.*?(?=#\s*VARIABLE\s+TASK\s+BRIEF:|\Z)",
    re.IGNORECASE | re.DOTALL,
)
PATCH_FILE_HEADER_RE = re.compile(
    r"(?m)^(?:\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*|(?:\+\+\+|---)\s+[ab]/)([^\r\n]+)"
)
SHELL_MUTATION_RE = re.compile(
    r"(?:\b(?:Set-Content|Out-File|Add-Content|Copy-Item|Move-Item|WriteAllText|WriteAllLines|git\s+apply|tee)\b|"
    r"\bsed\s+-i\b|\bopen\([^)]*['\"][wa]\+?['\"]|\.(?:write_text|write_bytes)\s*\(|"
    r"\bnode\s+(?:-[a-zA-Z]+\s+)*-e\b)",
    re.IGNORECASE,
)
_SHELL_FD_AND_NULL_RE = re.compile(
    r"(?:[12]?>&[12]|>>?\s*(?:/dev/null|\$null|nul\b))",
    re.IGNORECASE,
)
_SHELL_REDIRECT_RE = re.compile(
    r"(?<![-=<>!12])>>?(?!=|&)\s*[\"']?([^\s\"'|;&\r\n]+)"
)
_SHELL_TARGET_FLAG_RE = re.compile(
    r"(?i)(?:-(?:Path|LiteralPath|FilePath|Destination|OutFile)\s+|-o\s+)[\"']?([^\s\"'|;&\r\n]+)"
)
_SHELL_PATH_TOKEN_RE = re.compile(
    r"[\"']([^\"'\r\n]+?\.(?:py|pyi|js|jsx|ts|tsx|json|md|txt|yaml|yml|toml|html|css|ps1|sh|sql|env|cfg|ini|gitignore))[\"']"
    r"|(?:^|\s)((?:[A-Za-z]:[\\/]|[./\\])?[^\s\"'|;&\r\n]+\.(?:py|pyi|js|jsx|ts|tsx|json|md|txt|yaml|yml|toml|html|css|ps1|sh|sql|env|cfg|ini|gitignore))(?=$|\s|[;|&])",
    re.IGNORECASE,
)
_NODE_WRITE_HINT_RE = re.compile(
    r"(?:writeFile|appendFile|copyFile|rename|unlink|rmSync|mkdir|createWriteStream|fs\.)",
    re.IGNORECASE,
)
_SHELL_SEGMENT_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\r?\n)\s*")


SHELL_EXEMPT_PATH_RE = re.compile(
    r"(?:^|[\s\"'\\/])(?:\.brain|brain|scratch|obsidian|wiki|memory)[\\/]",
    re.IGNORECASE,
)
_SHELL_PATH_TRAVERSAL_RE = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_SHELL_GEMINI_EXTERNAL_RE = re.compile(
    r"^(?:[A-Za-z]:[\\/]|/|~[\\/]|(?:\$env:USERPROFILE|\$HOME)[\\/])(?:[^\r\n]*?[\\/])?\.gemini[\\/](?:config|backups|antigravity[\\/]brain)(?:[\\/]|$)",
    re.IGNORECASE,
)
_PS_ANY_ASSIGN_RE = re.compile(
    r"(?<!\w)(\$[A-Za-z_][A-Za-z0-9_]*)\s*(\+?=)\s*([^\r\n;]+)",
)
_PS_SIMPLE_LITERAL_SINGLE_RE = re.compile(r"^'([^'\r\n]+)'$")
_PS_SIMPLE_LITERAL_DOUBLE_RE = re.compile(
    r'^"((?:(?:\$env:USERPROFILE|\$HOME)(?=[\\/]))?[^"$`\r\n]+)"$',
    re.IGNORECASE,
)
_PS_VAR_REF_RE = re.compile(
    r"(?<!\w)(\$(?!env:|home\b|null\b|true\b|false\b)[A-Za-z_][A-Za-z0-9_]*)(?:[\\/][^\s\"'|;&\r\n]+)?",
    re.IGNORECASE,
)
_SHELL_EXTERNAL_DIR_TOKEN_RE = re.compile(
    r"[\"']((?:[A-Za-z]:[\\/]|/|~[\\/]|(?:\$env:USERPROFILE|\$HOME)[\\/])(?:[^\"'\r\n]*?[\\/])?\.gemini[\\/](?:config|backups|antigravity[\\/]brain)(?:[\\/][^\"'\r\n]*)?)[\"']"
    r"|(?:^|\s)((?:[A-Za-z]:[\\/]|/|~[\\/]|(?:\$env:USERPROFILE|\$HOME)[\\/])(?:[^\s\"'|;&\r\n]*?[\\/])?\.gemini[\\/](?:config|backups|antigravity[\\/]brain)(?:[\\/][^\s\"'|;&\r\n]*)?)(?=$|\s|[;|&])",
    re.IGNORECASE,
)


def _is_exempt_shell_target(target: str) -> bool:
    cleaned = target.strip().strip("\"'")
    if not cleaned:
        return False
    if _SHELL_PATH_TRAVERSAL_RE.search(cleaned):
        return False
    if _SHELL_GEMINI_EXTERNAL_RE.search(cleaned):
        return True
    return bool(SHELL_EXEMPT_PATH_RE.search(cleaned)) or is_exempt_orchestrator_path(cleaned)


def _extract_ps_var_assignments(cmd_line: str) -> tuple[dict[str, list[str]], set[str]]:
    """Collect literal string assignments per PowerShell variable and mark dynamic/appended vars tainted."""
    var_map: dict[str, list[str]] = {}
    tainted: set[str] = set()
    for m in _PS_ANY_ASSIGN_RE.finditer(cmd_line):
        var_name = m.group(1).lower()
        op = m.group(2)
        rhs = m.group(3).strip()
        if op == "+=":
            tainted.add(var_name)
            continue
        m_single = _PS_SIMPLE_LITERAL_SINGLE_RE.fullmatch(rhs)
        m_double = _PS_SIMPLE_LITERAL_DOUBLE_RE.fullmatch(rhs) if not m_single else None
        if m_single:
            val = m_single.group(1).strip()
            if val:
                var_map.setdefault(var_name, []).append(val)
            else:
                tainted.add(var_name)
        elif m_double:
            val = m_double.group(1).strip()
            if val:
                var_map.setdefault(var_name, []).append(val)
            else:
                tainted.add(var_name)
        else:
            tainted.add(var_name)
    return var_map, tainted


def _expand_ps_var_target(
    token: str,
    var_map: dict[str, list[str]],
    tainted: set[str],
) -> list[str]:
    """Expand a PowerShell variable target into all assigned literal values (fail-closed if tainted/unknown)."""
    cleaned = token.strip().strip("\"'")
    m = re.match(r"^(\$[A-Za-z_][A-Za-z0-9_]*)([\\/].*)?$", cleaned)
    if not m:
        return [cleaned] if cleaned else []
    var_key = m.group(1).lower()
    if var_key in ("$home",):
        return [cleaned]
    suffix = m.group(2) or ""
    if var_key in tainted:
        return [cleaned]
    assigned = var_map.get(var_key)
    if not assigned:
        return [cleaned]
    return [f"{val.rstrip('/\\')}{suffix}" for val in assigned]


def _is_shell_file_mutation(cmd_line: str) -> bool:
    """Detect direct file-writing patterns inside run_command outside exempt paths (per-segment, no bypass)."""
    if not cmd_line or not cmd_line.strip():
        return False

    var_map, tainted_vars = _extract_ps_var_assignments(cmd_line)

    for seg in _SHELL_SEGMENT_SPLIT_RE.split(cmd_line):
        seg_s = seg.strip()
        if not seg_s:
            continue

        cleaned_for_redir = _SHELL_FD_AND_NULL_RE.sub(" ", seg_s)
        redir_targets = [m.group(1).strip() for m in _SHELL_REDIRECT_RE.finditer(cleaned_for_redir)]

        has_cmd_mut = bool(SHELL_MUTATION_RE.search(seg_s))
        if has_cmd_mut and re.search(r"\bnode\s+(?:-[a-zA-Z]+\s+)*-e\b", seg_s, re.IGNORECASE):
            # Only treat `node -e` as file mutation when writing/modifying files or redirecting
            if not _NODE_WRITE_HINT_RE.search(seg_s) and not redir_targets:
                has_cmd_mut = False

        if not has_cmd_mut and not redir_targets:
            continue

        raw_targets: list[str] = list(redir_targets)
        for m in _SHELL_TARGET_FLAG_RE.finditer(seg_s):
            t = m.group(1).strip()
            if t and t not in raw_targets:
                raw_targets.append(t)
        for m in _SHELL_PATH_TOKEN_RE.finditer(seg_s):
            t = (m.group(1) or m.group(2) or "").strip()
            if t and t not in raw_targets:
                raw_targets.append(t)
        for m in _SHELL_EXTERNAL_DIR_TOKEN_RE.finditer(seg_s):
            t = (m.group(1) or m.group(2) or "").strip()
            if t and t not in raw_targets:
                raw_targets.append(t)
        if has_cmd_mut:
            for m in _PS_VAR_REF_RE.finditer(seg_s):
                prefix_low = seg_s[: m.start()].rstrip(" \"'").lower()
                if prefix_low.endswith(("-value", "-encoding")):
                    continue
                t = m.group(0).strip()
                if t and t not in raw_targets:
                    raw_targets.append(t)

        targets: list[str] = []
        for raw_t in raw_targets:
            for expanded_t in _expand_ps_var_target(raw_t, var_map, tainted_vars):
                if expanded_t and expanded_t not in targets:
                    targets.append(expanded_t)

        # Exempt ONLY when we have explicit target(s) and ALL targets are exempt paths
        if targets and all(_is_exempt_shell_target(t) for t in targets):
            continue
        return True

    return False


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


def _normalize_tool_name(raw_name: Any) -> str:
    """Normalize tool name, stripping optional namespace prefixes like `default_api:`."""
    name = _clean_arg_val(raw_name)
    if ":" in name:
        name = name.rsplit(":", 1)[-1]
    return name.strip()


def parse_transcript(transcript_path: Path | str) -> list[dict[str, Any]]:
    """Parse transcript.jsonl into a list of step dictionaries (hydrating truncated steps from transcript_full.jsonl)."""
    return parse_transcript_with_hydration(transcript_path)


def _is_genuine_user_step(step: dict[str, Any]) -> bool:
    """Return True if step represents a genuine user prompt rather than system/hook injection."""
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


def _is_planner_step(step: dict[str, Any]) -> bool:
    step_type = str(step.get("type") or "")
    role = str(step.get("role") or "")
    return step_type == "PLANNER_RESPONSE" or role in ("assistant", "model")


def is_exempt_orchestrator_path(
    raw_path: str,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Return True if a file path is legitimately writable by Root Orchestrator (artifacts, Obsidian, .brain)."""
    cleaned = _clean_arg_val(raw_path)
    if not cleaned:
        return True

    if cleaned.lower().startswith("file:///"):
        cleaned = cleaned[8:]
    elif cleaned.lower().startswith("file://"):
        cleaned = cleaned[7:]

    cleaned = urllib.parse.unquote(cleaned).strip()
    if not cleaned:
        return True

    expanded = os.path.expanduser(cleaned)
    norm = expanded.replace("\\", "/")
    norm_low = norm.lower()

    basename_low = Path(norm).name.lower()
    if basename_low in EXEMPT_BASENAMES:
        return True

    padded = "/" + norm_low.lstrip("/")
    if any(seg in padded for seg in EXEMPT_PATH_SEGMENTS):
        return True

    if isinstance(payload, dict):
        art_dir = _clean_arg_val(
            payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path")
        )
        if art_dir:
            art_norm = os.path.expanduser(art_dir).replace("\\", "/").rstrip("/").lower()
            if art_norm and (norm_low == art_norm or norm_low.startswith(art_norm + "/")):
                return True

    obs_candidates: list[str] = []
    env_obs = os.environ.get("OBSIDIAN_VAULT_PATH", "").strip()
    if env_obs:
        obs_candidates.append(env_obs)
    try:
        obs_candidates.append(str(Path.home() / "Obsidian"))
    except Exception:
        pass

    for cand in obs_candidates:
        cand_norm = os.path.expanduser(cand).replace("\\", "/").rstrip("/").lower()
        if cand_norm and (norm_low == cand_norm or norm_low.startswith(cand_norm + "/")):
            return True

    return False


def _extract_mutation_paths(tc_name: str, tc_args: dict[str, Any]) -> list[str]:
    """Extract target file paths from a file-mutation tool call."""
    paths: list[str] = []
    for key in ("Path", "path", "TargetFile", "target_file", "FilePath", "file_path", "filename"):
        if key in tc_args:
            val = _clean_arg_val(tc_args.get(key))
            if val and val not in paths:
                paths.append(val)

    if not paths and tc_name in ("apply_patch", "patch_file"):
        patch_body = _clean_arg_val(
            tc_args.get("Patch")
            or tc_args.get("patch")
            or tc_args.get("Diff")
            or tc_args.get("diff")
            or tc_args.get("Content")
            or tc_args.get("content")
        )
        if patch_body:
            for m in PATCH_FILE_HEADER_RE.finditer(patch_body):
                cand = m.group(1).strip()
                if cand and cand not in paths:
                    paths.append(cand)
        if not paths:
            paths.append("<unscoped_patch>")

    return paths


def _extract_step_tool_calls(step: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return normalized `(tool_name, args_dict)` pairs from a step."""
    calls: list[tuple[str, dict[str, Any]]] = []
    raw_calls = step.get("tool_calls")
    if isinstance(raw_calls, list):
        for tc in raw_calls:
            if not isinstance(tc, dict):
                continue
            fn_obj = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            raw_name = tc.get("name") or tc.get("tool") or fn_obj.get("name") or ""
            tc_name = _normalize_tool_name(raw_name)
            raw_args = (
                tc.get("args")
                if "args" in tc
                else tc.get("arguments")
                if "arguments" in tc
                else tc.get("input")
                if "input" in tc
                else tc.get("parameters")
                if "parameters" in tc
                else fn_obj.get("arguments")
            )
            tc_args = _parse_args_dict(raw_args)
            if tc_name:
                calls.append((tc_name, tc_args))
    return calls


def _step_text(step: dict[str, Any]) -> str:
    """Combine output/content fields of a tool or system step."""
    chunks: list[str] = []
    for key in ("content", "output", "stdout", "stderr", "result", "response", "message"):
        val = step.get(key)
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
    embedded = step.get("tool_results") or step.get("tool_responses")
    if isinstance(embedded, list):
        for item in embedded:
            if isinstance(item, dict):
                for key in ("content", "output", "result"):
                    v = item.get(key)
                    if isinstance(v, str) and v.strip():
                        chunks.append(v.strip())
    return "\n".join(chunks)


_SPAWN_JSON_RE = re.compile(
    r"Created\s+the\s+following\s+subagent\s*:\s*(\{.*?\})",
    re.DOTALL | re.IGNORECASE,
)
_CONV_ID_KV_RE = re.compile(
    r'(?:"conversationId"|conversationId)\s*[:=]\s*["\']?([A-Za-z0-9._-]+)["\']?',
    re.IGNORECASE,
)
_SPAWN_INLINE_ID_RE = re.compile(
    r"Created\s+the\s+following\s+subagent\s*:\s*(?:id\s*=\s*)?([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_READ_FILE_HEADER_RE = re.compile(
    r"(?:^|\n)\s*(?:Showing lines |Partial read \()",
)


def _is_spawn_ack_text(text: str) -> bool:
    low = text.lower()
    return (
        "created the following subagent" in low
        or "will send you a message when it has completed" in low
    )


def _extract_spawn_conversation_ids(
    container: dict[str, Any],
    text: str,
    *,
    is_embedded: bool = False,
) -> list[str]:
    """Extract normalized SubAgent conversationId(s) from spawn acknowledgement output."""
    found: list[str] = []

    def _add(raw_id: str) -> None:
        cleaned = raw_id.strip().rstrip(".").lower()
        if cleaned and cleaned not in ("id", "none", "null") and cleaned not in found:
            found.append(cleaned)

    direct = _clean_arg_val(container.get("conversationId") or container.get("conversation_id"))
    if direct:
        _add(direct)

    if not text or (not is_embedded and _READ_FILE_HEADER_RE.search(text)):
        return found

    for match in _SPAWN_JSON_RE.finditer(text):
        try:
            obj = json.loads(match.group(1))
        except Exception:
            obj = None
        if isinstance(obj, dict):
            cid = _clean_arg_val(obj.get("conversationId") or obj.get("conversation_id"))
            if cid:
                _add(cid)

    if not found:
        for match in _CONV_ID_KV_RE.finditer(text):
            _add(match.group(1))

    if not found and "created the following subagent" in text.lower():
        for match in _SPAWN_INLINE_ID_RE.finditer(text):
            _add(match.group(1))

    return found


def _has_wakeup_message_after(
    turn_steps: list[dict[str, Any]],
    inv_idx: int,
    *,
    expected_sender: str | None = None,
) -> bool:
    """Return True if a SubAgent Reactive Wakeup SYSTEM_MESSAGE arrives after `inv_idx`."""
    target_sender = expected_sender.strip().lower() if expected_sender else ""
    for step in turn_steps[inv_idx + 1 :]:
        if not is_subagent_message_step(step):
            continue
        if target_sender:
            sender = extract_message_sender(str(step.get("content") or ""))
            if sender and sender != target_sender:
                continue
        return True
    return False


def _is_invocation_awaiting_wakeup(
    turn_steps: list[dict[str, Any]],
    inv_idx: int,
    inv_seq: int = 0,
    *,
    expected_sender: str | None = None,
    last_kill_pos: tuple[int, int] = (-1, -1),
) -> bool:
    """Determine if an `invoke_subagent` call at `inv_idx` is still awaiting Reactive Wakeup."""
    if last_kill_pos > (inv_idx, inv_seq):
        return False

    inv_step = turn_steps[inv_idx]
    embedded = inv_step.get("tool_results") or inv_step.get("tool_responses")
    has_embedded_result = isinstance(embedded, list) and len(embedded) > 0

    following_steps = turn_steps[inv_idx + 1 :]
    if not following_steps and not has_embedded_result:
        return True

    immediate_texts: list[str] = []
    if has_embedded_result:
        immediate_texts.append(_step_text(inv_step))

    for step in following_steps:
        if _is_planner_step(step):
            break
        s_type = str(step.get("type") or "")
        s_source = str(step.get("source") or "")
        if s_type == "SYSTEM_MESSAGE" or s_source == "SYSTEM":
            break
        txt = _step_text(step)
        if txt:
            immediate_texts.append(txt)

    if not immediate_texts and not _has_wakeup_message_after(
        turn_steps, inv_idx, expected_sender=expected_sender
    ):
        return True

    combined_immediate = "\n".join(immediate_texts)
    if _is_spawn_ack_text(combined_immediate) and not _has_wakeup_message_after(
        turn_steps, inv_idx, expected_sender=expected_sender
    ):
        return True

    return False


def _is_send_message_awaiting_wakeup(
    turn_steps: list[dict[str, Any]],
    sm_idx: int,
    sm_seq: int,
    recipient_id: str,
    subagent_invocations: list[tuple[int, int, dict[str, Any], dict[str, Any]]],
    tracked_send_messages: list[dict[str, Any]],
    last_kill_pos: tuple[int, int],
) -> bool:
    """Return True if a `send_message` continuation paused cleanly to await Reactive Wakeup."""
    if _has_wakeup_message_after(turn_steps, sm_idx, expected_sender=recipient_id):
        return False
    sm_pos = (sm_idx, sm_seq)
    if any((inv_idx, inv_seq) > sm_pos for inv_idx, inv_seq, _, _ in subagent_invocations):
        return False
    if last_kill_pos > sm_pos:
        return False
    if any(
        (om["step_idx"], om["tc_seq"]) > sm_pos
        and _has_wakeup_message_after(turn_steps, om["step_idx"], expected_sender=om["recipient_id"])
        for om in tracked_send_messages
    ):
        return False
    return True


def _parse_optional_int(val: Any) -> int | None:
    """Parse optional integer argument (e.g. StartLine/EndLine) from tool_call args."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    cleaned = _clean_arg_val(val)
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except (TypeError, ValueError):
        return None


def _is_token_report_artifact(path_str: str) -> bool:
    """Return True if a backtick/quote token path looks like a report/artifact rather than repo source or raw data."""
    if not path_str or any(ch in path_str for ch in _TEMPLATE_PATH_CHARS):
        return False
    norm = path_str.replace("\\", "/").lower()
    basename = Path(norm).name.lower()
    ext = Path(norm).suffix.lower()
    if any(seg in norm for seg in ("/raw/", "/raw_data/", "/raw_dumps/")) or norm.startswith(
        ("raw/", "raw_data/", "raw_dumps/")
    ):
        return False
    is_artifact_container = any(
        seg in norm
        for seg in (
            "/.gemini/antigravity/brain/",
            "/antigravity/brain/",
            "/brain/",
            "/.brain/",
            "/scratch/",
            "/artifacts/",
        )
    ) or norm.startswith(("brain/", ".brain/", "scratch/", "artifacts/"))
    if is_artifact_container:
        return ext not in {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".sh", ".ps1"}
    if ext in {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".sh", ".ps1", ".go", ".rs", ".java", ".cs"}:
        return False
    if any(
        seg in norm
        for seg in ("/scripts/", "/harness/", "/tests/", "/plugins/", "/workflows/")
    ) or norm.startswith(("scripts/", "harness/", "tests/", "plugins/", "workflows/")):
        return False
    if re.search(
        r"(?:report|audit|review|verdict|handoff|spec|summary|evidence|critique|qa[_-]|output)",
        basename,
    ):
        return True
    return False


def _is_report_sufficiently_read(
    cand_resolved: Path,
    read_ranges: list[tuple[int | None, int | None]] | None,
    *,
    read_failed: bool = False,
) -> tuple[bool, bool]:
    """Return `(is_read, was_skimmed)` for a candidate report_path.

    If `read_file` failed or was never called, returns `(False, False)`.
    If `read_file` was called without StartLine/EndLine (and did not fail), it is treated as a full read.
    If all calls used StartLine/EndLine covering < 20 lines on a > 30-line file, treat as skimmed.
    """
    if read_failed or not read_ranges:
        return False, False

    has_unbounded_read = any(start is None and end is None for start, end in read_ranges)
    if not cand_resolved.is_file():
        if cand_resolved.parent.exists():
            return False, False
        return True, False

    if has_unbounded_read:
        return True, False

    try:
        total_lines = len(cand_resolved.read_text(encoding="utf-8", errors="ignore").splitlines())
    except OSError:
        return True, False

    if total_lines <= 30:
        return True, False

    for start, end in read_ranges:
        eff_start = start if (start is not None and start >= 1) else 1
        eff_end = min(end, total_lines) if (end is not None and end >= 1) else total_lines
        covered = max(0, eff_end - eff_start + 1)
        if covered >= 20 or covered >= total_lines:
            return True, False

    return False, True


def _resolve_candidate_report_path(raw_path: str, payload: dict[str, Any] | None) -> Path:
    """Resolve a candidate report path, anchoring relative paths to workspacePaths[0] or REPO_ROOT."""
    base_dir = REPO_ROOT
    if isinstance(payload, dict):
        ws_paths = payload.get("workspacePaths") or payload.get("workspace_paths")
        if isinstance(ws_paths, list) and ws_paths and ws_paths[0]:
            base_dir = Path(ws_paths[0]).resolve()
    cleaned = raw_path.strip()
    if cleaned.lower().startswith("file:///"):
        cleaned = cleaned[8:]
    elif cleaned.lower().startswith("file://"):
        cleaned = cleaned[7:]
    cleaned = urllib.parse.unquote(cleaned).strip().replace("\\", "/")
    p = Path(cleaned)
    return p.resolve() if p.is_absolute() else (base_dir / p).resolve()


def classify_subagent_role(tc_args: dict[str, Any]) -> dict[str, Any]:
    """Classify an `invoke_subagent` call primarily via cleaned `(Role, TypeName, AgentName)`."""
    role_str = _clean_arg_val(tc_args.get("Role") or tc_args.get("role"))
    type_name = _clean_arg_val(
        tc_args.get("TypeName") or tc_args.get("type_name") or tc_args.get("SubagentType")
    )
    agent_name = _clean_arg_val(
        tc_args.get("AgentName")
        or tc_args.get("agent_name")
        or tc_args.get("Name")
        or tc_args.get("name")
    )
    prompt_str = _clean_arg_val(tc_args.get("Prompt") or tc_args.get("prompt"))

    parts = [p for p in (role_str, type_name, agent_name) if p]
    if not role_str and not agent_name and prompt_str:
        m = YOU_ARE_LINE_RE.search(prompt_str)
        if m:
            parts.append(m.group(0).strip())

    header_text = " ".join(parts).strip()

    is_design_reviewer = bool(DESIGN_REVIEWER_RE.search(header_text))
    is_content_critic = bool(CONTENT_CRITIC_RE.search(header_text))
    is_compliance_critic = bool(COMPLIANCE_CRITIC_RE.search(header_text))
    is_e2e_engineer = bool(E2E_ENGINEER_RE.search(header_text))
    is_e2e_critic = bool(E2E_CRITIC_RE.search(header_text))
    is_code_critic = bool(CODE_CRITIC_RE.search(header_text)) and not (
        is_design_reviewer or is_content_critic or is_compliance_critic or is_e2e_critic
    )

    # EXEC_CRITIC excludes Design_Reviewer and Content_Critic
    is_exec_critic = (
        bool(EXEC_CRITIC_RE.search(header_text))
        and not is_design_reviewer
        and not is_content_critic
    )

    # Fix-A: if a subagent matches Design_Reviewer (or Code_Critic / Content_Critic / E2E_Critic / Compliance_Critic),
    # it must NOT be classified as is_qa = True even if Role contains the word "Auditor".
    is_critic_or_reviewer = (
        is_design_reviewer
        or is_code_critic
        or is_compliance_critic
        or is_content_critic
        or is_e2e_critic
        or is_exec_critic
    )
    is_qa = bool(QA_AUDITOR_RE.search(header_text)) and not is_critic_or_reviewer
    is_app_maker = (bool(APP_MAKER_RE.search(header_text)) or is_e2e_engineer) and not (is_critic_or_reviewer or is_qa)
    is_mkt_creator = bool(MKT_CREATOR_RE.search(header_text)) and not (is_critic_or_reviewer or is_qa or is_app_maker)
    is_architect = bool(ARCHITECT_RE.search(header_text)) and not (is_critic_or_reviewer or is_qa)
    is_researcher = (not is_critic_or_reviewer) and (
        (type_name.lower() == "research") or bool(RESEARCHER_RE.search(header_text))
    )

    return {
        "role": role_str,
        "type_name": type_name,
        "agent_name": agent_name,
        "header_text": header_text,
        "is_design_reviewer": is_design_reviewer,
        "is_code_critic": is_code_critic,
        "is_compliance_critic": is_compliance_critic,
        "is_content_critic": is_content_critic,
        "is_e2e_engineer": is_e2e_engineer,
        "is_e2e_critic": is_e2e_critic,
        "is_exec_critic": is_exec_critic,
        "is_qa": is_qa,
        "is_app_maker": is_app_maker,
        "is_mkt_creator": is_mkt_creator,
        "is_architect": is_architect,
        "is_researcher": is_researcher,
    }


def _script_ast_calls_triad_workflow(script_src: str) -> bool:
    """Return True only when `script_src` has a real AST call/reference to `run_app_triad` or `run_marketing_triad` (not comments)."""
    if not script_src or not script_src.strip():
        return False
    try:
        tree = compile(
            script_src,
            "<workflow_script>",
            "exec",
            flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
    except SyntaxError:
        return False

    target_fns = {"run_app_triad", "run_marketing_triad"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in target_fns:
                return True
            if isinstance(fn, ast.Attribute) and fn.attr in target_fns:
                return True
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    low = arg.value.replace("\\", "/").lower()
                    if "workflows/app_triad.py" in low or "workflows/marketing_triad.py" in low:
                        return True
    return False


def _is_unclassified_self(role_info: dict[str, Any]) -> bool:
    """Return True when a TypeName='self' subagent has not yet matched any Triad role."""
    return (
        role_info["type_name"].lower() == "self"
        and not (
            role_info["is_app_maker"]
            or role_info["is_e2e_engineer"]
            or role_info["is_mkt_creator"]
            or role_info["is_qa"]
            or role_info["is_code_critic"]
            or role_info["is_compliance_critic"]
            or role_info["is_e2e_critic"]
            or role_info["is_content_critic"]
            or role_info["is_design_reviewer"]
        )
    )


def _build_subagent_registry(
    steps: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[tuple[int, int], dict[str, Any]]]:
    """Map `conversationId` and `(step_idx, tc_seq)` to subagent role metadata across the full transcript."""
    conv_id_to_role: dict[str, dict[str, Any]] = {}
    spawn_step_to_record: dict[tuple[int, int], dict[str, Any]] = {}
    all_spawn_records: list[dict[str, Any]] = []
    pending_spawns: list[dict[str, Any]] = []
    pending_tool_names: list[str] = []

    for g_idx, step in enumerate(steps):
        is_planner = _is_planner_step(step)
        if is_planner:
            pending_spawns.clear()
            pending_tool_names.clear()

        for tc_seq, (tc_name, tc_args) in enumerate(_extract_step_tool_calls(step)):
            pending_tool_names.append(tc_name)
            if tc_name == "invoke_subagent":
                rec: dict[str, Any] = {
                    "role_info": classify_subagent_role(tc_args),
                    "tc_args": tc_args,
                    "spawn_step": g_idx,
                    "tc_seq": tc_seq,
                    "conv_id": "",
                }
                spawn_step_to_record[(g_idx, tc_seq)] = rec
                all_spawn_records.append(rec)
                pending_spawns.append(rec)

        embedded = step.get("tool_results") or step.get("tool_responses")
        if isinstance(embedded, list) and pending_spawns:
            for item in embedded:
                if not isinstance(item, dict):
                    continue
                tr_tool = _normalize_tool_name(
                    item.get("tool_name") or item.get("name") or item.get("tool") or ""
                )
                if tr_tool and tr_tool != "invoke_subagent":
                    continue
                tr_text = "\n".join(
                    str(item.get(k) or "")
                    for k in ("content", "output", "stdout", "result")
                    if isinstance(item.get(k), str) and str(item.get(k)).strip()
                )
                for cid in _extract_spawn_conversation_ids(item, tr_text, is_embedded=True):
                    if pending_spawns:
                        rec = pending_spawns.pop(0)
                        rec["conv_id"] = cid
                        conv_id_to_role[cid] = rec
        elif (
            not is_planner
            and pending_spawns
            and not is_system_hook_feedback_step(step)
            and not is_subagent_message_step(step)
            and str(step.get("type") or "").strip().upper() != "USER_INPUT"
            and str(step.get("source") or "").strip().upper() != "USER_EXPLICIT"
        ):
            step_tool = _normalize_tool_name(
                step.get("tool_name") or step.get("name") or step.get("tool") or ""
            )
            step_txt = _step_text(step)
            has_non_spawn_pending = any(
                tn not in ("invoke_subagent", "update_focus", "update_steps")
                for tn in pending_tool_names
            )
            if (not step_tool or step_tool == "invoke_subagent") and (
                "created the following subagent" in step_txt.lower()
                or step_tool == "invoke_subagent"
                or not has_non_spawn_pending
            ):
                for cid in _extract_spawn_conversation_ids(step, step_txt):
                    if pending_spawns:
                        rec = pending_spawns.pop(0)
                        rec["conv_id"] = cid
                        conv_id_to_role[cid] = rec

        if is_subagent_message_step(step):
            msg_text = _step_text(step)
            if SUBAGENT_MUTATION_REPORT_RE.search(msg_text):
                sender_id = extract_message_sender(msg_text)
                if sender_id and sender_id in conv_id_to_role:
                    rec = conv_id_to_role[sender_id]
                    if _is_unclassified_self(rec["role_info"]):
                        rec["role_info"]["is_app_maker"] = True
                else:
                    prior = [r for r in all_spawn_records if r["spawn_step"] < g_idx]
                    if prior:
                        latest_spawn_step = prior[-1]["spawn_step"]
                        for rec in prior:
                            if rec["spawn_step"] == latest_spawn_step and _is_unclassified_self(
                                rec["role_info"]
                            ):
                                rec["role_info"]["is_app_maker"] = True
                                break

    return conv_id_to_role, spawn_step_to_record


def _downstream_role_key(role_info: dict[str, Any]) -> str | None:
    """Return canonical Rule 1.10 downstream role key, or None if role is not a downstream consumer."""
    if role_info["is_qa"]:
        return "qa"
    if role_info["is_code_critic"]:
        return "code_critic"
    if role_info["is_compliance_critic"]:
        return "compliance_critic"
    if role_info["is_e2e_critic"]:
        return "e2e_critic"
    if role_info["is_content_critic"]:
        return "content_critic"
    if role_info["is_design_reviewer"]:
        return "design_reviewer"
    if role_info["is_mkt_creator"]:
        return "mkt_creator"
    return None


def _check_downstream_handoff_context(
    role_info: dict[str, Any],
    text_payload: str,
    candidate_report_paths: list[str],
    handoff_violations_by_role: dict[str, str],
) -> None:
    """Verify Rule 1.10 downstream handoff references a prior `report_path` in prompt/message text."""
    if not candidate_report_paths:
        return
    rk = _downstream_role_key(role_info)
    if rk is None:
        return
    has_ref = any(
        (rp in text_payload)
        or (rp.replace("\\", "/") in text_payload)
        or (Path(rp).name in text_payload)
        for rp in candidate_report_paths
    )
    if has_ref:
        handoff_violations_by_role.pop(rk, None)
    else:
        role_label = role_info["role"] or "SubAgent"
        handoff_violations_by_role[rk] = (
            f"Prompt của {role_label} chưa tham chiếu report_path từ bước trước ({Path(candidate_report_paths[-1]).name})"
        )


def _record_role_presence_and_pos(
    role_info: dict[str, Any],
    pos: tuple[int, int],
    *,
    allow_checker: bool,
    flags: dict[str, bool],
    last_pos: dict[str, tuple[int, int]],
) -> None:
    """Update Triad role presence flags and latest chronological `(step_idx, tc_seq)` positions."""
    if role_info["is_app_maker"] and not role_info["is_e2e_engineer"]:
        flags["app_maker"] = True
        last_pos["app_maker"] = max(last_pos["app_maker"], pos)
    if role_info["is_e2e_engineer"]:
        flags["e2e_engineer"] = True
        last_pos["e2e_engineer"] = max(last_pos["e2e_engineer"], pos)
    if role_info["is_mkt_creator"]:
        flags["mkt_creator"] = True
        last_pos["mkt_creator"] = max(last_pos["mkt_creator"], pos)
    if not allow_checker:
        return
    if role_info["is_code_critic"]:
        flags["code_critic"] = True
        last_pos["code_critic"] = max(last_pos["code_critic"], pos)
    if role_info["is_compliance_critic"]:
        flags["compliance_critic"] = True
        last_pos["compliance_critic"] = max(last_pos["compliance_critic"], pos)
    if role_info["is_e2e_critic"]:
        flags["e2e_critic"] = True
        last_pos["e2e_critic"] = max(last_pos["e2e_critic"], pos)
    if role_info["is_qa"]:
        flags["qa"] = True
        last_pos["qa"] = max(last_pos["qa"], pos)
    if role_info["is_researcher"]:
        flags["researcher"] = True


def evaluate_transcript(
    transcript_path: Path | str,
    *,
    payload: dict[str, Any] | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    execution_num: int = 0,
    termination_reason: str = "",
) -> dict[str, str]:
    """Evaluate a transcript JSONL file and return the Triad Process Gate decision."""
    eff_payload = payload if isinstance(payload, dict) else {}

    if eff_payload.get("fullyIdle") is False:
        return {"decision": "allow"}

    if termination_reason not in ("", "NO_TOOL_CALL"):
        return {"decision": "allow"}

    if execution_num >= max_retries + 1:
        return {"decision": "allow"}

    steps = parse_transcript(transcript_path)
    if not steps:
        return {"decision": "allow"}

    if is_subagent_session(steps, eff_payload):
        return {"decision": "allow"}

    last_user_idx = -1
    for idx, step in enumerate(steps):
        if _is_genuine_user_step(step):
            last_user_idx = idx

    turn_start_g_idx = last_user_idx + 1 if last_user_idx >= 0 else 0
    turn_steps = steps[turn_start_g_idx:]
    if not turn_steps:
        return {"decision": "allow"}

    conv_id_to_role, spawn_step_to_record = _build_subagent_registry(steps)

    retry_count = 0
    last_planner_step: dict[str, Any] | None = None
    non_exempt_mutations: list[str] = []
    subagent_invocations: list[tuple[int, int, dict[str, Any], dict[str, Any]]] = []
    tracked_send_messages: list[dict[str, Any]] = []
    run_cmd_steps: list[int] = []
    schedule_steps: list[int] = []
    read_file_calls: dict[str, list[tuple[int | None, int | None]]] = {}
    failed_read_paths: set[str] = set()
    pending_read_calls: list[list[str]] = []
    unresolved_rejections: dict[str, dict[str, Any]] = {}
    candidate_report_paths: list[str] = []
    seen_candidate_norms: set[str] = set()
    handoff_required_report_paths: list[str] = []
    seen_handoff_norms: set[str] = set()
    has_subagent_message = False
    handoff_violations_by_role: dict[str, str] = {}
    has_workspace_sync = False
    is_readonly_l1_router = False
    invalid_inline_triad_workflows: list[str] = []
    last_kill_all_pos: tuple[int, int] = (-1, -1)
    last_selective_kill_pos: tuple[int, int] = (-1, -1)
    tier2_text_fragments: list[str] = []

    def _checker_verdict_bucket(r_info: dict[str, Any]) -> str | None:
        if r_info["is_qa"]:
            return "qa"
        if r_info["is_design_reviewer"]:
            return "design_reviewer"
        if (
            r_info["is_code_critic"]
            or r_info["is_compliance_critic"]
            or r_info["is_e2e_critic"]
            or r_info["is_content_critic"]
        ):
            return "critic"
        return None

    if last_user_idx >= 0:
        user_prompt = str(steps[last_user_idx].get("content") or "")
        if user_prompt.strip():
            tier2_text_fragments.append(user_prompt)

    for step_idx, step in enumerate(turn_steps):
        g_idx = turn_start_g_idx + step_idx
        is_planner = _is_planner_step(step)
        content = str(step.get("content") or "")
        reason = str(step.get("reason") or "")
        message = str(step.get("message") or "")

        step_type_u = str(step.get("type") or "").strip().upper()
        step_src_u = str(step.get("source") or "").strip().upper()
        if (
            is_system_hook_feedback_step(step)
            or step_type_u == "SYSTEM_MESSAGE"
            or step_src_u in ("SYSTEM", "SYSTEM_SDK", "HOST", "HOOK")
        ):
            combined_meta = f"{content}\n{reason}\n{message}"
            if "[AUTO-SKILL-ROUTER]" in combined_meta and "triad=Read-Only / L1 Analysis" in combined_meta:
                is_readonly_l1_router = True
        if is_system_hook_feedback_step(step):
            combined_meta = f"{content}\n{reason}\n{message}"
            if GUARD_MARKER in combined_meta:
                retry_count += 1
        if is_planner:
            last_planner_step = step
            pending_read_calls.clear()

        step_tcs = _extract_step_tool_calls(step)
        step_read_by_tc_idx: dict[int, list[str]] = {}
        for tc_seq, (tc_name, tc_args) in enumerate(step_tcs):
            if tc_name in ("run_command", "bash", "execute_command", "shell", "run_terminal_cmd", "cmd"):
                run_cmd_steps.append(step_idx)
                cmd_line = _clean_arg_val(tc_args.get("CommandLine") or tc_args.get("command") or "")
                if WORKSPACE_SYNC_CMD_RE.search(cmd_line):
                    has_workspace_sync = True
                if _is_shell_file_mutation(cmd_line) and "<shell_mutation>" not in non_exempt_mutations:
                    non_exempt_mutations.append("<shell_mutation>")
            elif tc_name in ("sync_workspace_for_qa", "sync_qa_branch", "sync_qa_workspace"):
                has_workspace_sync = True
            elif tc_name == "schedule":
                schedule_steps.append(step_idx)
            elif tc_name in ("read_file", "view_file", "read_text_file", "read_multiple_files") or tc_name.endswith((":read_file", ":read_text_file", ":view_file")):
                start_line = _parse_optional_int(
                    tc_args.get("StartLine") or tc_args.get("start_line") or tc_args.get("startLine")
                )
                end_line = _parse_optional_int(
                    tc_args.get("EndLine") or tc_args.get("end_line") or tc_args.get("endLine")
                )
                this_call_norms: list[str] = []
                for key in ("Path", "path", "TargetFile", "target_file", "FilePath", "file_path", "filename"):
                    val = _clean_arg_val(tc_args.get(key))
                    if val:
                        resolved = _resolve_candidate_report_path(val, eff_payload)
                        r_norm = resolved.as_posix().lower()
                        read_file_calls.setdefault(r_norm, []).append(
                            (start_line, end_line)
                        )
                        this_call_norms.append(r_norm)
                for list_key in ("files", "paths", "TargetFiles"):
                    val_list = tc_args.get(list_key)
                    if isinstance(val_list, list):
                        for item in val_list:
                            item_str = _clean_arg_val(item)
                            if item_str:
                                resolved = _resolve_candidate_report_path(item_str, eff_payload)
                                r_norm = resolved.as_posix().lower()
                                read_file_calls.setdefault(r_norm, []).append(
                                    (start_line, end_line)
                                )
                                this_call_norms.append(r_norm)
                if this_call_norms:
                    step_read_by_tc_idx[tc_seq] = this_call_norms
                    pending_read_calls.append(this_call_norms)
            elif tc_name in MUTATION_TOOL_NAMES:
                if "design_reviewer" in unresolved_rejections:
                    unresolved_rejections["design_reviewer"]["remediated"] = True
                for p in _extract_mutation_paths(tc_name, tc_args):
                    if not is_exempt_orchestrator_path(p, eff_payload):
                        if p not in non_exempt_mutations:
                            non_exempt_mutations.append(p)
            elif tc_name == "run_workflow":
                inline_script = _clean_arg_val(tc_args.get("Script") or tc_args.get("script") or "")
                script_path_val = _clean_arg_val(
                    tc_args.get("ScriptPath") or tc_args.get("script_path") or ""
                )
                if inline_script and not script_path_val:
                    if not _script_ast_calls_triad_workflow(inline_script):
                        desc = _clean_arg_val(tc_args.get("Description") or tc_args.get("description") or "inline_script")
                        invalid_inline_triad_workflows.append(desc)
            elif tc_name == "invoke_subagent":
                rec = spawn_step_to_record.get((g_idx, tc_seq))
                if rec is None:
                    rec = {
                        "role_info": classify_subagent_role(tc_args),
                        "tc_args": tc_args,
                        "spawn_step": g_idx,
                        "tc_seq": tc_seq,
                        "conv_id": "",
                    }
                subagent_invocations.append((step_idx, tc_seq, tc_args, rec))
                r_info = rec["role_info"]
                if r_info["is_app_maker"] or r_info["is_e2e_engineer"] or r_info["is_mkt_creator"]:
                    for rej_entry in unresolved_rejections.values():
                        rej_entry["remediated"] = True
                elif (r_info["is_researcher"] or r_info.get("is_architect")) and "design_reviewer" in unresolved_rejections:
                    unresolved_rejections["design_reviewer"]["remediated"] = True
                prompt_val = _clean_arg_val(tc_args.get("Prompt") or tc_args.get("prompt"))
                _check_downstream_handoff_context(
                    rec["role_info"],
                    prompt_val,
                    handoff_required_report_paths,
                    handoff_violations_by_role,
                )
            elif tc_name == "send_message":
                recipient_id = _clean_arg_val(
                    tc_args.get("Recipient") or tc_args.get("recipient")
                ).lower()
                msg_val = _clean_arg_val(tc_args.get("Message") or tc_args.get("message"))
                target_rec = conv_id_to_role.get(recipient_id)
                if target_rec is not None:
                    tracked_send_messages.append({
                        "step_idx": step_idx,
                        "tc_seq": tc_seq,
                        "recipient_id": recipient_id,
                        "message": msg_val,
                        "role_info": target_rec["role_info"],
                        "tc_args": target_rec["tc_args"],
                    })
                    tr_info = target_rec["role_info"]
                    if tr_info["is_app_maker"] or tr_info["is_e2e_engineer"] or tr_info["is_mkt_creator"]:
                        for rej_entry in unresolved_rejections.values():
                            rej_entry["remediated"] = True
                    elif (tr_info["is_researcher"] or tr_info.get("is_architect")) and "design_reviewer" in unresolved_rejections:
                        unresolved_rejections["design_reviewer"]["remediated"] = True
                    _check_downstream_handoff_context(
                        target_rec["role_info"],
                        msg_val,
                        handoff_required_report_paths,
                        handoff_violations_by_role,
                    )
            elif tc_name == "manage_subagents":
                action_val = _clean_arg_val(tc_args.get("Action") or tc_args.get("action")).lower()
                if action_val == "kill_all":
                    last_kill_all_pos = (step_idx, tc_seq)
                elif action_val == "kill":
                    conv_ids = tc_args.get("ConversationIds") or tc_args.get("conversation_ids")
                    if isinstance(conv_ids, str) and conv_ids.strip():
                        try:
                            conv_ids = json.loads(conv_ids)
                        except Exception:
                            conv_ids = [conv_ids]
                    if isinstance(conv_ids, list) and any(_clean_arg_val(cid) for cid in conv_ids):
                        last_selective_kill_pos = (step_idx, tc_seq)

        embedded_tr = step.get("tool_results") or step.get("tool_responses")
        if isinstance(embedded_tr, list) and pending_read_calls:
            for idx_r, tr in enumerate(embedded_tr):
                if not isinstance(tr, dict):
                    continue
                tr_tool = _normalize_tool_name(
                    tr.get("tool_name") or tr.get("name") or tr.get("tool") or ""
                )
                matched_norms: list[str] = []
                if idx_r in step_read_by_tc_idx and (
                    not tr_tool
                    or tr_tool in ("read_file", "view_file", "read_text_file", "read_multiple_files")
                ):
                    matched_norms = step_read_by_tc_idx[idx_r]
                elif (
                    tr_tool in ("read_file", "view_file", "read_text_file", "read_multiple_files")
                    and pending_read_calls
                ):
                    matched_norms = pending_read_calls.pop(0)
                if matched_norms:
                    tr_out = "\n".join(
                        str(tr.get(k) or "")
                        for k in ("content", "output", "result", "stderr")
                        if isinstance(tr.get(k), str)
                    )
                    if READ_FILE_ERROR_RE.search(tr_out):
                        failed_read_paths.update(matched_norms)
                    else:
                        failed_read_paths.difference_update(matched_norms)
            pending_read_calls.clear()
        elif (
            not is_planner
            and pending_read_calls
            and not is_system_hook_feedback_step(step)
            and not is_subagent_message_step(step)
            and str(step.get("type") or "").strip().upper() != "USER_INPUT"
            and str(step.get("source") or "").strip().upper() != "USER_EXPLICIT"
        ):
            step_read_tool = _normalize_tool_name(
                step.get("tool_name") or step.get("name") or step.get("tool") or ""
            )
            if not step_read_tool or step_read_tool in (
                "read_file",
                "view_file",
                "read_text_file",
                "read_multiple_files",
            ):
                matched_norms = pending_read_calls.pop(0)
                step_out = _step_text(step)
                if READ_FILE_ERROR_RE.search(step_out):
                    failed_read_paths.update(matched_norms)
                else:
                    failed_read_paths.difference_update(matched_norms)

        s_text = f"{content}\n{_step_text(step)}"
        if is_subagent_message_step(step):
            has_subagent_message = True

            sender_id = extract_message_sender(content)
            msg_role_info: dict[str, Any] | None = None
            if sender_id and sender_id in conv_id_to_role:
                msg_role_info = conv_id_to_role[sender_id]["role_info"]
            else:
                prior_events: list[tuple[tuple[int, int], dict[str, Any]]] = [
                    ((inv_i, inv_s), r["role_info"])
                    for inv_i, inv_s, _, r in subagent_invocations
                    if inv_i < step_idx
                ]
                prior_events.extend(
                    ((sm["step_idx"], sm["tc_seq"]), sm["role_info"])
                    for sm in tracked_send_messages
                    if sm["step_idx"] < step_idx
                )
                if prior_events:
                    prior_events.sort(key=lambda item: item[0])
                    msg_role_info = prior_events[-1][1]

            if msg_role_info is not None:
                v_bucket = _checker_verdict_bucket(msg_role_info)
                if v_bucket is not None:
                    msg_body = _extract_message_body(_strip_system_message_envelope(content))
                    verdict_scan_body = _PRIOR_VERDICT_REF_RE.sub(" ", msg_body)
                    rej_matches = list(VERDICT_REJECT_RE.finditer(verdict_scan_body))
                    app_matches = list(VERDICT_APPROVE_RE.finditer(verdict_scan_body))
                    last_rej = rej_matches[-1] if rej_matches else None
                    last_app = app_matches[-1] if app_matches else None
                    is_rej_verdict = last_rej is not None and (
                        last_app is None or last_rej.start() > last_app.start()
                    )
                    is_app_verdict = last_app is not None and (
                        last_rej is None or last_app.start() > last_rej.start()
                    )
                    if is_rej_verdict:
                        prev_cnt = int(unresolved_rejections.get(v_bucket, {}).get("count", 0))
                        unresolved_rejections[v_bucket] = {
                            "role": msg_role_info["role"] or v_bucket,
                            "remediated": False,
                            "count": prev_cnt + 1,
                            "rejected_at_step": step_idx,
                        }
                    elif is_app_verdict:
                        if v_bucket in unresolved_rejections:
                            rej_entry = unresolved_rejections[v_bucket]
                            can_clear = bool(rej_entry.get("remediated"))
                            if not can_clear and v_bucket == "qa":
                                rej_step = int(rej_entry.get("rejected_at_step", -1))
                                has_fresh_qa_rerun = any(
                                    rej_step < inv_i < step_idx and r["role_info"]["is_qa"]
                                    for inv_i, _, _, r in subagent_invocations
                                ) or any(
                                    rej_step < sm["step_idx"] < step_idx and sm["role_info"]["is_qa"]
                                    for sm in tracked_send_messages
                                )
                                can_clear = has_fresh_qa_rerun
                            if can_clear:
                                unresolved_rejections.pop(v_bucket, None)

            is_msg_from_research = bool(
                msg_role_info is not None
                and msg_role_info.get("type_name", "").lower() == "research"
            )

            def _add_candidate_report(raw_cand: str, *, explicit: bool) -> None:
                cand_clean = raw_cand.strip()
                if not cand_clean or any(ch in cand_clean for ch in _TEMPLATE_PATH_CHARS):
                    return
                cand_resolved = _resolve_candidate_report_path(cand_clean, eff_payload)
                cand_key = cand_resolved.as_posix().lower()
                if explicit or cand_resolved.is_file() or not is_msg_from_research:
                    if cand_key not in seen_candidate_norms:
                        seen_candidate_norms.add(cand_key)
                        candidate_report_paths.append(cand_clean)
                if explicit or cand_resolved.is_file():
                    if cand_key not in seen_handoff_norms:
                        seen_handoff_norms.add(cand_key)
                        handoff_required_report_paths.append(cand_clean)

            for regex in (REPORT_PATH_KV_RE, REPORT_PATH_LINK_RE):
                for match in regex.finditer(s_text):
                    _add_candidate_report(match.group(1), explicit=True)
            for match in REPORT_PATH_TOKEN_RE.finditer(s_text):
                cand_path = match.group(1).strip()
                if cand_path and _is_token_report_artifact(cand_path):
                    _add_candidate_report(cand_path, explicit=False)

        step_tool = _normalize_tool_name(step.get("tool") or step.get("name") or "")
        if step_tool in MUTATION_TOOL_NAMES:
            for p in _extract_mutation_paths(step_tool, step):
                if not is_exempt_orchestrator_path(p, eff_payload) and p not in non_exempt_mutations:
                    non_exempt_mutations.append(p)

    # Exemption (d): Last PLANNER_RESPONSE invokes ask_question (Human Gate / Intent Alignment)
    if last_planner_step is not None:
        last_calls = _extract_step_tool_calls(last_planner_step)
        if any(name == "ask_question" for name, _ in last_calls):
            return {"decision": "allow"}

    # Escalation marker check: if [ESCALATED_HARD_STOP] already appeared in a genuine system hook feedback step, allow turn closure
    has_escalated_hard_stop = any(
        is_system_hook_feedback_step(s)
        and "[ESCALATED_HARD_STOP]"
        in f"{s.get('content') or ''}\n{s.get('reason') or ''}\n{s.get('message') or ''}\n{s.get('system_instruction') or ''}"
        for s in turn_steps
    )
    if has_escalated_hard_stop:
        return {"decision": "allow"}

    def _finalize_violation(violation: dict[str, str]) -> dict[str, str]:
        """Apply circuit breaker guard ONLY when a real violation exists; emit [ESCALATED_HARD_STOP] before allowing closure."""
        if execution_num > max_retries or retry_count >= max_retries:
            return {
                "decision": "continue",
                "reason": (
                    f"[ESCALATED_HARD_STOP] Cầu dao ngắt mạch Dynamic Triad đã kích hoạt sau {max_retries} lần cảnh báo. "
                    "Khóa toàn bộ quyền tự trị. Yêu cầu Quản đốc xuất trình báo cáo vi phạm trực tiếp cho Sếp."
                ),
            }
        return violation

    # Approved /learn customization exemption: anchor to genuine Artifact Proceed approval on learning_proposal.md
    turn_user_text = str(steps[last_user_idx].get("content") or "") if last_user_idx >= 0 else ""
    raw_combined_user_text = f"{turn_user_text}\n{eff_payload.get('lastUserInput') or ''}"
    combined_user_text = raw_combined_user_text.lower()
    inner_user_reqs = "\n".join(
        m.group(1) for m in USER_REQUEST_BLOCK_RE.finditer(raw_combined_user_text)
    )
    non_header_lines = "\n".join(
        ln
        for ln in raw_combined_user_text.splitlines()
        if "comments on artifact uri:" not in ln.lower()
        and "the user has approved this document" not in ln.lower()
    )
    is_learn_approved_turn = (
        "comments on artifact uri:" in combined_user_text
        and "learning_proposal.md" in combined_user_text
        and "the user has approved this document" in combined_user_text
        and not LEARN_CODE_EXT_RE.search(inner_user_reqs)
        and not LEARN_CODE_EXT_RE.search(non_header_lines)
    )
    learn_mutations_meta_only = all(
        Path(p.replace("\\", "/")).name.lower() in LEARN_APPROVED_META_BASENAMES
        for p in non_exempt_mutations
    )
    if (
        is_learn_approved_turn
        and len(subagent_invocations) == 0
        and len(tracked_send_messages) == 0
        and bool(non_exempt_mutations)
        and learn_mutations_meta_only
    ):
        return {"decision": "allow"}

    # Check 1 (VULN-01A): Direct code/project file mutation by Root Orchestrator without valid Maker delegation.
    # Never exempt direct Root Orchestrator edits via a random research subagent or non-Triad inline run_workflow (T21).
    has_valid_maker_delegation = any(
        rec["role_info"]["is_app_maker"]
        or rec["role_info"]["is_e2e_engineer"]
        or rec["role_info"]["is_mkt_creator"]
        for _, _, _, rec in subagent_invocations
    ) or any(
        sm["role_info"]["is_app_maker"]
        or sm["role_info"]["is_e2e_engineer"]
        or sm["role_info"]["is_mkt_creator"]
        for sm in tracked_send_messages
    )
    if non_exempt_mutations and not has_valid_maker_delegation:
        sample = ", ".join(Path(p).name if p != "<unscoped_patch>" else p for p in non_exempt_mutations[:3])
        wf_extra = ""
        if invalid_inline_triad_workflows:
            wf_extra = (
                " Lưu ý: lệnh `run_workflow` inline không gọi quy trình Triad hợp lệ "
                "(`run_app_triad`/`run_marketing_triad`)."
            )
        return _finalize_violation({
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.5 (Mandatory SubAgent Delegation): "
                f"Quản đốc đã trực tiếp chỉnh sửa tệp dự án ({sample}) mà không phân quyền "
                "qua SubAgent Maker/Builder/Creator hợp lệ (không thể lách bằng subagent research). "
                "Yêu cầu thực thi đúng chu trình Dynamic Triad "
                f"(Maker -> Critic -> QA Auditor) và dọn dẹp bằng `manage_subagents(Action='kill_all')`.{wf_extra}"
            ),
        })

    # Reactive Wakeup Gate (Rule 1.8) & run_workflow auto-closure (Rule 1.14)
    if len(subagent_invocations) == 0 and len(tracked_send_messages) == 0:
        return {"decision": "allow"}

    max_kill_pos = max(last_kill_all_pos, last_selective_kill_pos)
    if any(
        _is_invocation_awaiting_wakeup(
            turn_steps,
            inv_idx,
            inv_seq,
            expected_sender=rec.get("conv_id") or None,
            last_kill_pos=max_kill_pos,
        )
        for inv_idx, inv_seq, _, rec in subagent_invocations
    ):
        return {"decision": "allow"}

    if any(
        _is_send_message_awaiting_wakeup(
            turn_steps,
            sm["step_idx"],
            sm["tc_seq"],
            sm["recipient_id"],
            subagent_invocations,
            tracked_send_messages,
            max_kill_pos,
        )
        for sm in tracked_send_messages
    ):
        return {"decision": "allow"}

    # Check 2 (VULN-01B): Completed SubAgent Triad completeness & Rule 1.14 kill_all closure
    classified = [rec["role_info"] for _, _, _, rec in subagent_invocations]
    flags: dict[str, bool] = {
        "app_maker": False,
        "e2e_engineer": False,
        "mkt_creator": False,
        "code_critic": False,
        "compliance_critic": False,
        "e2e_critic": False,
        "qa": False,
        "researcher": False,
    }
    last_pos: dict[str, tuple[int, int]] = {
        "app_maker": (-1, -1),
        "e2e_engineer": (-1, -1),
        "mkt_creator": (-1, -1),
        "code_critic": (-1, -1),
        "compliance_critic": (-1, -1),
        "e2e_critic": (-1, -1),
        "qa": (-1, -1),
    }

    for inv_idx, inv_seq, _, rec in subagent_invocations:
        _record_role_presence_and_pos(
            rec["role_info"],
            (inv_idx, inv_seq),
            allow_checker=True,
            flags=flags,
            last_pos=last_pos,
        )

    active_send_roles: list[dict[str, Any]] = []
    active_send_pairs: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for sm in tracked_send_messages:
        replied = _has_wakeup_message_after(
            turn_steps, sm["step_idx"], expected_sender=sm["recipient_id"]
        )
        _record_role_presence_and_pos(
            sm["role_info"],
            (sm["step_idx"], sm["tc_seq"]),
            allow_checker=replied,
            flags=flags,
            last_pos=last_pos,
        )
        is_maker_sm = (
            sm["role_info"]["is_app_maker"]
            or sm["role_info"]["is_e2e_engineer"]
            or sm["role_info"]["is_mkt_creator"]
        )
        if replied or is_maker_sm:
            active_send_roles.append(sm["role_info"])
            active_send_pairs.append((sm["step_idx"], sm["tc_args"], sm["role_info"]))

    has_app_maker = flags["app_maker"]
    has_e2e_engineer = flags["e2e_engineer"]
    has_mkt_creator = flags["mkt_creator"]
    has_code_critic = flags["code_critic"]
    has_compliance_critic = flags["compliance_critic"]
    has_e2e_critic = flags["e2e_critic"]
    has_qa = flags["qa"]
    has_researcher = flags["researcher"]

    is_tier2 = bool(TIER2_FAST_TRACK_RE.search("\n".join(tier2_text_fragments)))

    subagent_texts_for_learn: list[str] = []
    for _, _, tc_args, _ in subagent_invocations:
        subagent_texts_for_learn.append(
            _clean_arg_val(tc_args.get("Prompt") or tc_args.get("prompt") or "")
        )
    for sm in tracked_send_messages:
        subagent_texts_for_learn.append(
            _clean_arg_val(sm["tc_args"].get("Message") or sm["tc_args"].get("message") or "")
        )
    for s in turn_steps:
        if is_subagent_message_step(s):
            subagent_texts_for_learn.append(
                _extract_message_body(_strip_system_message_envelope(str(s.get("content") or "")))
            )
    learn_subagent_no_code_refs = not any(
        LEARN_CODE_EXT_RE.search(txt) for txt in subagent_texts_for_learn if txt
    )
    is_learn_subagent_meta_only = (
        is_learn_approved_turn
        and learn_mutations_meta_only
        and learn_subagent_no_code_refs
    )

    missing_roles: list[str] = []
    if has_app_maker and not is_learn_subagent_meta_only:
        if not is_tier2 and not has_code_critic:
            missing_roles.append("Code Critic")
        if not has_qa:
            missing_roles.append("QA Auditor")

    if has_e2e_engineer:
        if not (has_e2e_critic or has_qa):
            missing_roles.append("E2E Critic hoặc QA Auditor")

    if has_mkt_creator:
        if not has_researcher:
            missing_roles.append("Web Researcher")
        if not has_compliance_critic:
            missing_roles.append("Compliance Critic")

    has_browser_invocation = any(
        tc_name == "invoke_subagent"
        and _clean_arg_val(tc_args.get("TypeName") or tc_args.get("type_name")).lower() == "browser"
        for step in steps
        for tc_name, tc_args in _extract_step_tool_calls(step)
    )
    non_browser_activity_positions: list[tuple[int, int]] = [
        (inv_idx, inv_seq)
        for inv_idx, inv_seq, tc_args, _ in subagent_invocations
        if _clean_arg_val(tc_args.get("TypeName") or tc_args.get("type_name")).lower() != "browser"
    ]
    non_browser_activity_positions.extend(
        (sm["step_idx"], sm["tc_seq"])
        for sm in tracked_send_messages
        if sm["role_info"]["type_name"].lower() != "browser"
    )
    if non_browser_activity_positions:
        last_non_browser_activity_pos = max(non_browser_activity_positions)
        effective_kill_pos = (
            max(last_kill_all_pos, last_selective_kill_pos)
            if has_browser_invocation
            else last_kill_all_pos
        )
        kill_all_missing = effective_kill_pos < last_non_browser_activity_pos
    else:
        kill_all_missing = False

    # Check 2b (BUG-08): Chronological ordering (post-QA/Critic Maker mutations),
    # Rule 1.9 (Explicit Model Tiering), and Rule 1.8 (schedule timer alongside SubAgent)
    unreviewed_maker_violations: list[str] = []
    last_app_maker_pos = last_pos["app_maker"]
    last_e2e_eng_pos = last_pos["e2e_engineer"]
    last_code_critic_pos = last_pos["code_critic"]
    last_compliance_critic_pos = last_pos["compliance_critic"]
    last_e2e_critic_pos = last_pos["e2e_critic"]
    last_qa_pos = last_pos["qa"]
    last_mkt_creator_pos = last_pos["mkt_creator"]

    if (
        last_app_maker_pos >= (0, 0)
        and not missing_roles
        and not (
            is_learn_subagent_meta_only
            and last_code_critic_pos == (-1, -1)
            and last_qa_pos == (-1, -1)
        )
    ):
        if (not is_tier2 and last_code_critic_pos < last_app_maker_pos) or (
            last_qa_pos < last_app_maker_pos
        ):
            unreviewed_maker_violations.append(
                "Vi phạm thứ tự Dynamic Triad (Rule 1.1): Lần gọi Builder/Maker cuối cùng diễn ra SAU Critic/QA Auditor và chưa được thẩm định lại"
            )
    if last_e2e_eng_pos >= (0, 0) and not missing_roles:
        if last_e2e_critic_pos < last_e2e_eng_pos and last_qa_pos < last_e2e_eng_pos:
            unreviewed_maker_violations.append(
                "Vi phạm thứ tự Dynamic Triad E2E: Lần gọi E2E Engineer cuối cùng diễn ra SAU E2E Critic/QA Auditor và chưa được kiểm thử lại"
            )
    if last_mkt_creator_pos >= (0, 0) and not missing_roles:
        if last_compliance_critic_pos < last_mkt_creator_pos:
            unreviewed_maker_violations.append(
                "Vi phạm thứ tự Dynamic Marketing Triad (Mục 2): Lần gọi Creator cuối cùng diễn ra SAU Compliance Critic và chưa được thẩm định lại"
            )

    has_any_maker_or_mutation = bool(
        non_exempt_mutations or has_app_maker or has_e2e_engineer or has_mkt_creator
    )
    all_invocations_research = bool(subagent_invocations) and all(
        _clean_arg_val(tc_args.get("TypeName") or tc_args.get("type_name")).lower() == "research"
        for _, _, tc_args, _ in subagent_invocations
    )
    is_readonly_l1_turn = (not has_any_maker_or_mutation) and (
        is_readonly_l1_router or all_invocations_research
    )

    model_tier_violations_by_role: dict[str, str] = {}
    sandbox_violations_by_role: dict[str, str] = {}
    for (_, _, tc_args, rec) in subagent_invocations:
        c = rec["role_info"]
        model_val = _clean_arg_val(tc_args.get("Model") or tc_args.get("model")).lower()
        type_val = _clean_arg_val(tc_args.get("TypeName") or tc_args.get("type_name")).lower()
        is_deep_critic = (
            c["is_code_critic"]
            or c["is_design_reviewer"]
            or c["is_compliance_critic"]
            or c["is_content_critic"]
            or c["is_e2e_critic"]
        )
        # Live Bug #1 fix: Read-Only L1 Analysis research auditors (e.g. Security Auditor / Architecture Auditor
        # with TypeName="research" and zero code mutations/makers) are NOT Build Triad QA Auditors.
        is_build_qa = c["is_qa"] and not (is_readonly_l1_turn and type_val == "research")
        rk = (
            "qa"
            if is_build_qa
            else "code_critic"
            if c["is_code_critic"]
            else "design_reviewer"
            if c["is_design_reviewer"]
            else "compliance_critic"
            if c["is_compliance_critic"]
            else "content_critic"
            if c["is_content_critic"]
            else "e2e_critic"
            if c["is_e2e_critic"]
            else (c["role"] or "other").lower()
        )
        if is_deep_critic:
            if type_val in ("", "self"):
                role_label = c["role"] or "Critic/Reviewer"
                bad_type = (
                    f"TypeName='{type_val}'"
                    if type_val
                    else "thiếu TypeName (mặc định không cô lập)"
                )
                sandbox_violations_by_role[rk] = (
                    f"Vi phạm phân quyền Sandbox: Cấm dùng {bad_type} cho {role_label} "
                    "(bắt buộc dùng TypeName='research' hoặc subagent read-only)"
                )
            else:
                sandbox_violations_by_role.pop(rk, None)
        if is_build_qa:
            if model_val in ("", "inherit", "pro"):
                role_label = c["role"] or "QA Auditor"
                bad_model = (
                    f"Model='{model_val}'"
                    if model_val
                    else "thiếu Model (mặc định inherit)"
                )
                model_tier_violations_by_role[rk] = (
                    f"Vi phạm Quy tắc 1.9 (Explicit Model Tiering): Cấm dùng {bad_model} cho {role_label} "
                    "(bắt buộc dùng Model='flash' hoặc 'flash_lite')"
                )
            else:
                model_tier_violations_by_role.pop(rk, None)
        elif is_deep_critic:
            if model_val in ("flash", "flash_lite"):
                role_label = c["role"] or "Critic"
                model_tier_violations_by_role[rk] = (
                    f"Vi phạm Quy tắc 1.9 (Explicit Model Tiering): Cấm dùng Model='{model_val}' cho {role_label} (phải dùng Model='inherit')"
                )
            else:
                model_tier_violations_by_role.pop(rk, None)
    model_tier_violations = list(model_tier_violations_by_role.values())
    sandbox_violations = list(sandbox_violations_by_role.values())
    missing_handoff_context_violations = list(handoff_violations_by_role.values())

    schedule_violations: list[str] = []
    all_subagent_step_indices = [idx for idx, _, _, _ in subagent_invocations] + [
        sm["step_idx"] for sm in tracked_send_messages
    ]
    first_subagent_idx = min(all_subagent_step_indices) if all_subagent_step_indices else None
    for sched_idx in schedule_steps:
        if first_subagent_idx is not None:
            if sched_idx < first_subagent_idx:
                if any(rc_idx <= sched_idx for rc_idx in run_cmd_steps):
                    continue
                else:
                    schedule_violations.append(
                        "Vi phạm Quy tắc 1.8 (Zero-Polling): Cấm gọi `schedule` timer khi không có tiến trình chạy ngầm qua `run_command`"
                    )
                    break
            else:
                has_recent_run_cmd = any(rc_idx in (sched_idx, sched_idx - 1) for rc_idx in run_cmd_steps)
                if not has_recent_run_cmd:
                    schedule_violations.append(
                        "Vi phạm Quy tắc 1.8 (Zero-Polling): Cấm gọi `schedule` timer khi kích hoạt `invoke_subagent`"
                    )
                    break

    if unreviewed_maker_violations or model_tier_violations or sandbox_violations or schedule_violations:
        block_issues = unreviewed_maker_violations + model_tier_violations + sandbox_violations + schedule_violations
        if missing_roles:
            block_issues.append(
                f"Thiếu bước kiểm định độc lập bắt buộc trong Dynamic Triad: {', '.join(missing_roles)}"
            )
        if kill_all_missing:
            block_issues.append(
                "Chưa gọi `manage_subagents(Action='kill_all')` sau khi SubAgent hoàn tất (Quy tắc 1.14)"
            )
        return _finalize_violation({
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Phát hiện vi phạm nghiêm trọng quy trình Dynamic Triad: "
                f"{'; '.join(block_issues)}."
            ),
        })

    if missing_roles or kill_all_missing:
        issues: list[str] = []
        if missing_roles:
            issues.append(
                f"Thiếu bước kiểm định độc lập bắt buộc trong Dynamic Triad: {', '.join(missing_roles)}"
            )
        if kill_all_missing:
            issues.append(
                "Chưa gọi `manage_subagents(Action='kill_all')` sau khi SubAgent hoàn tất (Quy tắc 1.14)"
            )
        return _finalize_violation({
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Phát hiện vi phạm quy trình điều phối tác tử: "
                f"{'; '.join(issues)}. Yêu cầu hoàn tất đầy đủ các bước còn thiếu trước khi bàn giao."
            ),
        })

    # Check 3 (VULN-05): Branch Blindness Guard
    # Covers BOTH Code Critic (inherit) AND QA Auditor (inherit, OR separate branch/share worktree)
    # whenever Maker runs on branch/share without an explicit workspace sync.
    maker_workspaces: list[tuple[int, str]] = []
    critic_workspaces: list[tuple[int, str]] = []
    qa_workspaces: list[tuple[int, str]] = []
    ws_check_items = [
        (step_idx, tc_args, rec["role_info"]) for step_idx, _, tc_args, rec in subagent_invocations
    ] + active_send_pairs
    for step_idx, tc_args, c in ws_check_items:
        ws_val = _clean_arg_val(tc_args.get("Workspace") or tc_args.get("workspace") or "inherit").lower()
        if c["is_app_maker"] or c["is_mkt_creator"]:
            if ws_val in ("branch", "share"):
                maker_workspaces.append((step_idx, ws_val))
        if c["is_code_critic"]:
            critic_workspaces.append((step_idx, ws_val))
        if c["is_qa"]:
            qa_workspaces.append((step_idx, ws_val))

    if maker_workspaces and not has_workspace_sync:
        maker_mode = maker_workspaces[-1][1]
        unsynced_targets: list[str] = []
        if any(ws == "inherit" for _, ws in critic_workspaces):
            unsynced_targets.append("Code Critic (Workspace='inherit')")
        for _, q_ws in qa_workspaces:
            if q_ws == "inherit":
                unsynced_targets.append("QA Auditor (Workspace='inherit')")
                break
            if q_ws in ("branch", "share"):
                unsynced_targets.append(f"QA Auditor (Workspace='{q_ws}' tách worktree riêng)")
                break
        if unsynced_targets:
            return _finalize_violation({
                "decision": "continue",
                "reason": (
                    f"{GUARD_MARKER} Phát hiện vi phạm VULN-05 (Branch Blindness): "
                    f"Maker chạy trên Workspace='{maker_mode}', nhưng {', '.join(unsynced_targets)} "
                    "chạy mà chưa thực hiện đồng bộ nhánh. Critic/QA có nguy cơ kiểm tra trên mã nguồn cũ của nhánh cha. "
                    "Yêu cầu Quản đốc thực hiện đồng bộ workspace trước khi Critic/QA nghiệm thu."
                ),
            })

    # Check 4 (Rule 1.10): SubAgent Report Path Presence, Full Read, Downstream Context & Verdict-Polarity Gate
    # Exempt read-only TypeName="research" Critics and read-only TypeName="research" QA Auditors from
    # requiring a physical report_path on disk (they return structured findings directly via [Message]).
    has_write_enabled_checker = any(
        (c["is_qa"] and c["type_name"].lower() != "research")
        or (
            (c["is_code_critic"] or c["is_compliance_critic"] or c["is_e2e_critic"])
            and c["type_name"].lower() != "research"
        )
        for c in (classified + active_send_roles)
    )
    if has_subagent_message and has_write_enabled_checker and not candidate_report_paths:
        return _finalize_violation({
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Lean Handoff & Chốt chặn đọc Artifact): "
                "SubAgent (Critic/QA) đã gửi [Message] nhưng không đính kèm 'report_path' hợp lệ. "
                "Yêu cầu SubAgent cung cấp 'report_path' và Quản đốc gọi read_file đọc đầy đủ trước khi kết thúc lượt."
            ),
        })

    if missing_handoff_context_violations:
        return _finalize_violation({
            "decision": "continue",
            "reason": (
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chuyển tiếp ngữ cảnh Handoff): "
                f"{'; '.join(missing_handoff_context_violations)}. "
                "Yêu cầu truyền rõ report_path vào Prompt của SubAgent kế tiếp để tránh mất ngữ cảnh."
            ),
        })

    unread_reports: list[str] = []
    skimmed_reports: list[str] = []
    for cand_raw in candidate_report_paths:
        cand_resolved = _resolve_candidate_report_path(cand_raw, eff_payload)
        cand_norm = cand_resolved.as_posix().lower()
        is_read, was_skimmed = _is_report_sufficiently_read(
            cand_resolved,
            read_file_calls.get(cand_norm),
            read_failed=(cand_norm in failed_read_paths),
        )
        if was_skimmed:
            skimmed_reports.append(cand_raw)
        elif not is_read:
            unread_reports.append(cand_raw)

    latest_planner_text = str((last_planner_step or {}).get("content") or "").lower()
    total_rej_count = sum(int(e.get("count", 0)) for e in unresolved_rejections.values())
    active_rejected_roles = [
        str(entry["role"])
        for entry in unresolved_rejections.values()
        if not (
            "escalat" in latest_planner_text
            and (int(entry.get("count", 0)) >= 2 or total_rej_count >= 3)
        )
    ]

    if active_rejected_roles:
        rej_reasons: list[str] = [
            f"{GUARD_MARKER} Phát hiện SubAgent (Critic/QA) trả phán quyết REJECT/FAIL nhưng chưa được khắc phục và nghiệm thu lại ({', '.join(active_rejected_roles)})."
        ]
        if skimmed_reports:
            skimmed_list = ", ".join(f"'{p}'" for p in skimmed_reports)
            rej_reasons.append(
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chống đọc lướt Artifact): "
                f"Quản đốc chỉ đọc lướt một phần nhỏ (< 20 dòng) của báo cáo {skimmed_list}."
            )
        if unread_reports:
            unread_list = ", ".join(f"'{p}'" for p in unread_reports)
            rej_reasons.append(
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chốt chặn đọc Artifact): "
                f"Quản đốc chưa đọc báo cáo đầy đủ hoặc tệp không tồn tại tại {unread_list}."
            )
        return _finalize_violation({
            "decision": "continue",
            "reason": "\n".join(rej_reasons),
        })

    if skimmed_reports or unread_reports:
        if len(unread_reports) == 1 and not skimmed_reports:
            return _finalize_violation({
                "decision": "continue",
                "reason": (
                    f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chốt chặn đọc Artifact): "
                    f"Quản đốc chưa đọc báo cáo đầy đủ tại '{unread_reports[0]}' do SubAgent cung cấp. "
                    "Yêu cầu gọi read_file kiểm tra nội dung trước khi kết thúc lượt."
                ),
            })

        rule_1_10_reasons: list[str] = []
        if skimmed_reports:
            skimmed_list = ", ".join(f"'{p}'" for p in skimmed_reports)
            rule_1_10_reasons.append(
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chống đọc lướt Artifact): "
                f"Quản đốc chỉ đọc lướt một phần nhỏ (< 20 dòng) của báo cáo {skimmed_list}. "
                "Yêu cầu gọi read_file đọc đầy đủ nội dung báo cáo trước khi kết thúc lượt."
            )
        if unread_reports:
            unread_list = ", ".join(f"'{p}'" for p in unread_reports)
            rule_1_10_reasons.append(
                f"{GUARD_MARKER} Vi phạm Quy tắc 1.10 (Chốt chặn đọc Artifact): "
                f"Quản đốc chưa đọc báo cáo đầy đủ tại {unread_list} do SubAgent cung cấp. "
                "Yêu cầu gọi read_file kiểm tra nội dung trước khi kết thúc lượt."
            )
        return _finalize_violation({
            "decision": "continue",
            "reason": "\n".join(rule_1_10_reasons),
        })

    return {"decision": "allow"}


def evaluate_hook_payload(
    payload: dict[str, Any],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict[str, str]:
    """Evaluate an Antigravity Stop hook JSON payload dictionary."""
    if not isinstance(payload, dict):
        return {"decision": "allow"}

    if _should_defer_global_hook_to_workspace(payload, __file__):
        return {"decision": "allow"}

    if is_external_non_triad_workspace(payload, __file__):
        return {"decision": "allow"}

    if payload.get("fullyIdle") is False:
        return {"decision": "allow"}

    termination_reason = str(payload.get("terminationReason") or "").strip()
    if termination_reason not in ("", "NO_TOOL_CALL"):
        return {"decision": "allow"}

    try:
        execution_num = int(payload.get("executionNum") or 0)
    except (TypeError, ValueError):
        execution_num = 0

    if execution_num >= max_retries + 1:
        return {"decision": "allow"}

    if is_subagent_session([], payload):
        return {"decision": "allow"}

    transcript_path = payload.get("transcriptPath")
    if not transcript_path or not isinstance(transcript_path, str):
        return {"decision": "allow"}

    return evaluate_transcript(
        transcript_path,
        payload=payload,
        max_retries=max_retries,
        execution_num=execution_num,
        termination_reason=termination_reason,
    )


def main() -> None:
    """CLI and Antigravity Stop Hook entry point."""
    result: dict[str, str] = {"decision": "allow"}
    try:
        parser = argparse.ArgumentParser(
            description="Enforce Dynamic Triad & SubAgent Process Gate on Stop Hook"
        )
        parser.add_argument("--transcript", "-t", type=str, help="Direct path to transcript.jsonl")
        parser.add_argument(
            "--max-retries",
            type=int,
            default=DEFAULT_MAX_RETRIES,
            help="Circuit breaker max retries",
        )
        args, _ = parser.parse_known_args()

        if args.transcript:
            result = evaluate_transcript(
                args.transcript,
                max_retries=args.max_retries,
            )
        elif not sys.stdin.isatty():
            raw_input = sys.stdin.read()
            if raw_input and raw_input.strip():
                payload = json.loads(raw_input)
                if isinstance(payload, dict):
                    result = evaluate_hook_payload(
                        payload,
                        max_retries=args.max_retries,
                    )
    except Exception:
        # Failsafe: never break the Antigravity agent lifecycle
        result = {"decision": "allow"}

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
