# -*- coding: utf-8 -*-
"""Comprehensive regression test suite for P1 Harness Standardization (P1-1, P1-2, P1-3)."""

from __future__ import annotations

import json
from pathlib import Path
import shlex
import subprocess
import sys
import types
from typing import Any
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO_ROOT / ".agents"
HOOKS_JSON_PATH = (
    AGENTS_DIR / "hooks.json"
    if (AGENTS_DIR / "hooks.json").is_file()
    else (REPO_ROOT / "hooks.json")
)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


def _run_hook_subprocess(command: str, payload: dict[str, Any], cwd: Path) -> tuple[int, dict[str, Any], str]:
    tokens = shlex.split(command, posix=True)
    if tokens and tokens[0] in ("python", "python3", "py"):
        tokens[0] = sys.executable
    proc = subprocess.run(
        tokens,
        cwd=str(cwd),
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    out = proc.stdout.strip()
    return proc.returncode, (json.loads(out) if out else {}), proc.stderr


# =============================================================================
# P1-1: PreToolUse Guard Hook (run_command & invoke_subagent)
# =============================================================================
def test_p1_1_hooks_json_registers_pre_tool_use_and_runs_from_agents_cwd() -> None:
    """Verify .agents/hooks.json registers PreToolUse with grouped schema and executes cleanly from .agents/."""
    hooks_cfg = json.loads(HOOKS_JSON_PATH.read_text(encoding="utf-8"))
    pre_tool_entries = hooks_cfg["universal-quality-gate"]["PreToolUse"]
    assert isinstance(pre_tool_entries, list) and len(pre_tool_entries) >= 1
    group = pre_tool_entries[0]
    assert group["matcher"] == "run_command|invoke_subagent"
    assert isinstance(group["hooks"], list) and len(group["hooks"]) == 1
    handler = group["hooks"][0]
    assert "pre_tool_guard_hook.py" in handler["command"]
    assert handler["timeout"] == 5

    # Run real subprocess from .agents/ CWD (matching Antigravity 2.0)
    rc_allow, out_allow, err_allow = _run_hook_subprocess(
        handler["command"],
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "toolCall": {
                "id": "call_1",
                "name": "run_command",
                "args": {"CommandLine": "pytest tests/test_p1_harness_standard.py -q"},
            },
        },
        cwd=HOOKS_JSON_PATH.parent,
    )
    assert rc_allow == 0, err_allow
    assert out_allow == {"decision": "allow"}

    rc_deny, out_deny, err_deny = _run_hook_subprocess(
        handler["command"],
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "toolCall": {
                "id": "call_2",
                "name": "run_command",
                "args": {"CommandLine": "rm -rf /"},
            },
        },
        cwd=HOOKS_JSON_PATH.parent,
    )
    assert rc_deny == 0, err_deny
    assert out_deny["decision"] == "deny"
    assert out_deny.get("reason")


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "rm -rf /",
        "Remove-Item -Recurse -Force C:\\",
        "Remove-Item -Path C:\\Windows -Recurse -Force",
        "DROP DATABASE production;",
        "git push --force origin main",
        "git push origin main --force",
        "git push -f origin master",
        'rg -n "secret"',
        'grep -rn "TODO"',
        'findstr /i "ERROR"',
        'git status && rg "pattern"',
        'rg "pattern" | head -n 5',
    ],
)
def test_p1_1_pre_tool_guard_denies_destructive_and_stdin_hang_commands(bad_cmd: str) -> None:
    """PreToolUse denies destructive commands, force-push to main/master, and stream search missing path."""
    from scripts.pre_tool_guard_hook import evaluate_pre_tool_payload

    res = evaluate_pre_tool_payload(
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "toolCall": {
                "id": "t-bad",
                "name": "run_command",
                "args": {"CommandLine": bad_cmd},
            },
        }
    )
    assert res["decision"] == "deny", f"Expected deny for: {bad_cmd}, got {res}"
    assert res.get("reason")


@pytest.mark.parametrize(
    "safe_cmd",
    [
        "git status",
        "git push --force origin feature/my-work",
        "git push --force-with-lease origin main",
        "Remove-Item -Recurse -Force ./build_temp",
        'rg -n "pattern" .',
        'rg -n "PreToolUse|PolicyInterceptor" docs/ tests/',
        'grep -E "foo|bar" src/app.py',
        'grep -r "fixme" src/',
        'cat file.txt | grep "pattern"',
        'Get-Content app.log | findstr "ERROR"',
        'findstr /s /i "ERROR" src\\*.py',
        'rg --files src/',
    ],
)
def test_p1_1_pre_tool_guard_allows_safe_commands_and_explicit_paths(safe_cmd: str) -> None:
    """PreToolUse allows safe commands, piped stream searches, and searches with explicit target paths."""
    from scripts.pre_tool_guard_hook import evaluate_pre_tool_payload

    res = evaluate_pre_tool_payload(
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "toolCall": {
                "id": "t-ok",
                "name": "run_command",
                "args": {"CommandLine": safe_cmd},
            },
        }
    )
    assert res == {"decision": "allow"}, f"False positive deny for safe command: {safe_cmd} -> {res}"


@pytest.mark.parametrize(
    "critic_role",
    [
        "Code Critic",
        "Design Reviewer",
        "Compliance Critic",
        "Content Critic",
        "E2E Critic",
        "Apple Design Critic",
    ],
)
def test_p1_1_pre_tool_guard_blocks_self_for_deep_critics_and_allows_research_and_qa(critic_role: str) -> None:
    """PreToolUse immediately denies TypeName='self' for Deep Critic/Reviewer roles, allows 'research' and QA/Builder."""
    from scripts.pre_tool_guard_hook import CRITIC_SELF_DENY_REASON, evaluate_pre_tool_payload

    deny_res = evaluate_pre_tool_payload(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "sub-1",
                "name": "invoke_subagent",
                "args": {"Role": critic_role, "TypeName": "self", "Model": "inherit"},
            },
        }
    )
    assert deny_res == {"decision": "deny", "reason": CRITIC_SELF_DENY_REASON}

    allow_research = evaluate_pre_tool_payload(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "sub-2",
                "name": "invoke_subagent",
                "args": {"Role": critic_role, "TypeName": "research", "Model": "inherit"},
            },
        }
    )
    assert allow_research == {"decision": "allow"}

    # Builder and QA Auditor legitimately use TypeName="self"
    for non_critic_role in ("App Builder", "QA Auditor"):
        res_ok = evaluate_pre_tool_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "id": "sub-3",
                    "name": "invoke_subagent",
                    "args": {"Role": non_critic_role, "TypeName": "self", "Model": "flash"},
                },
            }
        )
        assert res_ok == {"decision": "allow"}


# =============================================================================
# P1-2: Single Source of Truth (Skills, Personas, Circuit Breaker & Model Tiering)
# =============================================================================
def test_p1_2_single_source_of_truth_consistency() -> None:
    """Verify synchronized Model Tiering, read-only sandbox rules, Circuit Breaker tokens, and CLAUDE.md pointer."""
    ddd_text = (REPO_ROOT / "plugins/code/skills/doubt-driven-development/SKILL.md").read_text(encoding="utf-8")
    assert 'Model: "inherit"' in ddd_text
    assert 'TypeName: "research"' in ddd_text
    assert 'Model: "flash"' not in ddd_text
    assert "critic_rounds <= 2" in ddd_text
    assert "total_cycles <= 3" in ddd_text

    upgrade_policy = (REPO_ROOT / "docs/upgrade-policy.md").read_text(encoding="utf-8")
    assert "Deep Critic/Reviewer tiers use `inherit`" in upgrade_policy

    apple_critic = (REPO_ROOT / "agents/app/apple_design_critic.md").read_text(encoding="utf-8")
    assert "[Message]" in apple_critic
    assert 'TypeName="research"' in apple_critic

    app_skill = (REPO_ROOT / "plugins/code/skills/app/SKILL.md").read_text(encoding="utf-8")
    assert "KHÔNG tự ghi file report" in app_skill
    assert "6 pha chính" in app_skill

    lcb_text = (REPO_ROOT / "plugins/code/skills/loop-circuit-breaker/SKILL.md").read_text(encoding="utf-8")
    assert "ESCALATE_HUMAN" not in lcb_text
    assert "ESCALATE" in lcb_text
    assert "tdd-guide" not in lcb_text
    assert "build-error-resolver" not in lcb_text
    assert "code-reviewer" not in lcb_text
    assert ".brain/state.md" in lcb_text

    sdd_text = (REPO_ROOT / "plugins/code/skills/subagent-driven-development/SKILL.md").read_text(encoding="utf-8")
    assert ".brain/sdd/progress.md" in sdd_text
    assert "critic_rounds <= 2" in sdd_text

    registry_text = (REPO_ROOT / "agents/registry.md").read_text(encoding="utf-8")
    content_critic_text = (REPO_ROOT / "agents/marketing/content_critic.md").read_text(encoding="utf-8")
    assert "optional" in registry_text.lower()
    assert "optional" in content_critic_text.lower()

    claude_md = REPO_ROOT / "CLAUDE.md"
    if claude_md.is_file():
        claude_text = claude_md.read_text(encoding="utf-8")
        assert "GEMINI.md" in claude_text
        assert "<!-- gitnexus:start -->" in claude_text
        assert "<!-- gitnexus:end -->" in claude_text


# =============================================================================
# P1-3.1: Google ADK Async Classmethod Bridge & FactGroundingEvaluator
# =============================================================================
def test_p1_3_adk_async_classmethod_signature_no_typeerror() -> None:
    """is_eval_ready() and AgentEvaluatorBridge detect real Google ADK async classmethod without calling cls({})."""
    from harness.eval.evaluator import AgentEvaluatorBridge, TrajectoryEvaluator, is_eval_ready

    called_with: list[dict[str, Any]] = []

    class RealLikeADKAgentEvaluator:
        # Inherits object.__init__(self) -> calling RealLikeADKAgentEvaluator({}) raises TypeError!
        @classmethod
        async def evaluate(
            cls,
            agent_module: str,
            eval_dataset_file_path_or_dir: str,
            num_runs: int = 2,
        ) -> None:
            called_with.append(
                {
                    "agent_module": agent_module,
                    "eval_dataset_file_path_or_dir": eval_dataset_file_path_or_dir,
                    "num_runs": num_runs,
                }
            )
            return None

    fake_mod = types.ModuleType("google.adk.evaluation")
    fake_mod.AgentEvaluator = RealLikeADKAgentEvaluator

    with patch("harness.eval.evaluator.importlib.import_module", return_value=fake_mod):
        assert is_eval_ready() is True

        bridge = AgentEvaluatorBridge()
        assert bridge.is_ready is True

        # Without agent_module/eval_dataset -> cleanly falls back to deterministic without TypeError
        det_res = bridge.evaluate_trajectory(
            {"task_id": "t1", "steps": [{"step": "ARCHITECT"}], "final_verdict": "APPROVE"}
        )
        assert det_res["passed"] is True
        assert det_res["mode"] == "fallback_deterministic"

        # With agent_module + eval_dataset_file_path_or_dir -> executes async classmethod cleanly
        traj_eval = TrajectoryEvaluator()
        adk_res = traj_eval.evaluate(
            [{"step": "ARCHITECT"}],
            {
                "agent_module": "my_agent.agent",
                "eval_dataset_file_path_or_dir": "evals/suite.evalset.json",
                "num_runs": 1,
            },
        )
        assert adk_res["passed"] is True
        assert adk_res["mode"] == "adk_agentic"
        assert len(called_with) == 1
        assert called_with[0]["agent_module"] == "my_agent.agent"


def test_p1_3_fact_grounding_never_auto_passes_zero_claims_on_substantive_text() -> None:
    """FactGroundingEvaluator fails with grounding_ratio=0.0 when non-empty factual text cites 0 claims."""
    from harness.eval.evaluator import FactGroundingEvaluator

    ev = FactGroundingEvaluator()
    dossier = {"claims": [{"id": "claim_01", "fact": "Verified benchmark fact"}]}

    # Substantive text >= 40 chars without any claim citation -> FAIL
    res = ev.evaluate(
        "Thị trường tăng trưởng mạnh 45% trong quý 4 nhờ mở rộng quy mô khách hàng doanh nghiệp.",
        dossier,
    )
    assert res["passed"] is False
    assert res["grounding_ratio"] == 0.0
    assert "No grounded claims referenced" in res["errors"]

    # Explicit opt-in allow_empty_claims=True -> PASS
    res_opt_in = ev.evaluate(
        "Thị trường tăng trưởng mạnh 45% trong quý 4.",
        dossier,
        criteria={"allow_empty_claims": True},
    )
    assert res_opt_in["passed"] is True
    assert res_opt_in["grounding_ratio"] == 1.0

    # Empty text -> PASS
    res_empty = ev.evaluate("", dossier)
    assert res_empty["passed"] is True
    assert res_empty["grounding_ratio"] == 1.0


# =============================================================================
# P1-3.2: Session Guard, Session Diagnostics & Auto Skill Router Session Health
# =============================================================================
def test_p1_3_session_guard_rule_1_11_tokens_and_handoff_path(tmp_path: Path) -> None:
    """session_guard uses Rule 1.11 thresholds (35/40 turns, 350K/550K tokens, 600KB/1000KB) and wiki/projects/."""
    from scripts.session_guard import (
        DEFAULT_HANDOFF_PATH,
        RED_THRESHOLD_BYTES,
        RED_THRESHOLD_TOKENS,
        RED_THRESHOLD_TURNS,
        YELLOW_THRESHOLD_BYTES,
        YELLOW_THRESHOLD_TOKENS,
        YELLOW_THRESHOLD_TURNS,
        check_session,
        evaluate_session_health,
        generate_handoff_content,
    )

    assert YELLOW_THRESHOLD_TURNS == 35
    assert RED_THRESHOLD_TURNS == 40
    assert YELLOW_THRESHOLD_TOKENS == 350_000
    assert RED_THRESHOLD_TOKENS == 550_000
    assert YELLOW_THRESHOLD_BYTES == 600 * 1024
    assert RED_THRESHOLD_BYTES == 1000 * 1024
    assert "wiki/projects/" in DEFAULT_HANDOFF_PATH.as_posix()

    assert evaluate_session_health(100 * 1024, 10, active_prompt_tokens=300_000)[0] == "GREEN"
    assert evaluate_session_health(100 * 1024, 10, active_prompt_tokens=360_000)[0] == "YELLOW"
    assert evaluate_session_health(100 * 1024, 10, active_prompt_tokens=550_000)[0] == "RED"
    assert evaluate_session_health(1000 * 1024, 5, active_prompt_tokens=0)[0] == "RED"

    # check_session uses active_prompt_tokens from transcript
    tp = _write_jsonl(
        tmp_path / "high_tokens.jsonl",
        [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Hello"},
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "content": "Response",
                "input_tokens": 200_000,
                "cache_read_tokens": 360_000,
            },
        ],
    )
    checked = check_session(transcript_path=tp)
    assert checked["status"] == "RED"
    assert checked["active_prompt_tokens"] == 560_000

    handoff_md = generate_handoff_content(
        {"size_bytes": 1024, "turns": 5, "active_prompt_tokens": 560_000, "transcript_path": str(tp)}
    )
    assert "GEMINI.md Điều 1.11" in handoff_md
    assert "wiki/projects/" in handoff_md


def test_p1_3_session_diagnostics_read_file_and_compliance_auditor() -> None:
    """session_diagnostics tracks read_file redundancy and does not misflag Compliance Auditor on inherit."""
    from harness.validators.session_diagnostics import (
        detect_model_inheritance_waste,
        detect_view_file_redundancy,
    )

    records = [
        {"step_index": 1, "tool_calls": [{"name": "read_file", "args": {"Path": "d:/repo/GEMINI.md"}}]},
        {"step_index": 2, "tool_calls": [{"name": "read_file", "args": {"Path": "d:/repo/GEMINI.md"}}]},
        {"step_index": 3, "tool_calls": [{"name": "read_file", "args": {"Path": "d:/repo/GEMINI.md"}}]},
        {
            "step_index": 4,
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {"Role": "Compliance Auditor", "TypeName": "research", "Model": "inherit"},
                }
            ],
        },
        {
            "step_index": 5,
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {"Role": "QA Auditor", "TypeName": "self", "Model": "inherit"},
                }
            ],
        },
    ]

    redundancy = detect_view_file_redundancy(records, threshold=3)
    assert len(redundancy) == 1
    assert redundancy[0]["count"] == 3

    waste = detect_model_inheritance_waste(records)
    assert len(waste) == 1
    assert waste[0]["role"] == "QA Auditor"


def test_p1_3_auto_skill_router_attaches_session_health_tag(tmp_path: Path) -> None:
    """auto_skill_router_hook attaches non-blocking session_health=YELLOW|RED notice on heavy transcripts."""
    from scripts.auto_skill_router_hook import evaluate_pre_invocation_payload

    tp_red = _write_jsonl(
        tmp_path / "router_red.jsonl",
        [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Old turn"},
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "content": "Done",
                "input_tokens": 150_000,
                "cache_read_tokens": 410_000,
            },
        ],
    )
    out = evaluate_pre_invocation_payload(
        {
            "conversationId": "conv-sh-red",
            "workspacePaths": [str(REPO_ROOT)],
            "transcriptPath": str(tp_red),
            "lastUserInput": "Triển khai tính năng mới",
            "invocationNum": 0,
            "initialNumSteps": 2,
        }
    )
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "session_health=RED" in msg
    assert "/compact" in msg


# =============================================================================
# P1-3.3: Repro-First Verifier (run_test=False & exit_code 2 vs 1)
# =============================================================================
def test_p1_3_repro_first_verifier_unverified_and_syntax_error_vs_real_failure(tmp_path: Path) -> None:
    """run_test=False returns UNVERIFIED (is_valid=False); pytest exit_code 2 returns TEST_ERROR, exit_code 1 RED_CONFIRMED."""
    from harness.validators.repro_first_verifier import verify_repro_first

    # 1. run_test=False -> UNVERIFIED, is_valid=False
    f_unverified = tmp_path / "test_issue_201.py"
    f_unverified.write_text("def test_x(): assert False\n", encoding="utf-8")
    res_unv = verify_repro_first(tmp_path, "201", run_test=False, expected_status="RED")
    assert res_unv.is_valid is False
    assert res_unv.status == "UNVERIFIED"

    # 2. Syntax/collection error (pytest exit code 2) -> TEST_ERROR, is_valid=False
    f_syntax = tmp_path / "test_issue_202.py"
    f_syntax.write_text("def test_broken(:\n    pass\n", encoding="utf-8")
    res_syn = verify_repro_first(tmp_path, "202", run_test=True, expected_status="RED")
    assert res_syn.is_valid is False
    assert res_syn.status == "TEST_ERROR"
    assert res_syn.exit_code == 2

    # 3. Genuine failing test (pytest exit code 1) -> RED_CONFIRMED, is_valid=True
    f_real = tmp_path / "test_issue_203.py"
    f_real.write_text("def test_real_bug():\n    assert 1 == 2\n", encoding="utf-8")
    res_real = verify_repro_first(tmp_path, "203", run_test=True, expected_status="RED")
    assert res_real.is_valid is True
    assert res_real.status == "RED_CONFIRMED"
    assert res_real.exit_code == 1


# =============================================================================
# P1-3.4: Auto Harvest Global (Parallel Tool Calls & Ignore read_file)
# =============================================================================
def test_p1_3_auto_harvest_ignores_read_file_and_pairs_parallel_tool_calls() -> None:
    """auto_harvest_global never flags read_file text as command failure and pairs parallel tool calls by id/index."""
    from scripts.auto_harvest_global import harvest_patterns_from_steps

    # 1. read_file containing ValueError & Traceback must NEVER trigger false error harvest
    read_file_steps = [
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [
                {"id": "tc_read", "name": "read_file", "args": {"Path": "src/errors.py"}},
            ],
        },
        {
            "step_index": 2,
            "type": "GENERIC",
            "status": "DONE",
            "tool_call_id": "tc_read",
            "content": "Traceback (most recent call last):\nValueError: Example error docstring in file",
        },
        {
            "step_index": 3,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "edit_file", "args": {"Path": "src/errors.py", "Description": "Edit comment"}}],
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}],
        },
        {
            "step_index": 5,
            "type": "GENERIC",
            "status": "DONE",
            "content": "Command exited with code 0.\n1 passed",
        },
    ]
    assert harvest_patterns_from_steps(read_file_steps, conversation_id="conv-read-fp") == []

    # 2. Parallel tool calls [run_command(pytest), read_file(notes.py)] paired accurately (NOT both bound to tcs[-1])
    parallel_steps = [
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [
                {"id": "tc_cmd", "name": "run_command", "args": {"CommandLine": "pytest tests/test_core.py"}},
                {"id": "tc_doc", "name": "read_file", "args": {"Path": "docs/guide.md"}},
            ],
        },
        # Out-of-order response using tool_call_id: read_file finishes first with fake error text (must be ignored)
        {
            "step_index": 2,
            "type": "GENERIC",
            "status": "DONE",
            "tool_call_id": "tc_doc",
            "content": "KeyError: documented example error",
        },
        # run_command finishes second with real TypeError failure (must be captured with CommandLine='pytest tests/test_core.py')
        {
            "step_index": 3,
            "type": "GENERIC",
            "status": "ERROR",
            "tool_call_id": "tc_cmd",
            "content": "Command exited with code 1.\nTypeError: unsupported operand type(s)",
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": "src/core.py", "Description": "Coerce int operand"}}
            ],
        },
        {
            "step_index": 5,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_core.py"}}],
        },
        {
            "step_index": 6,
            "type": "GENERIC",
            "status": "DONE",
            "content": "Command exited with code 0.\n1 passed",
        },
    ]
    harvested = harvest_patterns_from_steps(parallel_steps, conversation_id="conv-parallel")
    assert len(harvested) == 1
    assert harvested[0]["error_type"] == "TypeError"
    assert harvested[0]["command"] == "pytest tests/test_core.py"


# =============================================================================
# Critic Round 1 Regression Tests (P1 PreToolUse, Policy, Harvest, Diagnostics)
# =============================================================================
def test_critic_r1_pre_tool_guard_edge_cases_powershell_sql_git_and_critic_names() -> None:
    """Verify anchored Remove-Item, DB-client SQL scope, /dev/null & substring safety, git -C/+main/feature/main, and code_critic_1."""
    from scripts.pre_tool_guard_hook import CRITIC_SELF_DENY_REASON, evaluate_pre_tool_payload

    def _run_cmd_decision(cmd: str) -> dict[str, Any]:
        return evaluate_pre_tool_payload(
            {
                "hookEventName": "PreToolUse",
                "workspacePaths": [str(REPO_ROOT)],
                "cwd": str(REPO_ROOT),
                "toolCall": {"id": "c-r1", "name": "run_command", "args": {"CommandLine": cmd}},
            }
        )

    # 1. Remove-Item: valid workspace/temp path ALLOWED, drive root DENIED
    assert _run_cmd_decision(r"Remove-Item -Recurse -Force C:\temp\build") == {"decision": "allow"}
    assert _run_cmd_decision(r"Remove-Item -Recurse -Force C:\\")["decision"] == "deny"
    assert _run_cmd_decision("Remove-Item -Recurse -Force C:\\")["decision"] == "deny"

    # 2. SQL & /dev/null & substring safety ("model " must not trigger "del ", rg DROP DATABASE allowed, psql denied)
    assert _run_cmd_decision('rg "DROP DATABASE" tests/') == {"decision": "allow"}
    assert _run_cmd_decision("python -c \"print('model /dev/null')\"") == {"decision": "allow"}
    assert _run_cmd_decision('psql -c "DROP DATABASE prod;"')["decision"] == "deny"

    # 3. Git force-push: feature/main & fix/master ALLOWED; git -C repo push --force origin main & +main DENIED
    assert _run_cmd_decision("git push -f origin feature/main") == {"decision": "allow"}
    assert _run_cmd_decision("git push -f origin fix/master") == {"decision": "allow"}
    assert _run_cmd_decision("git -C repo push --force origin main")["decision"] == "deny"
    assert _run_cmd_decision("git push -f origin +main")["decision"] == "deny"
    assert _run_cmd_decision("git push origin +master")["decision"] == "deny"

    # 4. Deep Critic TypeName='self' with underscore/digit suffixes (code_critic_1, p0_code_critic, design_reviewer_r2)
    for critic_name in ("code_critic_1", "p0_code_critic", "design_reviewer_r2"):
        res = evaluate_pre_tool_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "id": "sub-r1",
                    "name": "invoke_subagent",
                    "args": {"Name": critic_name, "TypeName": "self", "Model": "inherit"},
                },
            }
        )
        assert res == {"decision": "deny", "reason": CRITIC_SELF_DENY_REASON}, f"Missed {critic_name}: {res}"


def test_critic_r1_auto_harvest_read_file_never_closes_active_errors() -> None:
    """read_file containing 'Command exited with code 0' MUST NOT close active_errors or resolve patterns."""
    from scripts.auto_harvest_global import harvest_patterns_from_steps

    steps = [
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"id": "c1", "name": "run_command", "args": {"CommandLine": "pytest tests/test_x.py"}}],
        },
        {
            "step_index": 2,
            "type": "GENERIC",
            "status": "ERROR",
            "tool_call_id": "c1",
            "content": "Command exited with code 1.\nAssertionError: x != 2",
        },
        {
            "step_index": 3,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"id": "c2", "name": "edit_file", "args": {"Path": "src/x.py", "Description": "Fix x"}}],
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"id": "c3", "name": "read_file", "args": {"Path": "logs/old_run.txt"}}],
        },
        {
            "step_index": 5,
            "type": "GENERIC",
            "status": "DONE",
            "tool_call_id": "c3",
            "content": "Command exited with code 0.\n10 passed in 0.1s",
        },
    ]
    assert harvest_patterns_from_steps(steps, conversation_id="conv-read-no-close") == []


def test_critic_r1_session_diagnostics_41_tool_steps_in_one_user_turn_not_excessive_waste() -> None:
    """41 lightweight tool steps inside 1 single USER_INPUT turn MUST NOT be flagged EXCESSIVE_WASTE."""
    from harness.validators.session_diagnostics import diagnose_session

    records: list[dict[str, Any]] = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Inspect repository"},
    ]
    for i in range(1, 42):
        records.append(
            {
                "step_index": i,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "content": f"Step {i} inspected",
                "tool_calls": [{"name": "read_file", "args": {"Path": f"d:/repo/file_{i}.py"}}],
            }
        )

    report = diagnose_session(records)
    assert report.verdict == "CLEAN", f"Unexpected verdict={report.verdict}, recs={report.recommendations}"

