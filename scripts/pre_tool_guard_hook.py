#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Antigravity 2.0 Lifecycle 'PreToolUse' Hook — Fail-Fast Safety & Sandbox Guard.

Lightweight (<1s) fail-fast guard registered for `run_command|invoke_subagent`:
1. `run_command`:
   - Uses `PolicyInterceptor` (`harness.validators.policy_interceptor`) to deny
     severe destructive commands (e.g. `rm -rf /`, `Remove-Item -Recurse -Force C:\\`,
     `DROP DATABASE`), force-push to protected branches (`main`/`master`), and
     stream search commands (`rg`/`grep`/`findstr`) missing an explicit target path.
2. `invoke_subagent`:
   - Immediately denies `TypeName="self"` for Deep Critic / Reviewer roles
     (`Code Critic`, `Design Reviewer`, `Compliance Critic`, `Content Critic`,
     `E2E Critic`, `Apple Design Critic`), enforcing `TypeName="research"` read-only.

Output contract (Antigravity 2.0 PreToolUse):
- Allow: `{"decision": "allow"}`
- Deny:  `{"decision": "deny", "reason": "..."}`
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.validators.policy_interceptor import (  # noqa: E402
    PolicyAction,
    PolicyInterceptor,
    _split_shell_unquoted,
)
from scripts._hook_common import (  # noqa: E402
    _clean_hook_arg_val,
    _norm_hook_tool_name,
    _should_defer_global_hook_to_workspace,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

CRITIC_SELF_DENY_REASON = (
    "PreToolUse Guard: Cấm dùng TypeName='self' cho vai trò Critic/Reviewer "
    "(bắt buộc TypeName='research' read-only)."
)

DEEP_CRITIC_REVIEWER_RE = re.compile(
    r"(?<![a-z])(?:"
    r"code[\s_-]*(?:critic|reviewer)|"
    r"design[\s_-]*(?:reviewer|critic)|"
    r"architectural[\s_-]*reviewer|"
    r"compliance[\s_-]*(?:critic|reviewer)|"
    r"policy[\s_-]*critic|"
    r"content[\s_-]*(?:critic|reviewer)|"
    r"e2e[\s_-]*(?:critic|reviewer)|"
    r"apple[\s_-]*design[\s_-]*(?:critic|reviewer)"
    r")(?![a-z])",
    re.IGNORECASE,
)

_GIT_GLOBAL_OPTS_WITH_ARGS = frozenset({
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
    "--exec-path",
})
_GIT_PUSH_OPTS_WITH_ARGS = frozenset({
    "--repo",
    "--receive-pack",
    "--exec",
    "--push-option",
    "-o",
    "--signed",
})
_PROTECTED_BRANCH_REFS = frozenset({
    "main",
    "master",
    "refs/heads/main",
    "refs/heads/master",
})


def _parse_args_dict(raw_args: Any) -> dict[str, Any]:
    """Normalize toolCall.args whether provided as a dict or JSON-encoded string."""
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


def _refspec_targets_protected_branch(refspec: str) -> tuple[bool, bool]:
    """Return `(targets_protected, is_plus_force)` for a single git push refspec token."""
    cleaned = refspec.strip().strip("\"'")
    if not cleaned:
        return False, False
    is_plus_force = cleaned.startswith("+")
    body = cleaned[1:] if is_plus_force else cleaned
    dest = body.split(":", 1)[1] if ":" in body else body
    dest_norm = dest.strip().lower()
    return (dest_norm in _PROTECTED_BRANCH_REFS), is_plus_force


def _is_force_push_to_protected_branch(command: str) -> bool:
    """Return True if any shell segment performs force-push onto `main` or `master` (incl. `git -C`, `+main`, `:main`)."""
    if not command or not command.strip():
        return False
    segments = _split_shell_unquoted(command, ("&&", "||", ";", "|", "\n"))
    for seg in segments:
        seg_s = seg.strip()
        if not seg_s:
            continue
        try:
            tokens = shlex.split(seg_s, posix=False)
        except Exception:
            tokens = seg_s.split()
        if not tokens:
            continue

        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok.lower() in ("sudo", "doas", "nohup") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                idx += 1
                continue
            break
        if idx >= len(tokens):
            continue

        exe = Path(tokens[idx].strip("\"'")).name.lower()
        if exe not in ("git", "git.exe"):
            continue
        idx += 1

        # Skip global git options (including options with separate args like -C <dir>, -c k=v)
        subcmd = ""
        while idx < len(tokens):
            tok = tokens[idx]
            if tok in _GIT_GLOBAL_OPTS_WITH_ARGS:
                idx += 2
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            subcmd = tok.strip("\"'").lower()
            idx += 1
            break

        if subcmd != "push":
            continue

        has_force_flag = False
        positionals: list[str] = []
        p_idx = idx
        while p_idx < len(tokens):
            tok = tokens[p_idx].strip("\"'")
            if tok == "--":
                positionals.extend(t.strip("\"'") for t in tokens[p_idx + 1 :])
                break
            if tok == "--force" or tok == "-f":
                has_force_flag = True
                p_idx += 1
                continue
            if tok.startswith("-") and not tok.startswith("--") and "f" in tok[1:]:
                has_force_flag = True
                p_idx += 1
                continue
            if tok in _GIT_PUSH_OPTS_WITH_ARGS:
                p_idx += 2
                continue
            if tok.startswith("-"):
                p_idx += 1
                continue
            positionals.append(tok)
            p_idx += 1

        # positionals[0] is typically remote (e.g. 'origin'), or a branch if 1 positional; check all refspec candidates
        for pos_tok in positionals:
            targets_protected, is_plus_force = _refspec_targets_protected_branch(pos_tok)
            if targets_protected and (has_force_flag or is_plus_force):
                return True
    return False


def _extract_workspace_root(payload: dict[str, Any]) -> str | None:
    ws_paths = payload.get("workspacePaths") or payload.get("workspace_paths")
    if isinstance(ws_paths, list) and ws_paths and ws_paths[0]:
        return _clean_hook_arg_val(ws_paths[0]) or None
    raw = payload.get("workspaceRoot") or payload.get("workspace")
    return _clean_hook_arg_val(raw) or None


def evaluate_pre_tool_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Evaluate an Antigravity 2.0 PreToolUse payload and return allow/deny decision."""
    allow_resp: dict[str, Any] = {"decision": "allow"}
    if not isinstance(payload, dict):
        return allow_resp

    if _should_defer_global_hook_to_workspace(payload, __file__):
        return allow_resp

    tool_call = payload.get("toolCall") or payload.get("tool_call")
    if not isinstance(tool_call, dict):
        return allow_resp

    tool_name = _norm_hook_tool_name(tool_call.get("name") or tool_call.get("tool") or "").lower()
    args = _parse_args_dict(tool_call.get("args") or tool_call.get("arguments") or {})

    if tool_name == "run_command":
        command = _clean_hook_arg_val(
            args.get("CommandLine")
            or args.get("commandLine")
            or args.get("command")
            or args.get("cmd")
            or ""
        )
        if not command:
            return allow_resp

        cwd = _clean_hook_arg_val(payload.get("cwd") or "") or None
        ws_root = _extract_workspace_root(payload)

        if _is_force_push_to_protected_branch(command):
            return {
                "decision": "deny",
                "reason": (
                    "PreToolUse Guard: Cấm lệnh 'git push --force/-f' trực tiếp lên nhánh "
                    "bảo vệ (main/master)."
                ),
            }

        interceptor = PolicyInterceptor(workspace_root=ws_root)
        decision = interceptor.evaluate(command, cwd=cwd, workspace_root=ws_root)
        if decision.action == PolicyAction.BLOCK:
            return {
                "decision": "deny",
                "reason": f"PreToolUse Guard: {decision.reason}",
            }
        if decision.matched_pattern == "stream_search_missing_path":
            return {
                "decision": "deny",
                "reason": f"PreToolUse Guard: {decision.reason}",
            }
        return allow_resp

    if tool_name == "invoke_subagent":
        role = _clean_hook_arg_val(args.get("Role") or args.get("role") or "")
        type_name = _clean_hook_arg_val(
            args.get("TypeName")
            or args.get("type_name")
            or args.get("SubagentType")
            or ""
        )
        agent_name = _clean_hook_arg_val(
            args.get("AgentName")
            or args.get("agent_name")
            or args.get("Name")
            or args.get("name")
            or ""
        )
        role_blob = f"{role} {agent_name}".strip()
        if type_name.lower() == "self" and role_blob and DEEP_CRITIC_REVIEWER_RE.search(role_blob):
            return {
                "decision": "deny",
                "reason": CRITIC_SELF_DENY_REASON,
            }
        return allow_resp

    return allow_resp


def main() -> None:
    """Antigravity PreToolUse hook entry point. Always prints valid JSON and exits 0."""
    result: dict[str, Any] = {"decision": "allow"}
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
            if raw and raw.strip():
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    result = evaluate_pre_tool_payload(payload)
    except Exception:
        result = {"decision": "allow"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
