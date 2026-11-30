#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared pure-stdlib utilities for Antigravity 2.0 lifecycle hooks.

Provides:
1. `reconfigure_utf8_stdio()`: Reconfigures `sys.stdin`, `sys.stdout`, and `sys.stderr`
   to UTF-8 on Windows where `cmd /c` defaults stdin to legacy CP1252/CP932.
2. `_should_defer_global_hook_to_workspace(payload, script_file)`: Prevents x2 hook
   execution when both Global (`~/.gemini/config/hooks.json`) and Workspace
   (`.agents/hooks.json`) register the same hook script.
3. `parse_transcript_with_hydration(transcript_path)`: Reads `transcript.jsonl` and
   automatically hydrates steps carrying `truncated_fields` or `<truncated ... bytes>`
   from sibling `transcript_full.jsonl` when available.
4. Step classifiers (`extract_message_sender`, `is_subagent_message_step`,
   `is_system_hook_feedback_step`, `is_genuine_user_step`) for separating SubAgent
   `[Message]` wakeups, host notices, background task completions, and hook blocks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
from typing import Any


ALL_HOOK_MARKERS = (
    "[ANTI-HALLUCINATION-GUARD]",
    "[PRE-HANDOFF-GATE]",
    "[TRIAD-PROCESS-GATE]",
    "[AUTO-SKILL-ROUTER]",
    "[UNIVERSAL HARD GATE BLOCKED",
    "[AUTONOMOUS SKILL & TRIAD ROUTER]",
    "[ESCALATED_HARD_STOP]",
)

_SYSTEM_MESSAGE_PREAMBLE = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
    "It is provided by the system as important information to pay attention to."
)
_SUBAGENT_MESSAGE_START_RE = re.compile(
    r"^\[Message\](?=\s|$)",
)
_MESSAGE_HEADER_CONTENT_RE = re.compile(
    r"^\[Message\](?:[ \t]+(?!content=)[A-Za-z_][A-Za-z0-9_-]*=[^\s\r\n]+)*?[ \t]+content=(.*)$",
    re.DOTALL | re.IGNORECASE,
)
_MESSAGE_HEADER_PREFIX_RE = re.compile(
    r"^\[Message\](?:[ \t]+[A-Za-z_][A-Za-z0-9_-]*=[^\s\r\n]+)*",
    re.IGNORECASE,
)
_MESSAGE_SENDER_START_RE = re.compile(
    r"^\[Message\](?:[ \t]+(?!content=)[A-Za-z_][A-Za-z0-9_-]*=[^\s\r\n]+)*?[ \t]+sender=([^\s\r\n]+)",
    re.IGNORECASE,
)
_BG_TASK_COMPLETION_RE = re.compile(
    r"(?:Task\s+id\s+\S+\s+finished|Background\s+task\s+[^\r\n]*finished|finished\s+with\s+result:)",
    re.IGNORECASE,
)
_STOP_HOOK_BLOCK_PREFIX_RE = re.compile(
    r"^Stop\s+hook\s+blocked\s+termination\s*:",
    re.IGNORECASE,
)
_HOOK_INJECTION_PREFIX_RE = re.compile(
    r"^The\s+following\s+system\s+message\s+was\s+injected\s+by\s+a\s+\S+\s+hook\s*:",
    re.IGNORECASE,
)


def _strip_system_message_envelope(text: str) -> str:
    """Strip ONLY the standard Antigravity `<SYSTEM_MESSAGE>` preamble and wrapper tags."""
    inner = (text or "").lstrip()
    if inner.startswith(_SYSTEM_MESSAGE_PREAMBLE):
        inner = inner[len(_SYSTEM_MESSAGE_PREAMBLE) :].lstrip()
    had_open_tag = False
    if inner.startswith("<SYSTEM_MESSAGE>"):
        had_open_tag = True
        inner = inner[len("<SYSTEM_MESSAGE>") :].lstrip()
    if had_open_tag and inner.rstrip().endswith("</SYSTEM_MESSAGE>"):
        inner = inner.rstrip()[: -len("</SYSTEM_MESSAGE>")].rstrip()
    return inner


def _extract_message_body(inner: str) -> str:
    """Extract body after `content=` on a `[Message]` envelope, or remainder after its header."""
    m = _MESSAGE_HEADER_CONTENT_RE.match(inner)
    if m:
        return m.group(1)
    m_hdr = _MESSAGE_HEADER_PREFIX_RE.match(inner)
    if m_hdr:
        return inner[m_hdr.end() :]
    return inner


def _has_system_hook_marker_prefix(text: str) -> bool:
    """Return True if `text` starts with a known hook marker or host hook injection prefix."""
    s = (text or "").lstrip()
    if not s:
        return False
    if _STOP_HOOK_BLOCK_PREFIX_RE.match(s) or _HOOK_INJECTION_PREFIX_RE.match(s):
        return True
    return any(s.startswith(marker) for marker in ALL_HOOK_MARKERS)


def extract_message_sender(text: str) -> str:
    """Extract normalized lowercase `sender=` ID from a `[Message]` envelope header."""
    if not text:
        return ""
    inner = _strip_system_message_envelope(text)
    m = _MESSAGE_SENDER_START_RE.match(inner)
    return m.group(1).strip().strip("\"'").lower() if m else ""


def is_subagent_message_step(step: dict[str, Any]) -> bool:
    """Return True if step is a genuine SubAgent `[Message]` wakeup step (excluding host notices, background tasks, and hook errors)."""
    if not isinstance(step, dict):
        return False
    step_type = str(step.get("type") or "").strip().upper()
    source = str(step.get("source") or "").strip().upper()
    role = str(step.get("role") or "").strip().lower()
    if source == "MODEL" or role in ("assistant", "model", "tool", "user"):
        return False
    if step_type in ("PLANNER_RESPONSE", "GENERIC", "TOOL_RESPONSE", "TOOL_RESULT", "USER_INPUT"):
        return False
    if source == "USER_EXPLICIT":
        return False
    if not (
        source in ("SYSTEM", "SYSTEM_SDK", "HOST", "HOOK")
        or step_type == "SYSTEM_MESSAGE"
        or role == "system"
    ):
        return False

    content = str(step.get("content") or "")
    inner = _strip_system_message_envelope(content)
    if not _SUBAGENT_MESSAGE_START_RE.match(inner):
        return False
    sender = extract_message_sender(content)
    if sender == "system" or "/task-" in sender:
        return False
    msg_body = _extract_message_body(inner).lstrip()
    if _BG_TASK_COMPLETION_RE.match(msg_body):
        return False
    return True


def is_system_hook_feedback_step(step: dict[str, Any]) -> bool:
    """Return True ONLY for genuine host/system hook feedback steps, never MODEL steps, tool outputs, host notices, or SubAgent [Message] wakeups."""
    if not isinstance(step, dict):
        return False
    step_type = str(step.get("type") or "").strip().upper()
    source = str(step.get("source") or "").strip().upper()
    role = str(step.get("role") or "").strip().lower()
    if source in ("MODEL", "USER_EXPLICIT") or role in ("assistant", "model", "tool", "user"):
        return False
    if step_type in ("PLANNER_RESPONSE", "GENERIC", "TOOL_RESPONSE", "TOOL_RESULT", "USER_INPUT"):
        return False
    if not (
        source in ("SYSTEM", "SYSTEM_SDK", "HOST", "HOOK")
        or step_type == "SYSTEM_MESSAGE"
        or role == "system"
    ):
        return False
    if is_subagent_message_step(step):
        return False

    content = str(step.get("content") or "")
    inner = _strip_system_message_envelope(content).lstrip()

    if _SUBAGENT_MESSAGE_START_RE.match(inner):
        sender = extract_message_sender(content)
        msg_body = _extract_message_body(inner).lstrip()
        if "/task-" in sender or _BG_TASK_COMPLETION_RE.match(msg_body):
            return False
        if sender == "system":
            return _has_system_hook_marker_prefix(msg_body)
        return False

    if _BG_TASK_COMPLETION_RE.match(inner):
        return False

    if _has_system_hook_marker_prefix(inner):
        return True

    if not inner:
        for field in ("reason", "message", "system_instruction"):
            val = str(step.get(field) or "").lstrip()
            if _has_system_hook_marker_prefix(val):
                return True

    return False


def is_genuine_user_step(
    step: dict[str, Any],
    hook_markers: tuple[str, ...] = ALL_HOOK_MARKERS,
) -> bool:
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

    if any(marker in combined for marker in hook_markers):
        return False
    if source == "SYSTEM" or step_type in ("SYSTEM_MESSAGE", "EPHEMERAL_MESSAGE"):
        return False
    return step_type == "USER_INPUT" or source == "USER_EXPLICIT"


def reconfigure_utf8_stdio() -> None:
    """Reconfigure stdin, stdout, and stderr to UTF-8 safely across platforms."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _should_defer_global_hook_to_workspace(
    payload: dict[str, Any] | None,
    script_file: str | Path,
) -> bool:
    """Return True if `script_file` is executing from `~/.gemini/config` while the active workspace owns `.agents/hooks.json`."""
    if not isinstance(payload, dict):
        return False
    if os.environ.get("ANTIGRAVITY_FORCE_GLOBAL_HOOK") == "1":
        return False

    try:
        script_path = Path(script_file).resolve()
        global_cfg = (Path.home() / ".gemini" / "config").resolve()
    except OSError:
        return False

    try:
        is_global_copy = script_path.is_relative_to(global_cfg)
    except ValueError:
        is_global_copy = False
    if not is_global_copy:
        return False

    raw_ws: Any = None
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and ws_paths[0]:
        raw_ws = ws_paths[0]
    if not raw_ws:
        raw_ws = payload.get("cwd") or payload.get("workspaceRoot") or payload.get("workspace")
    if not raw_ws:
        return False

    try:
        ws = Path(str(raw_ws)).resolve()
    except OSError:
        return False

    if ws == global_cfg or not ws.is_dir():
        return False

    for ancestor in (ws, *ws.parents):
        if ancestor == global_cfg:
            continue
        ws_hooks = ancestor / ".agents" / "hooks.json"
        ws_script = ancestor / "scripts" / script_path.name
        if ws_hooks.is_file() and ws_script.is_file():
            return True
    return False


def is_external_non_triad_workspace(
    payload: dict[str, Any] | None,
    script_file: str | Path,
) -> bool:
    """Return True ONLY when `script_file` executes from `~/.gemini/config` on an existing external folder lacking `.agents/hooks.json` and Triad `GEMINI.md`."""
    if not isinstance(payload, dict):
        return False
    if os.environ.get("ANTIGRAVITY_FORCE_GLOBAL_HOOK") == "1":
        return False

    try:
        script_path = Path(script_file).resolve()
        global_cfg = (Path.home() / ".gemini" / "config").resolve()
    except OSError:
        return False

    try:
        is_global_copy = script_path.is_relative_to(global_cfg)
    except ValueError:
        is_global_copy = False
    if not is_global_copy:
        return False

    raw_ws: Any = None
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and ws_paths[0]:
        raw_ws = ws_paths[0]
    if not raw_ws:
        raw_ws = payload.get("cwd") or payload.get("workspaceRoot") or payload.get("workspace")
    if not raw_ws:
        return False

    try:
        ws = Path(str(raw_ws)).resolve()
    except OSError:
        return False

    if ws == global_cfg or not ws.is_dir():
        return False

    for ancestor in (ws, *ws.parents):
        if ancestor == global_cfg:
            continue
        if (ancestor / ".agents" / "hooks.json").is_file():
            return False
        gemini_md = ancestor / "GEMINI.md"
        if gemini_md.is_file():
            try:
                content = gemini_md.read_text(encoding="utf-8", errors="ignore").lower()
            except OSError:
                content = ""
            if "triad" in content or "dynamic triad" in content:
                return False

    return True


def _read_jsonl_steps(path: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        steps.append(data)
                except Exception:
                    continue
    except Exception:
        return []
    return steps


def _step_has_truncation(step: dict[str, Any]) -> bool:
    trunc = step.get("truncated_fields")
    if isinstance(trunc, list) and len(trunc) > 0:
        return True
    for k in ("content", "output", "stdout", "stderr", "result", "response"):
        val = step.get(k)
        if isinstance(val, str) and "<truncated " in val:
            return True
    return False


def parse_transcript_with_hydration(transcript_path: Path | str) -> list[dict[str, Any]]:
    """Parse transcript JSONL and hydrate truncated steps from sibling `transcript_full.jsonl` if present."""
    path = Path(transcript_path)
    if not path.is_file():
        return []

    steps = _read_jsonl_steps(path)
    if not steps or path.name.endswith("_full.jsonl"):
        return steps

    if not any(_step_has_truncation(s) for s in steps):
        return steps

    candidates: list[Path] = []
    if path.name == "transcript.jsonl":
        candidates.append(path.with_name("transcript_full.jsonl"))
    else:
        candidates.append(path.with_name(f"{path.stem}_full{path.suffix}"))
        candidates.append(path.with_name("transcript_full.jsonl"))

    full_steps: list[dict[str, Any]] = []
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            if cand.resolve() == path.resolve():
                continue
        except OSError:
            continue
        loaded = _read_jsonl_steps(cand)
        if not loaded:
            continue
        # Guard against unrelated temp files sharing a directory with transcript_full.jsonl
        if cand.name == "transcript_full.jsonl" and path.name != "transcript.jsonl":
            c0 = str(steps[0].get("content") or "")
            f0 = str(loaded[0].get("content") or "")
            if c0 and f0 and c0 != f0:
                continue
        full_steps = loaded
        break

    if not full_steps:
        return steps

    by_step_idx: dict[int, dict[str, Any]] = {}
    for fs in full_steps:
        s_idx = fs.get("step_index")
        if isinstance(s_idx, int) and not isinstance(s_idx, bool):
            by_step_idx[s_idx] = fs

    hydrated: list[dict[str, Any]] = []
    for pos, step in enumerate(steps):
        if not _step_has_truncation(step):
            hydrated.append(step)
            continue

        s_idx = step.get("step_index")
        has_explicit_idx = isinstance(s_idx, int) and not isinstance(s_idx, bool)
        replacement = by_step_idx.get(s_idx) if has_explicit_idx else None
        if replacement is None and pos < len(full_steps):
            cand_rep = full_steps[pos]
            cand_idx = cand_rep.get("step_index")
            cand_idx_ok = (
                not has_explicit_idx
                or cand_idx is None
                or (
                    isinstance(cand_idx, int)
                    and not isinstance(cand_idx, bool)
                    and cand_idx == s_idx
                )
            )
            if cand_rep.get("type") == step.get("type") and cand_idx_ok:
                replacement = cand_rep

        if replacement is not None:
            merged = dict(step)
            for k, v in replacement.items():
                if k != "truncated_fields":
                    merged[k] = v
            merged.pop("truncated_fields", None)
            hydrated.append(merged)
        else:
            hydrated.append(step)

    return hydrated
