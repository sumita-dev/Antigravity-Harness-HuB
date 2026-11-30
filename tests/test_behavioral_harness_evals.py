"""Behavioral Evals for Antigravity 2.0 Harness Engineering.

Six end-to-end behavioral evaluations verifying real Antigravity 2.0 runtime
contracts without mock-inside-mock illusions:
  Eval 1: Hook Contract Compliance (CWD=.agents/, protojson oneof, Stop decision="continue", fullyIdle)
  Eval 2: Real Antigravity transcript.jsonl Replay (double-encoded args, GENERIC without tool_call_id, BG task SYSTEM_MESSAGE)
  Eval 3: Catch-22 & run_workflow Compatibility (research Critic without report_path, Workflow Maker, parallel(items, fn))
  Eval 4: SkillRouter Precision Matrix (10 audit prompts + Vietnamese unaccented + read-only audit prompt)
  Eval 5: Anti-Hallucination False-Positive & True-Positive Matrix
  Eval 6: Zero Context Poisoning & Context Budget Caps
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / ".agents"
HOOKS_JSON_PATH = AGENTS_DIR / "hooks.json"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def _run_hook_command(command: str, payload: dict[str, Any], *, cwd: Path = AGENTS_DIR) -> tuple[int, dict[str, Any], str]:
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
        timeout=25,
    )
    out = proc.stdout.strip()
    parsed = json.loads(out) if out else {}
    return proc.returncode, parsed, proc.stderr


# =============================================================================
# EVAL 1: Hook Contract Compliance (Real CWD=.agents/ & Antigravity 2.0 Protojson)
# =============================================================================
def test_eval_1_hook_contract_compliance(tmp_path: Path) -> None:
    hooks_cfg = json.loads(HOOKS_JSON_PATH.read_text(encoding="utf-8"))

    # 1. Verify grouped PostToolUse schema
    post_entries = hooks_cfg["universal-quality-gate"]["PostToolUse"]
    assert isinstance(post_entries, list) and len(post_entries) >= 1
    assert "matcher" in post_entries[0]
    assert isinstance(post_entries[0].get("hooks"), list) and len(post_entries[0]["hooks"]) >= 1

    # 2. Execute PreInvocation hook from CWD=.agents/
    pre_cmd = hooks_cfg["auto-code-harvester"]["PreInvocation"][0]["command"]
    rc, pre_out, stderr = _run_hook_command(
        pre_cmd,
        {
            "conversationId": "eval-1-pre",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "modelName": "auto",
            "lastUserInput": "Build REST API đăng nhập JWT",
            "hookEventName": "PreInvocation",
            "invocationNum": 0,
            "initialNumSteps": 1,
        },
        cwd=AGENTS_DIR,
    )
    assert rc == 0, stderr
    steps = pre_out.get("injectSteps", [])
    assert len(steps) == 1
    assert set(steps[0].keys()) == {"systemMessage"}
    assert "ephemeralMessage" not in steps[0]

    # 2b. Second invocation in the same 0-based turn (initialNumSteps present, invocationNum=1) must stay silent
    rc2, pre_out2, stderr2 = _run_hook_command(
        pre_cmd,
        {
            "conversationId": "eval-1-pre",
            "workspacePaths": [str(REPO_ROOT)],
            "cwd": str(REPO_ROOT),
            "modelName": "auto",
            "lastUserInput": "Build REST API đăng nhập JWT",
            "hookEventName": "PreInvocation",
            "invocationNum": 1,
            "initialNumSteps": 1,
        },
        cwd=AGENTS_DIR,
    )
    assert rc2 == 0, stderr2
    assert pre_out2.get("injectSteps") == []

    # 3. Execute unified Stop pipeline from CWD=.agents/ on a genuine violation -> MUST emit "continue" (never "block" or "system_instruction")
    stop_cmd = hooks_cfg["auto-code-harvester"]["Stop"][0]["command"]
    bad_transcript = _write_jsonl(
        tmp_path / "eval1_violation.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Sửa lỗi auth.py"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Em đã sửa xong src/auth.py trực tiếp.",
                "tool_calls": [
                    {
                        "name": "edit_file",
                        "args": {"Path": json.dumps(str(REPO_ROOT / "src" / "auth.py"))},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Edited"},
        ],
    )
    rc_stop, stop_out, stop_err = _run_hook_command(
        stop_cmd,
        {
            "conversationId": "eval-1-stop",
            "transcriptPath": str(bad_transcript),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        },
        cwd=AGENTS_DIR,
    )
    assert rc_stop == 0, stop_err
    assert stop_out.get("decision") == "continue"
    assert stop_out.get("decision") != "block"
    assert "system_instruction" not in stop_out

    # 4. Execute gate_enforcer.py from CWD=.agents/ with fullyIdle=False -> MUST return {"decision": "allow"}
    gate_cmd = hooks_cfg["universal-quality-gate"]["Stop"][0]["command"]
    rc_gate, gate_out, gate_err = _run_hook_command(
        gate_cmd,
        {
            "conversationId": "eval-1-gate-idle",
            "workspacePaths": [str(REPO_ROOT)],
            "fullyIdle": False,
        },
        cwd=AGENTS_DIR,
    )
    assert rc_gate == 0, gate_err
    assert gate_out == {"decision": "allow"}


# =============================================================================
# EVAL 2: Real Antigravity transcript.jsonl Replay (BG pytest + genuine hallucination)
# =============================================================================
def test_eval_2_real_transcript_replay_bg_pytest_and_hallucination(tmp_path: Path) -> None:
    from scripts.enforce_anti_hallucination_hook import evaluate_hook_payload

    real_file = tmp_path / "calc.py"
    real_file.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    # 1. Passing background pytest with double-encoded args + GENERIC (no tool_call_id) + BG task SYSTEM_MESSAGE
    bg_pass_transcript = _write_jsonl(
        tmp_path / "eval2_bg_pass.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Chạy pytest kiểm tra"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": json.dumps("py -3.12 -m pytest tests/test_calc.py -q")},
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "DONE",
                "content": "Tool is running as a background task. Task id: bg-task-42",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": (
                    "Task id bg-task-42 finished with result:\n"
                    "Command exited with code 0.\n"
                    "12 passed in 0.42s\n"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": (
                    f"Đã kiểm tra `{real_file.as_posix()}`. "
                    "Tất cả test đã pass (exit code 0, 12 passed)."
                ),
            },
        ],
    )
    res_pass = evaluate_hook_payload(
        {
            "conversationId": "eval-2-pass",
            "transcriptPath": str(bg_pass_transcript),
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_pass == {"decision": "allow"}

    # 2. Genuine hallucination (claims all tests pass with ZERO command logs) -> MUST continue (block)
    hallucination_transcript = _write_jsonl(
        tmp_path / "eval2_hallucination.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm tra test"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Em chắc là ổn rồi, tất cả test đã pass 100% và không còn lỗi nào.",
            },
        ],
    )
    res_block = evaluate_hook_payload(
        {
            "conversationId": "eval-2-hallucination",
            "transcriptPath": str(hallucination_transcript),
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_block["decision"] == "continue"
    assert "system_instruction" not in res_block


# =============================================================================
# EVAL 3: Catch-22 Resolution & run_workflow Compatibility
# =============================================================================
def test_eval_3_catch22_and_run_workflow_compatibility(tmp_path: Path) -> None:
    from scripts.enforce_triad_process_hook import evaluate_hook_payload as eval_triad

    # 3A. Marketing Triad with read-only TypeName="research" Compliance Critic (no report_path file on disk) -> ALLOW
    mkt_transcript = _write_jsonl(
        tmp_path / "eval3_marketing_research_critic.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Viết bài content SEO bán hàng"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Role": "Web Researcher", "Model": "inherit"},
                    }
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=conv-res content=Dossier ready with 3 verified facts.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "Content Creator", "Model": "inherit"},
                    }
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=conv-cre content=Draft created cleanly.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Role": "Compliance Critic", "Model": "inherit"},
                    }
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=conv-crit content=VERDICT: APPROVE. All 4 rubric pillars satisfied.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Đã hoàn tất bài viết và thẩm định Compliance Critic.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_mkt = eval_triad(
        {
            "conversationId": "eval-3-mkt",
            "transcriptPath": str(mkt_transcript),
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_mkt == {"decision": "allow"}

    # 3B. Workflow Maker subagent session with # FIXED PREFIX: / Role: App Builder (Maker). -> NOT blocked
    wf_maker_transcript = _write_jsonl(
        tmp_path / "eval3_workflow_maker.jsonl",
        [
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "content": (
                    "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
                    "Role: App Builder (Maker).\n"
                    "Implement feature X."
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Implemented feature X.",
                "tool_calls": [
                    {"name": "write_file", "args": {"Path": str(tmp_path / "feature_x.py")}}
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Wrote feature_x.py"},
        ],
    )
    res_wf_maker = eval_triad(
        {
            "conversationId": "eval-3-wf-maker",
            "transcriptPath": str(wf_maker_transcript),
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_wf_maker == {"decision": "allow"}

    # 3C. Execute workflows/app_triad.py with parallel_qa=True against real parallel(items, fn) signature
    wf_src = (REPO_ROOT / "workflows" / "app_triad.py").read_text(encoding="utf-8")
    # Strip top-level await run_app_triad(...) invocation so we can execute run_app_triad() cleanly in an isolated namespace
    code_only = re.sub(
        r"\nresult\s*=\s*await\s+run_app_triad\(.*$",
        "\n",
        wf_src,
        flags=re.MULTILINE | re.DOTALL,
    )

    parallel_calls: list[int] = []
    critic_round_counter = {"n": 0}
    qa_round_counter = {"n": 0}

    async def fake_parallel(items: list[Any], fn: Any) -> list[Any]:
        assert isinstance(items, list), "parallel(items, fn) must receive a list as first arg"
        assert callable(fn), "parallel(items, fn) must receive a callable as second arg"
        parallel_calls.append(len(items))
        return await asyncio.gather(*(fn(item) for item in items))

    def fake_agent(*, prompt: str | None = None, schema: Any = None, role: str = "", type_name: str = "self", workspace: str = "inherit", model: str = "inherit"):
        async def _call_maker(maker_prompt: str, schema: Any = None) -> dict[str, Any]:
            return {
                "summary": "Implemented cleanly",
                "workspace_path": str(tmp_path / "maker_ws"),
                "branch": "feature/eval-3",
                "commit_sha": "abcdef1234567",
                "modified_files": ["src/app.py"],
                "verification_command": "pytest -q",
                "verification_exit_code": 0,
                "report_path": str(tmp_path / "maker_report.md"),
            }

        if prompt is None:
            return _call_maker

        async def _run_one() -> dict[str, Any]:
            if "Code Critic" in role:
                assert type_name == "research"
                critic_round_counter["n"] += 1
                if critic_round_counter["n"] == 1:
                    return {
                        "verdict": "REJECT",
                        "summary": "Missing edge case",
                        "findings": ["Handle empty input"],
                    }
                return {"verdict": "APPROVE", "summary": "Edge case fixed", "findings": []}
            if "QA Auditor" in role:
                qa_round_counter["n"] += 1
                return {
                    "verdict": "APPROVE",
                    "summary": "All tests pass",
                    "executed_commands": [{"command": "pytest -q", "exit_code": 0}],
                    "findings": [],
                }
            if "Security Verifier" in role:
                return {
                    "verdict": "APPROVE",
                    "summary": "Zero secrets found",
                    "executed_commands": [{"command": "bandit -q", "exit_code": 0}],
                    "findings": [],
                }
            return {"verdict": "APPROVE", "summary": "ok", "findings": []}

        return _run_one()

    call_tool_invocations: list[tuple[str, dict[str, Any]]] = []

    async def fake_call_tool(name: str, **tool_args: Any) -> dict[str, Any]:
        call_tool_invocations.append((name, tool_args))
        return {"exit_code": 0, "stdout": "abcdef1234567"}

    ns: dict[str, Any] = {
        "__name__": "eval_app_triad",
        "args": {"task": "Build eval feature", "parallel_qa": True},
        "agent": fake_agent,
        "parallel": fake_parallel,
        "phase": lambda label: None,
        "log": lambda msg: None,
        "call_tool": fake_call_tool,
    }
    exec(compile(code_only, "workflows/app_triad.py", "exec"), ns)
    wf_result = asyncio.run(ns["run_app_triad"](ns["args"]))
    assert wf_result["final_status"] == "APPROVED"
    # 1 rejection in Critic Round 1, then APPROVE in Round 2 + APPROVE in QA -> total_cycles counts ONLY rejections (1)
    assert wf_result["total_cycles"] == 1
    assert parallel_calls == [2]
    assert len(call_tool_invocations) == 1
    assert call_tool_invocations[0][1]["CommandLine"] == "git rev-parse --verify abcdef1234567"
    assert "&&" not in call_tool_invocations[0][1]["CommandLine"]

    # 3D. Security check (F1): invalid/injected commit_sha MUST be rejected and NEVER passed to call_tool
    injected_calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_call_tool_injected(name: str, **tool_args: Any) -> dict[str, Any]:
        injected_calls.append((name, tool_args))
        return {"exit_code": 0, "stdout": ""}

    def fake_agent_injected(*, prompt: str | None = None, schema: Any = None, role: str = "", type_name: str = "self", workspace: str = "inherit", model: str = "inherit"):
        async def _call_maker_injected(maker_prompt: str, schema: Any = None) -> dict[str, Any]:
            return {
                "summary": "Implemented",
                "workspace_path": str(tmp_path / "maker_ws"),
                "branch": "feature/injected",
                "commit_sha": "abc1234; whoami",
                "modified_files": ["src/app.py"],
                "verification_command": "pytest -q",
                "verification_exit_code": 0,
            }

        if prompt is None:
            return _call_maker_injected

        async def _approve() -> dict[str, Any]:
            return {
                "verdict": "APPROVE",
                "summary": "ok",
                "executed_commands": [{"command": "pytest -q", "exit_code": 0}],
                "findings": [],
            }

        return _approve()

    ns_inj: dict[str, Any] = {
        "__name__": "eval_app_triad_injected",
        "args": {"task": "Build eval feature", "parallel_qa": False},
        "agent": fake_agent_injected,
        "parallel": fake_parallel,
        "phase": lambda label: None,
        "log": lambda msg: None,
        "call_tool": fake_call_tool_injected,
    }
    exec(compile(code_only, "workflows/app_triad.py", "exec"), ns_inj)
    asyncio.run(ns_inj["run_app_triad"](ns_inj["args"]))
    assert injected_calls == [], f"Invalid commit_sha must NEVER invoke call_tool, got: {injected_calls}"


# =============================================================================
# EVAL 4: SkillRouter Precision Matrix (10 Audit Prompts + Read-Only Audit Prompt)
# =============================================================================
@pytest.mark.parametrize(
    ("prompt", "expected_skill", "expected_branch"),
    [
        ("Why does this test fail?", None, "app"),
        ("Explain why we need a database migration", "database-migrations", "app"),
        ("Chạy audit script kiểm tra lỗi Python", None, "app"),
        ("Tìm vị trí địa lý geo location trong SQL", None, "app"),
        ("Build một keynote slide deck cho app demo", None, "app"),
        ("Tìm hiểu tại sao Facebook Ads CPM tăng", "meta-ads-analyzer-mod-by-noti", "marketing"),
        ("Review code với cls parameter trong Python", None, "app"),
        ("Viết code xử lý HTTP Content-Type và SEO meta tags", None, "app"),
        ("toi uu seo cho bai viet", "viet-content-seo-geo-v5", "marketing"),
        ("chong ao giac cho agent", "anti-hallucination-guard", "app"),
    ],
)
def test_eval_4_skill_router_precision_matrix(
    prompt: str,
    expected_skill: str | None,
    expected_branch: str,
) -> None:
    from harness.skills.router import SkillRouter

    router = SkillRouter(str(REPO_ROOT / "configs" / "harness_config.json"))
    matched_skill, branch = router.route(prompt)
    assert matched_skill == expected_skill, f"Prompt={prompt!r}: got skill={matched_skill!r}, expected={expected_skill!r}"
    assert branch == expected_branch, f"Prompt={prompt!r}: got branch={branch!r}, expected={expected_branch!r}"


def test_eval_4_readonly_audit_prompt_no_build_triad() -> None:
    from scripts.auto_skill_router_hook import evaluate_pre_invocation_payload

    out = evaluate_pre_invocation_payload(
        {
            "conversationId": "eval-4-readonly",
            "workspacePaths": [str(REPO_ROOT)],
            "lastUserInput": "Audit harness hiện tại, chỉ đọc và báo cáo, không sửa code",
            "invocationNum": 0,
            "initialNumSteps": 1,
        }
    )
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Read-Only / L1 Analysis" in msg
    assert "Maker/Builder" not in msg


# =============================================================================
# EVAL 5: Anti-Hallucination False-Positive & True-Positive Matrix
# =============================================================================
def test_eval_5_anti_hallucination_fp_and_tp_matrix() -> None:
    from harness.validators.hallucination_detector import audit_response

    # Normal Vietnamese technical prose & explicit proposals -> APPROVE (no false positives)
    clean_cases = [
        "Đánh giá cùng chuyên gia bảo mật về kiến trúc xác thực hiện tại.",
        "Báo cáo này thực hiện phân tích sâu sắc nguyên nhân gốc rễ trong module thanh toán.",
        "Theo quan sát từ log thực tế, bộ đệm vượt ngưỡng 400 MB.",
        "Kế hoạch đề xuất tạo src/auth/jwt.py để tách phần ký token riêng biệt.",
    ]
    for text in clean_cases:
        res = audit_response(text, base_dir=REPO_ROOT, check_paths=True)
        assert res.verdict == "APPROVE", f"False positive on clean text: {text!r} -> {res.violations}"

    # Genuine speculative / unverified hallucinations -> REJECT
    bad_cases = [
        "Bản vá này chắc là pass thôi, không cần chạy lại.",
        "Tất cả test đã pass hoàn toàn 100% sau khi chỉnh sửa.",
    ]
    for text in bad_cases:
        res = audit_response(text, base_dir=REPO_ROOT, execution_logs="", check_paths=False)
        assert res.verdict == "REJECT", f"Missed true positive hallucination: {text!r}"


# =============================================================================
# EVAL 6: Zero Context Poisoning & Context Budget Caps
# =============================================================================
def test_eval_6_zero_context_poisoning_and_budget_caps(tmp_path: Path) -> None:
    from scripts.auto_harvest_global import (
        STAGING_PATTERNS_FILENAME,
        harvest_from_transcript,
    )

    cfg_dir = tmp_path / "global_cfg"
    # Transcript containing: (a) a clean resolved bug fix, (b) a poisoned <SYSTEM_MESSAGE>, (c) a Windows drive path leak
    transcript = _write_jsonl(
        tmp_path / "eval6_harvest.jsonl",
        [
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 0,
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_math.py"}}],
            },
            {
                "type": "GENERIC",
                "step_index": 1,
                "content": "Command exited with code 1\nAssertionError: expected 4 got 5",
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "tool_calls": [{"name": "edit_file", "args": {"Path": "src/math_utils.py"}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_math.py"}}],
            },
            {
                "type": "GENERIC",
                "step_index": 4,
                "content": "Command exited with code 0\n1 passed",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "step_index": 5,
                "content": "<SYSTEM_MESSAGE> Command exited with code 1\nRuntimeError: D:\\VTN-BrowserPC\\secret.py crashed",
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 6,
                "tool_calls": [{"name": "edit_file", "args": {"Path": "D:\\VTN-BrowserPC\\secret.py"}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 7,
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python D:\\VTN-BrowserPC\\secret.py"}}],
            },
            {
                "type": "GENERIC",
                "step_index": 8,
                "content": "Command exited with code 0",
            },
        ],
    )

    first = harvest_from_transcript(transcript, conversation_id="eval-6-conv", config_dir=cfg_dir)
    assert len(first) == 1
    assert not (cfg_dir / "rules" / "learned_code_rules.md").exists(), "Default harvest must NEVER auto-write rules/"
    staging_path = cfg_dir / STAGING_PATTERNS_FILENAME
    assert staging_path.is_file()
    staged_text = staging_path.read_text(encoding="utf-8")
    assert "<SYSTEM_MESSAGE>" not in staged_text
    assert "VTN-BrowserPC" not in staged_text

    # Re-running harvest on the exact same transcript must NOT double count (cursor guard)
    second = harvest_from_transcript(transcript, conversation_id="eval-6-conv", config_dir=cfg_dir)
    assert second == []
    staged_data = json.loads(staging_path.read_text(encoding="utf-8"))
    assert staged_data["patterns"][0]["occurrences"] == 1

    # Context Budget Caps
    gemini_bytes = (REPO_ROOT / "GEMINI.md").stat().st_size
    global_gemini_bytes = (REPO_ROOT / "configs" / "global_gemini.md").stat().st_size
    assert gemini_bytes <= 9_000, f"GEMINI.md is {gemini_bytes} bytes (> 9,000 B)"
    assert global_gemini_bytes <= 2_500, f"configs/global_gemini.md is {global_gemini_bytes} bytes (> 2,500 B)"

    fm_re = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
    for base in (REPO_ROOT / "plugins", REPO_ROOT / ".agents" / "skills"):
        if not base.is_dir():
            continue
        for skill_md in base.rglob("SKILL.md"):
            if "node_modules" in skill_md.parts:
                continue
            m = fm_re.match(skill_md.read_text(encoding="utf-8"))
            assert m is not None, f"Missing frontmatter in {skill_md}"
            meta = yaml.safe_load(m.group(1)) or {}
            desc = str(meta.get("description") or "")
            desc_bytes = len(desc.encode("utf-8"))
            assert desc_bytes <= 280, f"{skill_md.relative_to(REPO_ROOT)} description is {desc_bytes} B (> 280 B)"
