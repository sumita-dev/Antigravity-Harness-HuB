#!/usr/bin/env python3
"""Antigravity 2.0 Lifecycle 'PreInvocation' Hook — Automatic Skill Routing & SubAgent Triad Injection.

Reads the Antigravity `PreInvocation` hook JSON payload from `stdin` (or CLI `--prompt`),
routes `lastUserInput` via `SkillRouter` and `SkillLoader`, and injects a routing directive
on the first invocation of a user turn (`invocationNum in (None, 0, 1)`):
- Output contract: `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}], "terminationBehavior": ""}`
- Subsequent invocations in the same turn (`invocationNum > 1`): `{"injectSteps": [], "terminationBehavior": ""}`
- Failsafe: always exits with code 0 and valid JSON output.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._hook_common import (  # noqa: E402
    _should_defer_global_hook_to_workspace,
    is_genuine_user_step,
    is_subagent_session,
    parse_transcript_with_hydration,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

from harness.skills.router import SkillLoader, SkillRouter  # noqa: E402

ROUTER_MARKER = "[AUTO-SKILL-ROUTER]"

DEFAULT_MAKER_MODEL = "inherit"
DEFAULT_CRITIC_MODEL = "inherit"
DEFAULT_QA_MODEL = "flash"
ALLOWED_SUBAGENT_MODELS = frozenset({"inherit", "flash_lite", "flash", "pro"})

USER_REQUEST_TAG_RE = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>",
    re.DOTALL | re.IGNORECASE,
)
ADDITIONAL_METADATA_TAG_RE = re.compile(
    r"<ADDITIONAL_METADATA>\s*.*?\s*</ADDITIONAL_METADATA>",
    re.DOTALL | re.IGNORECASE,
)
USER_SETTINGS_CHANGE_TAG_RE = re.compile(
    r"<USER_SETTINGS_CHANGE>\s*.*?\s*</USER_SETTINGS_CHANGE>",
    re.DOTALL | re.IGNORECASE,
)

READONLY_STRICT_RE = re.compile(
    r"(?:không\s+sửa\s+code|khong\s+sua\s+code|chỉ\s+đọc|chi\s+doc|chỉ\s+xem|chỉ\s+phân\s+tích|"
    r"review\s+only|read[\s-]*only|do\s+not\s+(?:edit|modify|mutate))",
    re.IGNORECASE,
)
READONLY_INTENT_RE = re.compile(
    r"(?:\baudit\b|kiểm\s+toán|kiem\s+toan|giải\s+thích|giai\s+thich|xem\s+lại|xem\s+lai|"
    r"\bexplain\b|\bwhy\s+(?:does|is|did|was)\b|tại\s+sao)",
    re.IGNORECASE,
)
MUTATION_INTENT_RE = re.compile(
    r"(?:\bsửa\b|\bviết\b|\btạo\b|\btriển\s+khai\b|\bxây\s+dựng\b|\bthêm\b|\bxóa\b|"
    r"\bimplement\b|\bbuild\b|\bfix\b|\brefactor\b|\bcreate\b|\bwrite\b|\bupdate\b|\bpatch\b)",
    re.IGNORECASE,
)


def _extract_clean_user_input(raw_input: str) -> str:
    """Extract inner `<USER_REQUEST>` content if wrapped by Antigravity system tags, falling back to outer approval text when `<USER_REQUEST>` is empty."""
    text = (raw_input or "").strip()
    if not text:
        return ""
    m = USER_REQUEST_TAG_RE.search(text)
    if m:
        inner = m.group(1).strip()
        if inner:
            return inner
        stripped = USER_REQUEST_TAG_RE.sub("", text)
        stripped = ADDITIONAL_METADATA_TAG_RE.sub("", stripped)
        stripped = USER_SETTINGS_CHANGE_TAG_RE.sub("", stripped)
        return stripped.strip()
    return text


def _sanitize_subagent_model(raw_model: Any, default: str = DEFAULT_MAKER_MODEL) -> str:
    """Map arbitrary runtime `modelName` values (e.g. 'auto', 'gemini-4-carbon-high') safely into invoke_subagent's enum."""
    if not raw_model:
        return default
    cand = str(raw_model).strip().lower()
    if cand in ALLOWED_SUBAGENT_MODELS:
        return cand
    return default


def _transcript_already_has_router_in_current_turn(transcript_path: Any) -> bool:
    """Return True if transcript already contains `[AUTO-SKILL-ROUTER]` after the last genuine `USER_INPUT`."""
    if not transcript_path or not isinstance(transcript_path, str):
        return False
    p = Path(transcript_path)
    if not p.is_file():
        return False
    try:
        steps: list[dict[str, Any]] = []
        with open(p, "r", encoding="utf-8", errors="replace") as f:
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
    except OSError:
        return False

    if not steps:
        return False

    last_user_idx = -1
    for idx, step in enumerate(steps):
        if is_genuine_user_step(step):
            last_user_idx = idx

    trailing = steps[last_user_idx + 1 :] if last_user_idx >= 0 else steps
    for step in trailing:
        s_type = str(step.get("type") or "")
        s_src = str(step.get("source") or "")
        if s_type == "SYSTEM_MESSAGE" or s_src in ("SYSTEM", "SYSTEM_SDK") or "systemMessage" in step:
            blob = json.dumps(step, ensure_ascii=False)
            if ROUTER_MARKER in blob:
                return True
    return False


def _is_readonly_or_audit_prompt(user_input: str) -> bool:
    """Detect read-only / audit / explanation prompts that must not force a build Triad."""
    text = (user_input or "").strip()
    if not text:
        return False
    if READONLY_STRICT_RE.search(text):
        return True
    if READONLY_INTENT_RE.search(text) and not MUTATION_INTENT_RE.search(text):
        return True
    return False


def resolve_triad_spec(
    branch: str,
    skill: str | None = None,
    *,
    maker_model: str | None = None,
    critic_model: str = DEFAULT_CRITIC_MODEL,
    qa_model: str = DEFAULT_QA_MODEL,
) -> str:
    """Return the mandatory SubAgent Triad & Model Tiering specification for the routed branch."""
    maker = _sanitize_subagent_model(
        maker_model or os.environ.get("ANTIGRAVITY_MAKER_MODEL"),
        default=DEFAULT_MAKER_MODEL,
    )
    if branch == "marketing":
        return f"Web Researcher ({maker}) -> Creator ({maker}) -> Compliance Critic ({critic_model})"
    if skill == "app":
        return (
            f"Architect ({maker}) -> Design Reviewer ({critic_model}) -> "
            f"Builder ({maker}) -> Code Critic ({critic_model}) -> QA Auditor ({qa_model})"
        )
    return f"Maker/Builder ({maker}) -> Code Critic ({critic_model}) -> QA Auditor ({qa_model})"


APP_TRIAD_SPEC = resolve_triad_spec("app")
APP_FULL_TRIAD_SPEC = resolve_triad_spec("app", "app")
MARKETING_TRIAD_SPEC = resolve_triad_spec("marketing")


def route_user_prompt(
    user_input: str,
    *,
    router: SkillRouter | None = None,
    loader: SkillLoader | None = None,
    maker_model: str | None = None,
) -> dict[str, Any]:
    """Route a user prompt to (skill, branch, skill_path, triad_spec)."""
    clean_input = _extract_clean_user_input(user_input)
    r = router or SkillRouter()
    l = loader or SkillLoader()
    matched_skill, branch = r.route(clean_input)
    skill_path = l.find_skill_path(matched_skill) if matched_skill else None
    normalized_path = Path(skill_path).as_posix() if skill_path else None
    triad_spec = resolve_triad_spec(branch, matched_skill, maker_model=maker_model)
    return {
        "branch": branch,
        "skill": matched_skill,
        "skill_path": normalized_path,
        "triad": triad_spec,
    }


def _workspace_has_triad_rules(payload: dict[str, Any]) -> bool | None:
    """Return True if workspace GEMINI.md defines Triad rules, False if missing, None if no workspace provided."""
    raw_ws: Any = None
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and ws_paths[0]:
        raw_ws = ws_paths[0]
    if not raw_ws:
        raw_ws = payload.get("cwd") or payload.get("workspaceRoot") or payload.get("workspace")
    if not raw_ws:
        return None
    ws_path = Path(str(raw_ws))
    if not ws_path.is_dir():
        return False
    gemini_md = ws_path / "GEMINI.md"
    if not gemini_md.is_file():
        return False
    try:
        content = gemini_md.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
    return "triad" in content or "dynamic triad" in content


def evaluate_pre_invocation_payload(
    payload: dict[str, Any],
    *,
    router: SkillRouter | None = None,
    loader: SkillLoader | None = None,
    maker_model: str | None = None,
) -> dict[str, Any]:
    """Evaluate an Antigravity PreInvocation JSON payload and return the hook response."""
    empty_response: dict[str, Any] = {"injectSteps": [], "terminationBehavior": ""}
    if not isinstance(payload, dict):
        return empty_response

    if _should_defer_global_hook_to_workspace(payload, __file__):
        return empty_response

    if (
        payload.get("isSubagent")
        or payload.get("is_subagent")
        or payload.get("parentConversationId")
        or payload.get("parent_conversation_id")
        or payload.get("isWorkflowAgent")
        or payload.get("is_workflow_agent")
        or payload.get("workflowId")
        or payload.get("workflow_id")
    ):
        return empty_response

    raw_inv = payload.get("invocationNum")
    if raw_inv is not None:
        try:
            inv_num = int(raw_inv)
        except (TypeError, ValueError):
            inv_num = 1
        # Antigravity 2.0 real PreInvocation payloads include `initialNumSteps` and use 0-based `invocationNum`
        # (0 on the first model call of the turn, >= 1 on subsequent calls after tool results).
        # Legacy synthetic/CLI payloads without `initialNumSteps` use 1-based `invocationNum`.
        is_zero_based = "initialNumSteps" in payload
        if (is_zero_based and inv_num >= 1) or (not is_zero_based and inv_num > 1):
            return empty_response

    transcript_path = payload.get("transcriptPath")
    parsed_steps: list[dict[str, Any]] = []
    if isinstance(transcript_path, str) and transcript_path and Path(transcript_path).is_file():
        parsed_steps = parse_transcript_with_hydration(transcript_path)
    if parsed_steps:
        if is_subagent_session(parsed_steps, payload):
            return empty_response
    else:
        raw_last_input = str(payload.get("lastUserInput") or "")
        if raw_last_input.strip():
            synthetic_steps = [
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": raw_last_input,
                }
            ]
            if is_subagent_session(synthetic_steps, payload):
                return empty_response

    if _transcript_already_has_router_in_current_turn(transcript_path):
        return empty_response

    user_input = _extract_clean_user_input(str(payload.get("lastUserInput") or ""))
    if not user_input:
        return empty_response

    raw_maker_candidate = (
        maker_model
        or payload.get("makerModel")
        or payload.get("maker_model")
        or payload.get("modelName")
        or payload.get("model")
    )
    resolved_maker_model = _sanitize_subagent_model(raw_maker_candidate, default=DEFAULT_MAKER_MODEL)
    route_info = route_user_prompt(
        user_input,
        router=router,
        loader=loader,
        maker_model=resolved_maker_model,
    )
    branch = route_info["branch"]
    skill = route_info["skill"] or "none"
    skill_path = route_info["skill_path"] or "none"
    is_readonly = _is_readonly_or_audit_prompt(user_input)

    if is_readonly:
        triad = "Read-Only / L1 Analysis"
        if route_info["skill"] and route_info["skill_path"]:
            directive = (
                f"Read-only/audit mode (L1) with skill '{skill}' ({skill_path}). "
                "Inspect and report with empirical evidence; do NOT mutate source files or force a build Triad."
            )
        else:
            directive = (
                "Read-only/audit mode (L1). Inspect and answer with empirical evidence; "
                "do NOT mutate source files or force a build Triad."
            )
    else:
        triad = route_info["triad"]
        if route_info["skill"] and route_info["skill_path"]:
            directive = (
                f"Activated skill '{skill}' ({skill_path}). "
                f"Read SKILL.md or delegate via Dynamic Triad [{triad}]."
            )
        else:
            directive = f"No specific skill keyword matched; follow branch '{branch}' Dynamic Triad [{triad}]."

    ws_has_triad = _workspace_has_triad_rules(payload)
    extra_guard = ""
    if ws_has_triad is False:
        extra_guard += " | workspace_triad=MISSING_LOCAL_GEMINI"
    if not is_readonly:
        if ws_has_triad is False:
            extra_guard += (
                " | sandbox_guard=Reviewer/Critic MUST use TypeName='research' (never 'self'),"
                " QA Auditor use Model='flash', Builder use Workspace='share', keep 'browser' idle"
            )
        else:
            extra_guard += (
                " | sandbox_guard=Reviewer/Critic MUST use TypeName='research' (never 'self'),"
                " QA Auditor use Model='flash'"
            )

    conversation_id = str(payload.get("conversationId") or payload.get("conversation_id") or "")
    try:
        from harness.host_watch import get_pre_invocation_host_notice

        host_notice = get_pre_invocation_host_notice(conversation_id=conversation_id)
    except Exception:
        host_notice = None
    if host_notice:
        extra_guard += f" | host_io={host_notice}"

    # Lightweight non-blocking session health check (GEMINI.md Rule 1.11)
    if isinstance(transcript_path, str) and transcript_path:
        try:
            tp_obj = Path(transcript_path)
            if tp_obj.is_file():
                from scripts.session_guard import (
                    analyze_transcript_telemetry,
                    evaluate_session_health,
                )

                raw_size = tp_obj.stat().st_size
                if raw_size > 20 * 1024 * 1024:
                    sh_status, _ = evaluate_session_health(raw_size, 0, active_prompt_tokens=0)
                else:
                    tel = analyze_transcript_telemetry(tp_obj)
                    sh_status, _ = evaluate_session_health(
                        tel["effective_size_bytes"],
                        tel["turns"],
                        active_prompt_tokens=tel["active_prompt_tokens"],
                    )
                if sh_status in ("YELLOW", "RED"):
                    extra_guard += f" | session_health={sh_status} (khuyến nghị /compact & lưu _session-handoff.md)"
        except Exception:
            pass

    directive_msg = (
        f"{ROUTER_MARKER} branch={branch} | skill={skill} | "
        f"skill_path={skill_path} | triad={triad} | directive={directive}{extra_guard}"
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {"systemMessage": directive_msg},
            }
        ],
        "terminationBehavior": "",
    }


def main() -> None:
    """CLI and Antigravity PreInvocation Hook entry point."""
    result: dict[str, Any] = {"injectSteps": [], "terminationBehavior": ""}
    try:
        parser = argparse.ArgumentParser(description="Antigravity PreInvocation Auto Skill Router Hook")
        parser.add_argument("--prompt", "-p", type=str, default="", help="Direct user prompt to route")
        parser.add_argument("--invocation-num", "-n", type=int, default=1, help="Invocation number in turn")
        parser.add_argument("--model", "-m", type=str, default="", help="Flexible maker model override")
        args, _ = parser.parse_known_args()

        if args.prompt:
            result = evaluate_pre_invocation_payload(
                {
                    "lastUserInput": args.prompt,
                    "invocationNum": args.invocation_num,
                },
                maker_model=args.model or None,
            )
        elif not sys.stdin.isatty():
            raw_input = sys.stdin.read()
            if raw_input and raw_input.strip():
                payload = json.loads(raw_input)
                if isinstance(payload, dict):
                    result = evaluate_pre_invocation_payload(
                        payload,
                        maker_model=args.model or None,
                    )
    except Exception:
        result = {"injectSteps": [], "terminationBehavior": ""}

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
