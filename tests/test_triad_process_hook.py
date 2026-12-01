# -*- coding: utf-8 -*-
"""Comprehensive unit and CLI tests for scripts/enforce_triad_process_hook.py (VULN-01A, VULN-01B)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from scripts.enforce_triad_process_hook import (
    GUARD_MARKER,
    _clean_arg_val,
    classify_subagent_role,
    evaluate_hook_payload,
    evaluate_transcript,
    is_exempt_orchestrator_path,
    is_subagent_session,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPO_ROOT / "scripts" / "enforce_triad_process_hook.py"


def _write_transcript(path: Path, steps: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(s, ensure_ascii=False) for s in steps]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _run_hook_cli(payload: dict[str, Any]) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        cwd=str(REPO_ROOT),
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"Hook exited {proc.returncode}: {proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_hooks_json_registers_triad_process_hook_at_stop_3() -> None:
    """Verify .agents/hooks.json (or global hooks.json) registers unified_stop_pipeline.py (timeout 60) and .agent/ is removed."""
    assert not (REPO_ROOT / ".agent").exists()
    cfg_path = (
        (REPO_ROOT / ".agents/hooks.json")
        if (REPO_ROOT / ".agents/hooks.json").is_file()
        else (REPO_ROOT / "hooks.json")
    )
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    stop_list = data["auto-code-harvester"]["Stop"]
    assert len(stop_list) == 1
    normalized_cmd = stop_list[0]["command"].replace("\\", "/")
    assert "scripts/unified_stop_pipeline.py" in normalized_cmd
    assert stop_list[0]["timeout"] == 60


def test_clean_arg_val_unwraps_double_encoded_json_strings() -> None:
    """Verify _clean_arg_val handles both double-encoded Antigravity JSONL args and plain strings."""
    assert _clean_arg_val('"kill_all"') == "kill_all"
    assert _clean_arg_val("kill_all") == "kill_all"
    assert _clean_arg_val('"d:\\\\repo\\\\service.py"') == "d:\\repo\\service.py"
    assert _clean_arg_val("d:\\repo\\service.py") == "d:\\repo\\service.py"
    assert _clean_arg_val(None) == ""


def test_subagent_session_exemptions_allow_direct_builder_mutations(tmp_path: Path) -> None:
    """SubAgent sessions (Builder/Creator/QA) must be allowed to edit repo files directly."""
    target_py = tmp_path / "service.py"

    # 1. Payload parentConversationId
    t_plain = _write_transcript(
        tmp_path / "t_sub_payload.jsonl",
        [
            {"type": "USER_INPUT", "content": "Implement service.py"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "write_file", "args": {"Path": str(target_py)}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Created file."},
            {"type": "PLANNER_RESPONSE", "content": "Done implementing service.py."},
        ],
    )
    assert evaluate_hook_payload(
        {
            "transcriptPath": str(t_plain),
            "parentConversationId": "root-conv-001",
            "terminationReason": "NO_TOOL_CALL",
        }
    ) == {"decision": "allow"}

    # 2. First step is SYSTEM_MESSAGE with [Message] and sender= (real Antigravity SubAgent startup)
    t_sys_msg = _write_transcript(
        tmp_path / "t_sub_sysmsg.jsonl",
        [
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] timestamp=2026-11-09T04:00:00Z sender=0a22b30b content=Build module",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "edit_file", "args": {"Path": str(target_py)}}],
            },
            {"type": "PLANNER_RESPONSE", "content": "Completed build."},
        ],
    )
    assert is_subagent_session(
        [{"type": "SYSTEM_MESSAGE", "content": "[Message] sender=abc"}], {}
    )
    assert _run_hook_cli(
        {"transcriptPath": str(t_sys_msg), "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # 3. Initial USER_INPUT contains # FIXED PREFIX:
    t_prefix = _write_transcript(
        tmp_path / "t_sub_prefix.jsonl",
        [
            {
                "type": "USER_INPUT",
                "content": "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\nYou are the **Builder**.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "edit_file", "args": {"Path": str(target_py)}}],
            },
            {"type": "PLANNER_RESPONSE", "content": "Completed."},
        ],
    )
    assert _run_hook_cli(
        {"transcriptPath": str(t_prefix), "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}


def test_exempt_orchestrator_paths_allowed_without_subagent(tmp_path: Path) -> None:
    """Root Orchestrator may write artifacts in brain/, Obsidian wiki/memory, and .brain/."""
    art_dir = tmp_path / "art_brain"
    payload = {"artifactDirectoryPath": str(art_dir)}
    assert is_exempt_orchestrator_path(str(art_dir / "implementation_plan.md"), payload)
    assert is_exempt_orchestrator_path(
        str(Path.home() / ".gemini" / "antigravity" / "brain" / "conv-1" / "plan.md"), payload
    )
    assert is_exempt_orchestrator_path(str(Path.home() / "Obsidian" / "wiki" / "index.md"), payload)
    assert is_exempt_orchestrator_path(".brain/app_workflows/task-1.json", payload)
    assert is_exempt_orchestrator_path("_session-handoff.md", payload)
    assert is_exempt_orchestrator_path("MEMORY.md", payload)
    assert not is_exempt_orchestrator_path(str(tmp_path / "src" / "pricing.py"), payload)

    t_exempt = _write_transcript(
        tmp_path / "t_exempt.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Lập kế hoạch triển khai"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "write_file",
                        "args": {"Path": str(art_dir / "implementation_plan.md")},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Created plan."},
            {"type": "PLANNER_RESPONSE", "content": "Em gửi Sếp bản kế hoạch triển khai."},
        ],
    )
    assert _run_hook_cli(
        {
            "transcriptPath": str(t_exempt),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "NO_TOOL_CALL",
        }
    ) == {"decision": "allow"}


def test_check_1_blocks_root_direct_code_mutation_without_subagent(tmp_path: Path) -> None:
    """VULN-01A: Root session mutating project file with 0 invoke_subagent calls is blocked."""
    t_path = _write_transcript(
        tmp_path / "t_direct_edit.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Sửa lỗi hàm tính giá"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "edit_file",
                        "args": {"Path": json.dumps(str(tmp_path / "pricing.py"))},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Updated pricing.py"},
            {"type": "PLANNER_RESPONSE", "content": "Em đã sửa xong pricing.py."},
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_path), "terminationReason": "NO_TOOL_CALL"})
    assert res["decision"] == "continue"
    assert GUARD_MARKER in res["reason"]
    assert "pricing.py" in res["reason"]


def test_reactive_wakeup_and_ask_question_exemptions(tmp_path: Path) -> None:
    """Orchestrator stopping turn to await Reactive Wakeup or ask_question must receive allow."""
    # 1. Spawn acknowledgement without wakeup message yet -> awaiting_wakeup == True -> allow
    t_wakeup = _write_transcript(
        tmp_path / "t_wakeup.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng API mới"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "Builder", "Prompt": "Build API"},
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created the following subagent: id=conv-sub-1. "
                    "It will send you a message when it has completed."
                ),
            },
            {"type": "PLANNER_RESPONSE", "content": ""},
        ],
    )
    assert _run_hook_cli(
        {"transcriptPath": str(t_wakeup), "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # 2. fullyIdle is False -> allow immediately
    assert evaluate_hook_payload(
        {"transcriptPath": str(t_wakeup), "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # 3. Last PLANNER_RESPONSE calls ask_question -> allow even after Architect/Builder or before kill_all
    t_ask = _write_transcript(
        tmp_path / "t_ask.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Thiết kế hệ thống"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "ask_question",
                        "args": {"questions": [{"question": "Sếp duyệt phương án nào?", "options": ["A", "B"]}]},
                    }
                ],
            },
        ],
    )
    assert _run_hook_cli(
        {"transcriptPath": str(t_ask), "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}


def test_check_2_blocks_partial_app_triad_and_boilerplate_prompt_spoofing(tmp_path: Path) -> None:
    """Builder prompt mentioning Critic/QA in # FIXED PREFIX: must NOT spoof Critic/QA roles."""
    boiler_prompt = (
        "# FIXED PREFIX: Dynamic Triad Protocol (Maker -> Code Critic -> QA Auditor)\n"
        "You are the **Builder SubAgent**.\n"
        "# VARIABLE TASK BRIEF:\nImplement payment.py"
    )
    role_info = classify_subagent_role(
        {"TypeName": '"self"', "Role": '"Builder SubAgent"', "Prompt": json.dumps(boiler_prompt)}
    )
    assert role_info["is_app_maker"] is True
    assert role_info["is_exec_critic"] is False
    assert role_info["is_qa"] is False

    t_partial = _write_transcript(
        tmp_path / "t_partial.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng thanh toán"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": '"self"',
                            "Role": '"Builder SubAgent"',
                            "Prompt": json.dumps(boiler_prompt),
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created the following subagent: conv-b1. It will send you a message when it has completed.",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=conv-b1 content=READY_FOR_CRITIC",
            },
            {"type": "PLANNER_RESPONSE", "content": "Em bàn giao luôn cho Sếp."},
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_partial), "terminationReason": "NO_TOOL_CALL"})
    assert res["decision"] == "continue"
    assert "Code Critic" in res["reason"]
    assert "QA Auditor" in res["reason"]
    assert "kill_all" in res["reason"]


def test_check_2_allows_complete_tier1_tier2_and_marketing_triads_with_kill_all(
    tmp_path: Path,
) -> None:
    """Complete Tier-1 App Triad, Tier-2 Fast-Track, and Marketing Triad pass once kill_all runs."""
    # 1. Complete Tier-1 App Triad + double-encoded kill_all
    t_tier1 = _write_transcript(
        tmp_path / "t_tier1_ok.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng module order"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder completed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA passed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Đã hoàn tất chu trình Triad và giải phóng SubAgent.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": '"kill_all"'}}],
            },
        ],
    )
    assert _run_hook_cli({"transcriptPath": str(t_tier1), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    # 2. Explicit Tier-2 Hotfix Fast-Track (Builder + QA Auditor + kill_all)
    t_tier2 = _write_transcript(
        tmp_path / "t_tier2_ok.jsonl",
        [
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "content": "Thực hiện Tier 2 fast-track hotfix cho lỗi typo nhỏ",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất hotfix.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert _run_hook_cli({"transcriptPath": str(t_tier2), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    # 3. Marketing Triad: Creator without Researcher/Critic is blocked; full Triad + kill_all passes
    t_mkt_bad = _write_transcript(
        tmp_path / "t_mkt_bad.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Viết kịch bản YouTube mới"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Scriptwriter Creator"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Draft completed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Em gửi kịch bản.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_mkt_bad = _run_hook_cli({"transcriptPath": str(t_mkt_bad), "terminationReason": "NO_TOOL_CALL"})
    assert res_mkt_bad["decision"] == "continue"
    assert "Web Researcher" in res_mkt_bad["reason"]
    assert "Compliance Critic" in res_mkt_bad["reason"]

    t_mkt_ok = _write_transcript(
        tmp_path / "t_mkt_ok.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Viết kịch bản YouTube mới"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Web Researcher"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Dossier ready."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Scriptwriter Creator"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Draft ready."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Compliance Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Bàn giao kịch bản.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert _run_hook_cli({"transcriptPath": str(t_mkt_ok), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }


def test_circuit_breaker_allows_after_two_retries(tmp_path: Path) -> None:
    """Circuit breaker allows stop once [TRIAD-PROCESS-GATE] has fired twice in the same turn."""
    t_cb = _write_transcript(
        tmp_path / "t_cb.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Sửa nhanh file"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "edit_file", "args": {"Path": str(tmp_path / "mod.py")}}],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"{GUARD_MARKER} Retry 1"},
            {"type": "PLANNER_RESPONSE", "content": "Thử lại 1"},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"{GUARD_MARKER} Retry 2"},
            {"type": "PLANNER_RESPONSE", "content": "Thử lại 2"},
        ],
    )
    res_t = evaluate_transcript(t_cb)
    assert res_t["decision"] == "continue"
    assert "[ESCALATED_HARD_STOP]" in res_t["reason"]

    res_cli = _run_hook_cli({"transcriptPath": str(t_cb), "terminationReason": "NO_TOOL_CALL"})
    assert res_cli["decision"] == "continue"
    assert "[ESCALATED_HARD_STOP]" in res_cli["reason"]


def test_rule_1_11_allows_critic_inherit_blocks_qa_inherit(tmp_path: Path) -> None:
    """Rule 1.11: Critic được phép Model='inherit', QA Auditor dùng Model='inherit' bị chặn."""
    t_critic_inherit = _write_transcript(
        tmp_path / "t_critic_inherit.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng module order"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder", "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert _run_hook_cli({"transcriptPath": str(t_critic_inherit), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    t_qa_inherit = _write_transcript(
        tmp_path / "t_qa_inherit.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng module order"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_qa_block = _run_hook_cli({"transcriptPath": str(t_qa_inherit), "terminationReason": "NO_TOOL_CALL"})
    assert res_qa_block["decision"] == "continue"
    assert "Model='inherit'" in res_qa_block["reason"]
    assert "QA Auditor" in res_qa_block["reason"]


@pytest.mark.parametrize(
    "critic_role,bad_model",
    [
        ("Code Critic", "flash"),
        ("Design Reviewer", "flash_lite"),
        ("Compliance Critic", "flash"),
        ("Content Critic", "flash_lite"),
        ("E2E Critic", "flash"),
    ],
)
def test_rule_1_11_blocks_critic_flash_or_flash_lite_allows_inherit(
    tmp_path: Path, critic_role: str, bad_model: str
) -> None:
    """Rule 1.11: Critic phân tích sâu dùng Model='flash'/'flash_lite' bị chặn; dùng Model='inherit' được phép."""
    t_bad = _write_transcript(
        tmp_path / f"t_{critic_role.lower().replace(' ', '_')}_{bad_model}.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm định đầu ra"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": critic_role, "Model": bad_model}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_block = _run_hook_cli({"transcriptPath": str(t_bad), "terminationReason": "NO_TOOL_CALL"})
    assert res_block["decision"] == "continue"
    assert "Quy tắc 1.9" in res_block["reason"]
    assert f"Model='{bad_model}'" in res_block["reason"]
    assert "Model='inherit'" in res_block["reason"]

    t_ok = _write_transcript(
        tmp_path / f"t_{critic_role.lower().replace(' ', '_')}_inherit.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm định đầu ra"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": critic_role, "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_ok = _run_hook_cli({"transcriptPath": str(t_ok), "terminationReason": "NO_TOOL_CALL"})
    assert res_ok == {"decision": "allow"}


def test_fix_a_design_reviewer_with_auditor_role_allows_inherit_model(tmp_path: Path) -> None:
    """Fix-A: Design_Reviewer containing 'Auditor' in role description must NOT be classified as is_qa=True."""
    c = classify_subagent_role({"Role": "Design_Reviewer - Independent Spec Auditor", "Model": "inherit"})
    assert c["is_design_reviewer"] is True
    assert c["is_qa"] is False
    assert c["is_exec_critic"] is False

    # In transcript: Design Reviewer with Model="inherit" must not trigger QA Model="inherit" block
    t_design_inherit = _write_transcript(
        tmp_path / "t_design_inherit.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Review kiến trúc"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "research",
                            "Role": "Design_Reviewer - Independent Spec Auditor",
                            "Model": "inherit",
                        },
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Review complete."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất review.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_design_inherit), "terminationReason": "NO_TOOL_CALL"})
    # It shouldn't block on Model="inherit", decision is allow since it's just design reviewer + kill_all
    assert res["decision"] == "allow"


def test_fix_b_schedule_before_subagent_to_monitor_run_command_allowed(tmp_path: Path) -> None:
    """Fix-B: schedule called before any invoke_subagent to monitor a run_command is not flagged."""
    t_sched_ok = _write_transcript(
        tmp_path / "t_sched_ok.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Khảo sát và xây dựng module"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git log -n 5"}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "schedule", "args": {"DurationSeconds": 45, "Prompt": "Deadman"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Git log completed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder completed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất chu trình Triad.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_sched_ok), "terminationReason": "NO_TOOL_CALL"})
    assert res["decision"] == "allow"


def test_gap1_dr03_subagent_report_path_must_be_read_by_orchestrator(tmp_path: Path) -> None:
    """GAP-1 (DR-01, DR-03): Orchestrator must call read_file on SubAgent's report_path before handoff."""
    report_file = tmp_path / "qa_report.md"
    report_file.write_text("# QA Final Report\nPass 100%\n", encoding="utf-8")

    # 1. Unread report blocks handoff with Rule 1.12 citation
    t_unread = _write_transcript(
        tmp_path / "t_unread_report.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Thực hiện kiểm thử"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=conv-qa content=Audit complete. report_path={report_file.as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_unread = _run_hook_cli(
        {"transcriptPath": str(t_unread), "workspacePaths": [str(tmp_path)], "terminationReason": "NO_TOOL_CALL"}
    )
    assert res_unread["decision"] == "continue"
    assert "Quy tắc 1.10" in res_unread["reason"]
    assert "qa_report.md" in res_unread["reason"]

    # 2. Reading report allows handoff
    t_read = _write_transcript(
        tmp_path / "t_read_report.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Thực hiện kiểm thử"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=conv-qa content=Audit complete. report_path={report_file.as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "read_file", "args": {"Path": str(report_file)}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "# QA Final Report\nPass 100%\n"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất và đã đọc báo cáo QA.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_read = _run_hook_cli(
        {"transcriptPath": str(t_read), "workspacePaths": [str(tmp_path)], "terminationReason": "NO_TOOL_CALL"}
    )
    assert res_read["decision"] == "allow"


def test_gap2_dr02_precision_role_classification_and_marketing_audit(tmp_path: Path) -> None:
    """GAP-2 (DR-02): Content_Critic does not satisfy Compliance_Critic; Design_Reviewer does not satisfy Code Critic."""
    # 1. Marketing Triad with Content Critic only -> Blocked for missing Compliance Critic
    t_mkt_content_only = _write_transcript(
        tmp_path / "t_mkt_content_only.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Viết bài marketing"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Web Researcher"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Dossier ok."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Content Creator"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Draft ok."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Content Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Angle approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Bàn giao.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_mkt = _run_hook_cli({"transcriptPath": str(t_mkt_content_only), "terminationReason": "NO_TOOL_CALL"})
    assert res_mkt["decision"] == "continue"
    assert "Compliance Critic" in res_mkt["reason"]

    # 2. App Triad with Design Reviewer only (no Code Critic) -> Blocked for missing Code Critic
    t_app_design_only = _write_transcript(
        tmp_path / "t_app_design_only.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build feature"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Design Reviewer"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Spec approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Code done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Tests pass."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Bàn giao.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_app = _run_hook_cli({"transcriptPath": str(t_app_design_only), "terminationReason": "NO_TOOL_CALL"})
    assert res_app["decision"] == "continue"
    assert "Code Critic" in res_app["reason"]


def test_gap4_dr04_branch_blindness_vuln05_detection_and_resolution(tmp_path: Path) -> None:
    """GAP-4 (DR-04): Maker on branch/share + QA on inherit without workspace sync triggers VULN-05 continue."""
    # 1. Unsynchronized branch triggers decision == "continue"
    t_branch_blind = _write_transcript(
        tmp_path / "t_branch_blind.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build isolated feature"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "Builder", "Workspace": "branch"},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done in branch."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash", "Workspace": "inherit"},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_bb = _run_hook_cli({"transcriptPath": str(t_branch_blind), "terminationReason": "NO_TOOL_CALL"})
    assert res_bb["decision"] == "continue"
    assert "VULN-05 (Branch Blindness)" in res_bb["reason"]

    # 2. Executing workspace synchronization command allows turn closure
    t_branch_synced = _write_transcript(
        tmp_path / "t_branch_synced.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build isolated feature"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "Builder", "Workspace": "branch"},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done in branch."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git merge builder-branch"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Fast-forward merge."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic approved."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash", "Workspace": "inherit"},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_synced = _run_hook_cli({"transcriptPath": str(t_branch_synced), "terminationReason": "NO_TOOL_CALL"})
    assert res_synced["decision"] == "allow"


def test_content_critic_does_not_satisfy_code_critic_in_app_triad(tmp_path: Path) -> None:
    """AC-2 / DR-02: Content Critic, Angle Critic, Compliance Critic, E2E Critic must NOT satisfy Code Critic in App Triad."""
    for role_name in ("Content Critic", "Angle Critic", "Compliance Critic", "E2E Critic"):
        c = classify_subagent_role({"Role": role_name})
        assert c["is_code_critic"] is False, f"{role_name} wrongly classified as is_code_critic"

    t_app_content_critic = _write_transcript(
        tmp_path / "t_app_content_critic.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng tính năng thanh toán"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Content Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Content reviewed."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Bàn giao.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_app_content_critic), "terminationReason": "NO_TOOL_CALL"})
    assert res["decision"] == "continue"
    assert "Code Critic" in res["reason"]


def test_fix_b_edge_case_schedule_before_subagent_without_run_command_flagged(tmp_path: Path) -> None:
    """Fix-B Edge Case: schedule called before subagent WITHOUT any preceding run_command is flagged."""
    t_sched_no_cmd = _write_transcript(
        tmp_path / "t_sched_no_cmd.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build feature"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "schedule", "args": {"DurationSeconds": 60, "Prompt": "No command timer"}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res = _run_hook_cli({"transcriptPath": str(t_sched_no_cmd), "terminationReason": "NO_TOOL_CALL"})
    assert res["decision"] == "continue"
    assert "Zero-Polling" in res["reason"]


def test_check_1_blocks_shell_file_mutation_without_subagent(tmp_path: Path) -> None:
    """run_command writing project files directly without invoke_subagent must be blocked by Check 1."""
    t_shell = _write_transcript(
        tmp_path / "t_shell_mut.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix app.py"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "Set-Content -Path src/app.py -Value 'print(1)'"},
                    }
                ],
            },
        ],
    )
    res = evaluate_hook_payload({"transcriptPath": str(t_shell)})
    assert res["decision"] == "continue"
    assert "Quy tắc 1.5" in res["reason"]

    # Exempt .brain/ writes via run_command
    t_brain_shell = _write_transcript(
        tmp_path / "t_brain_shell.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Save note"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "Set-Content -Path .brain/note.md -Value 'ok'"},
                    }
                ],
            },
        ],
    )
    res_ok = evaluate_hook_payload({"transcriptPath": str(t_brain_shell)})
    assert res_ok["decision"] == "allow"


def test_browser_subagent_exempt_from_kill_all(tmp_path: Path) -> None:
    """Completed browser subagent stays idle without requiring manage_subagents(kill_all)."""
    t_browser = _write_transcript(
        tmp_path / "t_browser_idle.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Open dashboard in browser"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "browser", "Role": "Browser Preview", "Prompt": "Check UI"},
                    }
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "[Message] sender=browser-1 UI verified."},
            {"type": "PLANNER_RESPONSE", "content": "Done checking UI."},
        ],
    )
    res = evaluate_hook_payload({"transcriptPath": str(t_browser)})
    assert res["decision"] == "allow"


def test_pre_invocation_injects_sandbox_guard_when_workspace_lacks_triad(tmp_path: Path) -> None:
    """auto_skill_router_hook injects workspace_triad=MISSING_LOCAL_GEMINI when GEMINI.md has no Triad."""
    from scripts.auto_skill_router_hook import evaluate_pre_invocation_payload

    ws_empty = tmp_path / "fresh_project"
    ws_empty.mkdir()
    resp = evaluate_pre_invocation_payload(
        {
            "invocationNum": 1,
            "lastUserInput": "Xây app quản lý công việc",
            "workspaceRoot": str(ws_empty),
        }
    )
    assert "ephemeralMessage" not in resp["injectSteps"][0]
    msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "workspace_triad=MISSING_LOCAL_GEMINI" in msg
    assert "TypeName='research'" in msg


def test_critic_with_self_typename_is_blocked(tmp_path: Path) -> None:
    """Critic/Reviewer invoked with TypeName='self' must be blocked by sandbox guard."""
    t_bad = _write_transcript(
        tmp_path / "t_critic_self.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build feature"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Code Critic", "Model": "inherit"}}
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_bad = evaluate_hook_payload({"transcriptPath": str(t_bad)})
    assert res_bad["decision"] == "continue"
    assert "TypeName='self'" in res_bad["reason"]


def test_rule_1_12_ignores_raw_data_tokens_and_batches_multiple_unread_reports(tmp_path: Path) -> None:
    """Rule 1.12 ignores /raw/ token paths and batches all skimmed/unread reports into one continue."""
    from scripts.enforce_triad_process_hook import _is_token_report_artifact

    assert _is_token_report_artifact("D:/proj/raw/payload.json") is False
    assert _is_token_report_artifact("D:/proj/.brain/notes.md") is True
    assert _is_token_report_artifact("D:/proj/artifacts/out.md") is True
    assert _is_token_report_artifact("D:/proj/data/audit_summary.md") is True
    assert _is_token_report_artifact("D:/proj/data/plain_notes.txt") is False

    raw_file = tmp_path / "raw" / "dump.json"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_text('{"ok": true}\n', encoding="utf-8")

    report_1 = tmp_path / "critic_report.md"
    report_1.write_text("# Critic Report\nAll clear.\n", encoding="utf-8")
    report_2 = tmp_path / "qa_report.md"
    report_2.write_text("# QA Report\nPass.\n", encoding="utf-8")
    skimmed_report = tmp_path / "audit_skimmed.md"
    skimmed_report.write_text("\n".join(f"Line {i}" for i in range(1, 45)) + "\n", encoding="utf-8")

    # 1. /raw/ token is ignored when valid report_path is read -> allow
    t_raw_ignored = _write_transcript(
        tmp_path / "t_raw_ignored.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm thử"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": (
                    f"[Message] sender=conv-qa content=Saved raw `{raw_file}` and report_path={report_2.as_posix()}"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "read_file", "args": {"Path": str(report_2)}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "# QA Report\nPass.\n"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_raw = evaluate_hook_payload({"transcriptPath": str(t_raw_ignored), "workspacePaths": [str(tmp_path)]})
    assert res_raw["decision"] == "allow"

    # 2. Multiple unread reports + skimmed report batched into a single continue response
    t_batched = _write_transcript(
        tmp_path / "t_batched_reports.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm thử batch"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=conv-critic report_path={report_1.as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "self",
                            "Role": "QA Auditor",
                            "Model": "flash",
                            "Prompt": f"Inspect {report_1.as_posix()}",
                        },
                    }
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": (
                    f"[Message] sender=conv-qa report_path={report_2.as_posix()} "
                    f"and `{skimmed_report}`"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(skimmed_report), "StartLine": 1, "EndLine": 5}}
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Line 1\nLine 2\n"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_batched = evaluate_hook_payload({"transcriptPath": str(t_batched), "workspacePaths": [str(tmp_path)]})
    assert res_batched["decision"] == "continue"
    assert "Quy tắc 1.10 (Chống đọc lướt Artifact)" in res_batched["reason"]
    assert "Quy tắc 1.10 (Chốt chặn đọc Artifact)" in res_batched["reason"]
    assert str(skimmed_report) in res_batched["reason"]
    assert report_1.as_posix() in res_batched["reason"]
    assert report_2.as_posix() in res_batched["reason"]


def test_rule_1_12_raw_variants_brain_segments_and_deduplicates_paths(tmp_path: Path) -> None:
    """Exclude raw_data/raw_dumps, detect brain/ artifacts, and deduplicate equivalent slash variants."""
    from scripts.enforce_triad_process_hook import _is_token_report_artifact

    assert _is_token_report_artifact("D:/proj/raw_data/items.json") is False
    assert _is_token_report_artifact("D:/proj/raw_dumps/trace.json") is False
    assert _is_token_report_artifact("raw_data/items.json") is False
    assert _is_token_report_artifact("raw_dumps/trace.json") is False
    assert _is_token_report_artifact("D:\\proj\\brain\\conv-1\\notes.md") is True
    assert _is_token_report_artifact("brain/conv-1/notes.md") is True

    dup_report = tmp_path / "dup_report.md"
    dup_report.write_text("# Duplicate Report\nDone.\n", encoding="utf-8")
    win_style = str(dup_report).replace("/", "\\")
    posix_style = dup_report.as_posix()

    t_dup = _write_transcript(
        tmp_path / "t_dup_reports.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm tra dedup"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic done."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=conv-qa report_path={win_style} and `{posix_style}`",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Hoàn tất.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_dup = evaluate_hook_payload({"transcriptPath": str(t_dup), "workspacePaths": [str(tmp_path)]})
    assert res_dup["decision"] == "continue"
    # Should emit the single-report message rather than repeating the same resolved path twice
    assert "Quản đốc chưa đọc báo cáo đầy đủ tại" in res_dup["reason"]
    assert res_dup["reason"].count("dup_report.md") == 1


def test_p0_catch22_research_critic_exempt_run_workflow_and_clean_attempt3_allowed(tmp_path: Path) -> None:
    """P0 Components 0B & 0C: Research Critic needs no report_path, run_workflow counts as delegation, clean retry 3 passes."""
    # 1. Marketing Triad with research Compliance Critic sending [Message] without report_path -> allow (no Catch-22)
    t_mkt_research = _write_transcript(
        tmp_path / "t_mkt_research.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Viết bài marketing"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Web Researcher"}}],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=r1 Dossier complete."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Content Creator"}}],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=c1 Draft complete."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Compliance Critic", "Model": "inherit"}}
                ],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=cc1 VERDICT: APPROVE all 4 pillars pass."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Bàn giao.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert evaluate_hook_payload({"transcriptPath": str(t_mkt_research), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    # 2. run_workflow targeting workflows/app_triad.py is recognized as valid delegation (no kill_all needed)
    t_wf = _write_transcript(
        tmp_path / "t_wf.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Triển khai tính năng qua workflow"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "run_workflow", "args": {"ScriptPath": "workflows/app_triad.py", "Args": {"task": "Build X"}}}
                ],
            },
            {"type": "GENERIC", "status": "DONE", "content": '{"final_status": "APPROVED"}'},
            {"type": "PLANNER_RESPONSE", "content": "Hoàn tất qua app_triad.py."},
        ],
    )
    assert evaluate_hook_payload({"transcriptPath": str(t_wf), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    # 3. Workflow Maker header ("Role: App Builder (Maker).") recognized as subagent session
    t_wf_maker = _write_transcript(
        tmp_path / "t_wf_maker.jsonl",
        [
            {"type": "USER_INPUT", "content": "Role: App Builder (Maker).\nImplement feature X."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "edit_file", "args": {"Path": str(tmp_path / "feature.py")}}],
            },
            {"type": "PLANNER_RESPONSE", "content": "Done."},
        ],
    )
    assert evaluate_hook_payload({"transcriptPath": str(t_wf_maker), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }

    # 4. Clean attempt 3 after 2 prior retries returns allow (not [ESCALATED_HARD_STOP])
    t_clean_attempt3 = _write_transcript(
        tmp_path / "t_clean_attempt3.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Xây dựng module"},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"{GUARD_MARKER} Retry 1"},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"{GUARD_MARKER} Retry 2"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Builder ok."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Critic ok."},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "QA ok."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Đã hoàn tất đầy đủ.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert evaluate_hook_payload({"transcriptPath": str(t_clean_attempt3), "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }





