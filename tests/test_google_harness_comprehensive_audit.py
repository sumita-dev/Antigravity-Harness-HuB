"""Comprehensive empirical audit & regression suite for Google Antigravity 2.0 Harness Hub.

Covers T01 through T12:
- T01: Incident 0e44a129 asymmetric Triad trap & passing Triad protocol proof
- T02: PreInvocation Artifact Proceed blindness & SubAgent router injection leak
- T03: Cross-scope Rule vs Hook sandbox_guard asymmetry
- T04: Native run_workflow worker false positive in Triad Stop hook
- T05: Anti-Hallucination remote POSIX path false positive on Windows
- T06: Anti-Hallucination Stop hook unfiltered execution on SubAgent sessions
- T07: Triad Check 4 non-existent report_path bypass & token over-capture
- T08: Workflow scripts deterministic gates & workspace/network isolation gaps
- T09: AGENTS.md gitignored .claude skill references & clean-worktree hallucination trap
- T10: Google Antigravity 2.0 customization & skill frontmatter compliance
- T11: Core ChiefOrchestrator, AppWorkflowStore actor separation & Unified Stop perf
- T12: Global vs Workspace hook deferral & external non-Harness folder leak
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any

import pytest
import yaml

from harness.app_workflow import AppWorkflowStore, WorkflowError
from harness.evidence_cache import EvaluationCache, EvidenceTreeBuilder
from harness.memory.harvester import LearningHarvester
from harness.memory.trajectory import TrajectoryStore
from harness.orchestrator import ChiefOrchestrator
from harness.quality_gate import Verdict
from harness.skills.curator import SkillCurator
from harness.skills.manager import SkillManager
from harness.state_machine import HarnessState
from harness.validators.hallucination_detector import verify_file_paths
from scripts import (
    auto_harvest_global,
    auto_skill_router_hook,
    enforce_anti_hallucination_hook,
    enforce_triad_process_hook,
    lint_harness_skills,
    unified_stop_pipeline,
)
from scripts._hook_common import (
    _should_defer_global_hook_to_workspace,
    is_external_non_triad_workspace,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_jsonl(path: Path, steps: list[dict[str, Any]]) -> Path:
    lines = [json.dumps(step, ensure_ascii=False) for step in steps]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _load_workflow_helpers(workflow_path: Path) -> dict[str, Any]:
    """Load pure helper functions and schemas from a run_workflow script without top-level await."""
    source = workflow_path.read_text(encoding="utf-8")
    full_tree = compile(
        source,
        str(workflow_path),
        "exec",
        flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
    )
    safe_body = [
        node
        for node in full_tree.body
        if isinstance(
            node,
            (
                ast.Import,
                ast.ImportFrom,
                ast.Assign,
                ast.AnnAssign,
                ast.FunctionDef,
                ast.AsyncFunctionDef,
            ),
        )
        and not any(isinstance(sub, ast.Await) for sub in ast.walk(node) if not isinstance(node, ast.AsyncFunctionDef))
    ]
    mod = ast.Module(body=safe_body, type_ignores=[])
    ast.fix_missing_locations(mod)
    namespace: dict[str, Any] = {"__name__": f"wf_{workflow_path.stem}"}
    exec(compile(mod, str(workflow_path), "exec"), namespace)
    return namespace


def test_t01_incident_0e44a129_asymmetric_triad_trap(tmp_path: Path) -> None:
    """Reproduce both [ESCALATED_HARD_STOP] cascades from 0e44a129 and prove the exact passing Triad."""
    # (a) Turn 1: Direct .gitignore edit -> retry with Code Critic (research) + QA Auditor (research, no report_path)
    turn1_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Add cache entry to .gitignore"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "edit_file",
                    "args": {
                        "Path": str(tmp_path / ".gitignore"),
                        "Target": "*.log",
                        "Replacement": "*.log\n.cache/",
                    },
                }
            ],
            "content": "Updated .gitignore directly.",
        },
    ]
    t1_file = _write_jsonl(tmp_path / "t01_turn1.jsonl", turn1_steps)
    strike1_a = enforce_triad_process_hook.evaluate_transcript(t1_file, max_retries=1)
    assert strike1_a["decision"] == "continue"
    assert "[TRIAD-PROCESS-GATE]" in strike1_a["reason"]
    assert "Quy tắc 1.5" in strike1_a["reason"]

    # Inject Strike 1 feedback, then Orchestrator retries with Builder + Code Critic(research) + QA(research, no report_path)
    turn1_steps.extend(
        [
            {"type": "SYSTEM_MESSAGE", "source": "HOOK", "content": strike1_a["reason"]},
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "self",
                            "Role": "Builder",
                            "Model": "inherit",
                            "Prompt": "Verify and own .gitignore update",
                        },
                    },
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "research",
                            "Role": "Code Critic",
                            "Model": "inherit",
                            "Prompt": "Review .gitignore diff",
                        },
                    },
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "research",
                            "Role": "QA Auditor",
                            "Model": "flash",
                            "Prompt": "Audit .gitignore diff",
                        },
                    },
                ],
                "tool_responses": [
                    {
                        "name": "invoke_subagent",
                        "output": 'Created the following subagent: {"conversationId": "b-t1"}',
                    },
                    {
                        "name": "invoke_subagent",
                        "output": 'Created the following subagent: {"conversationId": "c-t1"}',
                    },
                    {
                        "name": "invoke_subagent",
                        "output": 'Created the following subagent: {"conversationId": "q-t1"}',
                    },
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=b-t1 content=Verified .gitignore update.",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=c-t1 content=Verdict: APPROVE",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=q-t1 content=Verdict: APPROVE (read-only research cannot write report)",
            },
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
                "tool_responses": [{"name": "manage_subagents", "output": "Terminated all subagents."}],
                "content": "Completed Turn 1.",
            },
        ]
    )
    # Verify read-only QA Auditor (TypeName='research') no longer deadlocks on missing physical report_path
    _write_jsonl(t1_file, turn1_steps)
    qa_research_res = enforce_triad_process_hook.evaluate_transcript(t1_file, max_retries=1)
    assert qa_research_res == {"decision": "allow"}

    # Verify approved /learn customization proposal allows meta-doc edits without forcing Critic+QA
    learn_steps: list[dict[str, Any]] = [
        {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "content": (
                f"Comments on artifact URI: file:///{tmp_path.as_posix()}/learning_proposal.md\n\n"
                "The user has approved this document.\n\n<USER_REQUEST>\n\n</USER_REQUEST>"
            ),
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "edit_file",
                    "args": {
                        "Path": str(tmp_path / "GEMINI.md"),
                        "Target": "old",
                        "Replacement": "new",
                    },
                }
            ],
            "content": "Applied approved /learn customization.",
        },
    ]
    learn_file = _write_jsonl(tmp_path / "t01_learn_approved.jsonl", learn_steps)
    assert enforce_triad_process_hook.evaluate_transcript(learn_file) == {"decision": "allow"}

    # Negative check 1: Direct foo.py edit under learning_proposal.md approval MUST still block
    learn_direct_py = _write_jsonl(
        tmp_path / "t01_learn_direct_py.jsonl",
        [
            learn_steps[0],
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {
                        "name": "edit_file",
                        "args": {"Path": str(tmp_path / "foo.py"), "Target": "a", "Replacement": "b"},
                    }
                ],
                "content": "Mutated foo.py directly.",
            },
        ],
    )
    assert enforce_triad_process_hook.evaluate_transcript(learn_direct_py)["decision"] == "continue"

    # Negative check 2: Builder editing foo.py under learning_proposal.md approval MUST NOT waive Critic/QA
    learn_builder_rep = tmp_path / "learn_builder_py_report.md"
    learn_builder_rep.write_text("# Builder PY\nLine 2\nLine 3\n", encoding="utf-8")
    learn_builder_py = _write_jsonl(
        tmp_path / "t01_learn_builder_py.jsonl",
        [
            learn_steps[0],
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "self",
                            "Role": "App Builder",
                            "Model": "inherit",
                            "Prompt": "Edit foo.py",
                        },
                    }
                ],
                "tool_responses": [
                    {"name": "invoke_subagent", "output": 'Created the following subagent: {"conversationId": "b-learn-py"}'}
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=b-learn-py content=Edited foo.py. report_path: {learn_builder_rep.as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(learn_builder_rep)}},
                    {"name": "manage_subagents", "args": {"Action": "kill_all"}},
                ],
                "tool_responses": [
                    {"name": "read_file", "output": "Showing lines 1-3 of 3"},
                    {"name": "manage_subagents", "output": "Killed all."},
                ],
                "content": "Done editing foo.py without Critic/QA.",
            },
        ],
    )
    assert enforce_triad_process_hook.evaluate_transcript(learn_builder_py)["decision"] == "continue"

    # (b) Turn 2: Builder (self) edits .md without Critic/QA -> retry with Code Critic (self) + QA (self, flash)
    builder_rep_2 = tmp_path / "builder_t2_report.md"
    builder_rep_2.write_text("# Builder T2\nLine 2\nLine 3\nLine 4\n", encoding="utf-8")
    turn2_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Update docs/notes.md"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "App Builder",
                        "Model": "inherit",
                        "Workspace": "inherit",
                        "Prompt": "Edit docs/notes.md",
                    },
                }
            ],
            "tool_responses": [
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "b-t2"}',
                }
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=b-t2 content=Edited docs/notes.md. report_path: {builder_rep_2.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(builder_rep_2)}},
                {"name": "manage_subagents", "args": {"Action": "kill_all"}},
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-4 of 4"},
                {"name": "manage_subagents", "output": "Killed all."},
            ],
            "content": "Done without Critic/QA.",
        },
    ]
    t2_file = _write_jsonl(tmp_path / "t01_turn2.jsonl", turn2_steps)
    strike1_b = enforce_triad_process_hook.evaluate_transcript(t2_file, max_retries=1)
    assert strike1_b["decision"] == "continue"
    assert "Code Critic" in strike1_b["reason"]
    assert "QA Auditor" in strike1_b["reason"]

    qa_rep_2 = tmp_path / "qa_t2_report.md"
    qa_rep_2.write_text("# QA T2\nLine 2\nLine 3\nLine 4\n", encoding="utf-8")
    turn2_steps.extend(
        [
            {"type": "SYSTEM_MESSAGE", "source": "HOOK", "content": strike1_b["reason"]},
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "self",
                            "Role": "Code Critic",
                            "Model": "inherit",
                            "Prompt": f"Review {builder_rep_2.as_posix()}",
                        },
                    },
                    {
                        "name": "invoke_subagent",
                        "args": {
                            "TypeName": "self",
                            "Role": "QA Auditor",
                            "Model": "flash",
                            "Workspace": "inherit",
                            "Prompt": f"Audit {builder_rep_2.as_posix()}",
                        },
                    },
                ],
                "tool_responses": [
                    {
                        "name": "invoke_subagent",
                        "output": 'Created the following subagent: {"conversationId": "c-t2"}',
                    },
                    {
                        "name": "invoke_subagent",
                        "output": 'Created the following subagent: {"conversationId": "q-t2"}',
                    },
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=c-t2 content=Verdict: APPROVE",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=q-t2 content=Verdict: APPROVE. report_path: {qa_rep_2.as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(qa_rep_2)}},
                    {"name": "manage_subagents", "args": {"Action": "kill_all"}},
                ],
                "tool_responses": [
                    {"name": "read_file", "output": "Showing lines 1-4 of 4"},
                    {"name": "manage_subagents", "output": "Killed all."},
                ],
                "content": "Retried with Code Critic as self.",
            },
        ]
    )
    _write_jsonl(t2_file, turn2_steps)
    raw_t2_violation = enforce_triad_process_hook.evaluate_transcript(t2_file, max_retries=5)
    assert raw_t2_violation["decision"] == "continue"
    assert "Cấm dùng TypeName='self' cho Code Critic" in raw_t2_violation["reason"]

    hard_stop_2 = enforce_triad_process_hook.evaluate_transcript(t2_file, max_retries=1)
    assert hard_stop_2["decision"] == "continue"
    assert "[ESCALATED_HARD_STOP]" in hard_stop_2["reason"]

    # (c) Exact passing combination: Builder=self -> Code Critic=research(inherit) -> QA Auditor=self(flash) + report_path + full read + kill_all
    builder_ok = tmp_path / "builder_ok_report.md"
    qa_ok = tmp_path / "qa_ok_report.md"
    builder_ok.write_text("# Builder OK\nModified target.\nExit code 0.\n", encoding="utf-8")
    qa_ok.write_text("# QA OK\nVerified target.\nExit code 0.\n", encoding="utf-8")

    passing_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Implement clean feature"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "App Builder",
                        "Model": "inherit",
                        "Workspace": "inherit",
                        "Prompt": "Implement clean feature",
                    },
                }
            ],
            "tool_responses": [
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "b-ok"}',
                }
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=b-ok content=Verdict: PASS | report_path: {builder_ok.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(builder_ok)}},
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "research",
                        "Role": "Code Critic",
                        "Model": "inherit",
                        "Prompt": f"Critique changes in {builder_ok.as_posix()}",
                    },
                },
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-3 of 3"},
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "c-ok"}',
                },
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=c-ok content=Verdict: APPROVE | Zero GAPs.",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "QA Auditor",
                        "Model": "flash",
                        "Workspace": "inherit",
                        "Prompt": f"Verify tests referencing {builder_ok.as_posix()}",
                    },
                }
            ],
            "tool_responses": [
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "q-ok"}',
                }
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=q-ok content=Verdict: APPROVE | exit code 0 | report_path: {qa_ok.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(qa_ok)}},
                {"name": "manage_subagents", "args": {"Action": "kill_all"}},
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-3 of 3"},
                {"name": "manage_subagents", "output": "Killed all subagents."},
            ],
            "content": "Completed full Triad cleanly.",
        },
    ]
    ok_file = _write_jsonl(tmp_path / "t01_passing.jsonl", passing_steps)
    ok_decision = enforce_triad_process_hook.evaluate_transcript(
        ok_file,
        payload={"workspacePaths": [str(tmp_path)]},
    )
    assert ok_decision == {"decision": "allow"}


def test_t02_pre_invocation_artifact_proceed_blindness_and_subagent_injection(tmp_path: Path) -> None:
    """Verify PreInvocation router extracts Artifact Proceed approval text and isolates SubAgent sessions."""
    # (a) Artifact Proceed empty <USER_REQUEST> falls back to outer approval text
    proceed_input = (
        f"Comments on artifact URI: file:///{tmp_path.as_posix()}/learning_proposal.md\n\n"
        "The user has approved this document.\n\n\n"
        "<USER_REQUEST>\n\n</USER_REQUEST>"
    )
    extracted = auto_skill_router_hook._extract_clean_user_input(proceed_input)
    assert "learning_proposal.md" in extracted
    assert "The user has approved this document." in extracted

    res_proceed = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 4,
            "lastUserInput": proceed_input,
            "workspacePaths": [str(REPO_ROOT)],
        }
    )
    assert len(res_proceed["injectSteps"]) == 1
    proceed_msg = res_proceed["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[AUTO-SKILL-ROUTER]" in proceed_msg

    # (b) SubAgent worker session receives empty_response (never polluted with Root Orchestrator directives)
    res_subagent = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 2,
            "isSubagent": True,
            "parentConversationId": "parent-123",
            "lastUserInput": "Role: QA Auditor. Verify and write qa_report.md",
            "workspacePaths": [str(REPO_ROOT)],
        }
    )
    assert res_subagent["injectSteps"] == []

    sub_tp = _write_jsonl(
        tmp_path / "t02_sub_tr.jsonl",
        [{"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=p-1 content=Run QA"}],
    )
    res_sub_tr = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 1,
            "transcriptPath": str(sub_tp),
            "lastUserInput": "Run QA checks",
            "workspacePaths": [str(REPO_ROOT)],
        }
    )
    assert res_sub_tr["injectSteps"] == []

    # Turn-0 workflow worker before transcript.jsonl exists on disk must also return empty_response
    res_turn0_worker = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 1,
            "transcriptPath": str(tmp_path / "not_created_yet.jsonl"),
            "lastUserInput": (
                "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
                "Role: App Builder (Maker).\n"
                "Implement clean feature."
            ),
            "workspacePaths": [str(REPO_ROOT)],
        }
    )
    assert res_turn0_worker["injectSteps"] == []


def test_t03_cross_scope_rule_vs_hook_asymmetry(tmp_path: Path) -> None:
    """Verify symmetric sandbox_guard injection across workspaces and explicit self-ban in GEMINI.md."""
    res_main_ws = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 1,
            "lastUserInput": "Implement feature parser in app",
            "workspacePaths": [str(REPO_ROOT)],
        }
    )
    assert len(res_main_ws["injectSteps"]) == 1
    main_directive = res_main_ws["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "sandbox_guard=Reviewer/Critic MUST use TypeName='research'" in main_directive
    assert "QA Auditor use Model='flash'" in main_directive

    external_ws = tmp_path / "external_project"
    external_ws.mkdir()
    res_ext_ws = auto_skill_router_hook.evaluate_pre_invocation_payload(
        {
            "invocationNum": 0,
            "initialNumSteps": 1,
            "lastUserInput": "Implement feature parser in app",
            "workspacePaths": [str(external_ws)],
        }
    )
    ext_directive = res_ext_ws["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "workspace_triad=MISSING_LOCAL_GEMINI" in ext_directive
    assert "sandbox_guard=Reviewer/Critic MUST use TypeName='research'" in ext_directive

    gemini_path = REPO_ROOT / "GEMINI.md"
    assert gemini_path.stat().st_size < 8_500
    gemini_text = gemini_path.read_text(encoding="utf-8")
    assert "Dynamic Triad" in gemini_text
    if (REPO_ROOT / ".agents" / "hooks.json").is_file():
        assert "Cấm dùng TypeName='self'" in gemini_text
    else:
        assert "# Antigravity Rules — Global Minimal Rules" in gemini_text


def test_t04_run_workflow_worker_false_positive_in_triad_hook(tmp_path: Path) -> None:
    """Verify native run_workflow agent workers (calling `finish` or carrying workflow flags) are allowed."""
    worker_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix bug in foo.py"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "edit_file",
                    "args": {
                        "Path": str(tmp_path / "src" / "foo.py"),
                        "Target": "return 0",
                        "Replacement": "return 1",
                    },
                },
                {
                    "name": "finish",
                    "args": {"result": {"status": "patched"}},
                },
            ],
            "content": "Patched foo.py.",
        },
    ]
    wf_transcript = _write_jsonl(tmp_path / "t04_workflow_worker.jsonl", worker_steps)
    assert enforce_triad_process_hook.is_subagent_session(worker_steps, {}) is True
    assert enforce_triad_process_hook.is_subagent_session([], {"isWorkflowAgent": True}) is True
    assert enforce_triad_process_hook.is_subagent_session([], {"workflowId": "wf-123"}) is True

    verdict = enforce_triad_process_hook.evaluate_transcript(wf_transcript)
    assert verdict == {"decision": "allow"}


def test_t05_anti_hallucination_remote_posix_path_false_positive(tmp_path: Path) -> None:
    """Verify remote Linux VPS POSIX paths are exempted on Windows while missing local paths still fail."""
    remote_posix_path = "/root/obsidian/memory/facts/projects/tiktok-chang-vlog/tiktok-chang-vlog-system.md"
    report_text = f"Đã đối chiếu tài liệu VPS tại `{remote_posix_path}` và `/etc/nginx/nginx.conf`."
    res = verify_file_paths(report_text, base_dir=tmp_path)
    if os.name == "nt":
        assert Path(remote_posix_path).is_absolute() is False
        assert res["valid"] is True
        assert res["missing_paths"] == []

    bad_local = verify_file_paths("Đã sửa `harness/nonexistent_local_ghost.py`.", base_dir=tmp_path)
    assert bad_local["valid"] is False
    assert "harness/nonexistent_local_ghost.py" in bad_local["missing_paths"]


def test_t06_anti_hallucination_hook_runs_unfiltered_on_subagents(tmp_path: Path) -> None:
    """P0-1: Read-only research SubAgents without fake claims are allowed, while SubAgents fabricating completion/test claims after send_message are blocked."""
    # 1. Clean read-only research SubAgent analyzing code without fake test/API claims -> allow
    clean_subagent_steps: list[dict[str, Any]] = [
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=parent-uuid content=Role: Code Critic. Inspect module.",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "send_message",
                    "args": {"Recipient": "parent-uuid", "Message": "Reviewed logic, no defects found."},
                }
            ],
            "tool_responses": [{"name": "send_message", "output": "Message sent."}],
            "content": "Đã gửi nhận xét review cho Quản đốc.",
        },
    ]
    clean_sub_transcript = _write_jsonl(tmp_path / "t06_subagent_clean.jsonl", clean_subagent_steps)
    clean_payload = {
        "transcriptPath": str(clean_sub_transcript),
        "isSubagent": True,
        "parentConversationId": "parent-uuid",
        "workspacePaths": [str(tmp_path)],
        "terminationReason": "NO_TOOL_CALL",
    }
    assert enforce_triad_process_hook.evaluate_hook_payload(clean_payload) == {"decision": "allow"}
    assert enforce_anti_hallucination_hook.evaluate_hook_payload(clean_payload) == {"decision": "allow"}
    assert enforce_anti_hallucination_hook.evaluate_hook_payload(
        {"transcriptPath": str(clean_sub_transcript), "workspacePaths": [str(tmp_path)], "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # 2. SubAgent fabricating test pass / completion claim without running run_command -> BLOCKED even with isSubagent=True & send_message
    forged_subagent_steps: list[dict[str, Any]] = [
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=parent-uuid content=Role: QA Auditor. Run pytest.",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "send_message",
                    "args": {"Recipient": "parent-uuid", "Message": "pytest passed, exit code 0."},
                }
            ],
            "tool_responses": [{"name": "send_message", "output": "Message sent."}],
            "content": "Đã hoàn tất kiểm định",
        },
    ]
    forged_sub_transcript = _write_jsonl(tmp_path / "t06_subagent_forged.jsonl", forged_subagent_steps)
    forged_res = enforce_anti_hallucination_hook.evaluate_hook_payload(
        {
            "transcriptPath": str(forged_sub_transcript),
            "isSubagent": True,
            "parentConversationId": "parent-uuid",
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert forged_res["decision"] == "continue"
    assert "[ANTI-HALLUCINATION-GUARD]" in forged_res["reason"]


def test_t07_triad_hook_missing_report_bypass_and_token_overcapture(tmp_path: Path) -> None:
    """Verify Check 4 blocks ghost report_path & read errors, ignores repo code tokens, and blocks Verdict: REJECT."""
    # (a) Non-existent report_path inside existing directory with partial read_file range returns (False, False)
    ghost_report = tmp_path / "ghost_qa_report.md"
    assert not ghost_report.exists()
    is_read, was_skimmed = enforce_triad_process_hook._is_report_sufficiently_read(
        ghost_report,
        [(1, 5)],
    )
    assert (is_read, was_skimmed) == (False, False)
    assert enforce_triad_process_hook._is_report_sufficiently_read(
        ghost_report,
        [(None, None)],
    ) == (False, False)
    assert enforce_triad_process_hook._is_report_sufficiently_read(
        ghost_report,
        [(None, None)],
        read_failed=True,
    ) == (False, False)

    # (b) Repo source/test files containing keywords like 'audit' or 'spec' are excluded from _is_token_report_artifact
    assert enforce_triad_process_hook._is_token_report_artifact("scripts/audit_code.py") is False
    assert enforce_triad_process_hook._is_token_report_artifact("harness/spec_validator.py") is False
    assert enforce_triad_process_hook._is_token_report_artifact("tests/test_google_harness_comprehensive_audit.py") is False
    assert enforce_triad_process_hook._is_token_report_artifact("scratch/qa_audit_report.md") is True

    # (c) End-to-end evaluate_transcript: Critic REJECT + ghost report_path read error -> blocked!
    builder_rep = tmp_path / "builder_t07_report.md"
    builder_rep.write_text("# Builder T07\nLine 2\nLine 3\nLine 4\n", encoding="utf-8")
    rubber_stamp_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Implement auth handler"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "App Builder",
                        "Model": "inherit",
                        "Workspace": "inherit",
                        "Prompt": "Implement auth handler",
                    },
                }
            ],
            "tool_responses": [
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "b-07"}',
                }
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=b-07 content=Done `scripts/audit_code.py`. report_path: {builder_rep.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(builder_rep)}},
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "research",
                        "Role": "Code Critic",
                        "Model": "inherit",
                        "Prompt": f"Review {builder_rep.as_posix()}",
                    },
                },
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-4 of 4"},
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "c-07"}',
                },
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=c-07 content=Verdict: REJECT | Critical security flaw!",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "QA Auditor",
                        "Model": "flash",
                        "Workspace": "inherit",
                        "Prompt": f"Audit {builder_rep.as_posix()}",
                    },
                }
            ],
            "tool_responses": [
                {
                    "name": "invoke_subagent",
                    "output": 'Created the following subagent: {"conversationId": "q-07"}',
                }
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=q-07 content=Verdict: APPROVE | report_path: {ghost_report.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "read_file",
                    "args": {"Path": str(ghost_report), "StartLine": 1, "EndLine": 5},
                },
                {"name": "manage_subagents", "args": {"Action": "kill_all"}},
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Error: file does not exist"},
                {"name": "manage_subagents", "output": "Killed all."},
            ],
            "content": "Completed turn ignoring Critic REJECT and missing QA report.",
        },
    ]
    t07_transcript = _write_jsonl(tmp_path / "t07_rubber_stamp.jsonl", rubber_stamp_steps)
    t07_res = enforce_triad_process_hook.evaluate_transcript(
        t07_transcript,
        payload={"workspacePaths": [str(tmp_path)]},
    )
    assert t07_res["decision"] == "continue"
    assert "[TRIAD-PROCESS-GATE] Phát hiện SubAgent (Critic/QA) trả phán quyết REJECT/FAIL" in t07_res["reason"]
    assert "ghost_qa_report.md" in t07_res["reason"]
    assert "audit_code.py" not in t07_res["reason"]

    # (d) Markdown-wrapped `**Verdict:** REJECT` blocks, and Round 2 `**Verdict:** APPROVE (resolved prior Verdict: REJECT)` allows
    real_qa_rep = tmp_path / "real_qa_t07_report.md"
    real_qa_rep.write_text("# QA T07\nLine 2\nLine 3\n", encoding="utf-8")
    md_verdict_steps: list[dict[str, Any]] = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Implement auth handler"},
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {"TypeName": "self", "Role": "App Builder", "Model": "inherit", "Prompt": "Implement auth"},
                }
            ],
            "tool_responses": [
                {"name": "invoke_subagent", "output": 'Created the following subagent: {"conversationId": "b-md"}'}
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=b-md content=Done. report_path: {builder_rep.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(builder_rep)}},
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "research",
                        "Role": "Code Critic",
                        "Model": "inherit",
                        "Prompt": f"Review {builder_rep.as_posix()}",
                    },
                },
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-4 of 4"},
                {"name": "invoke_subagent", "output": 'Created the following subagent: {"conversationId": "c-md-1"}'},
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=c-md-1 content=**Verdict:** REJECT | Edge case missing.",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "QA Auditor",
                        "Model": "flash",
                        "Prompt": f"Audit {builder_rep.as_posix()}",
                    },
                }
            ],
            "tool_responses": [
                {"name": "invoke_subagent", "output": 'Created the following subagent: {"conversationId": "q-md-1"}'}
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=q-md-1 content=**Verdict:** APPROVE | report_path: {real_qa_rep.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(real_qa_rep)}},
                {"name": "manage_subagents", "args": {"Action": "kill_all"}},
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-3 of 3"},
                {"name": "manage_subagents", "output": "Killed all."},
            ],
            "content": "Stopped without remediating Markdown REJECT.",
        },
    ]
    md_rej_file = _write_jsonl(tmp_path / "t07_md_rej.jsonl", md_verdict_steps)
    md_rej_res = enforce_triad_process_hook.evaluate_transcript(
        md_rej_file,
        payload={"workspacePaths": [str(tmp_path)]},
    )
    assert md_rej_res["decision"] == "continue"
    assert "REJECT/FAIL" in md_rej_res["reason"]

    # Remediate via Builder + Round 2 Critic quoting prior Verdict: REJECT after **Verdict:** APPROVE + QA -> allow
    md_r2_steps = md_verdict_steps[:5] + [
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "send_message", "args": {"Recipient": "b-md", "Message": "Fix edge case"}},
            ],
            "tool_responses": [{"name": "send_message", "output": "Sent."}],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": f"[Message] sender=b-md content=Fixed edge case. report_path: {builder_rep.as_posix()}",
        },
        {
            "type": "PLANNER_RESPONSE",
            "role": "model",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(builder_rep)}},
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "research",
                        "Role": "Code Critic",
                        "Model": "inherit",
                        "Prompt": f"Re-review {builder_rep.as_posix()}",
                    },
                },
            ],
            "tool_responses": [
                {"name": "read_file", "output": "Showing lines 1-4 of 4"},
                {"name": "invoke_subagent", "output": 'Created the following subagent: {"conversationId": "c-md-2"}'},
            ],
        },
        {
            "type": "SYSTEM_MESSAGE",
            "source": "SYSTEM",
            "content": "[Message] sender=c-md-2 content=**Verdict:** APPROVE (resolved prior Verdict: REJECT)",
        },
        *md_verdict_steps[5:],
    ]
    md_ok_file = _write_jsonl(tmp_path / "t07_md_ok.jsonl", md_r2_steps)
    assert enforce_triad_process_hook.evaluate_transcript(
        md_ok_file,
        payload={"workspacePaths": [str(tmp_path)]},
    ) == {"decision": "allow"}


def test_t08_workflow_scripts_deterministic_gates_and_isolation_gaps(tmp_path: Path) -> None:
    """Verify deterministic workflow gates, rubber-stamp gaps, and workspace/network isolation gaps."""
    app_wf_path = REPO_ROOT / "workflows" / "app_triad.py"
    mkt_wf_path = REPO_ROOT / "workflows" / "marketing_triad.py"
    app_ns = _load_workflow_helpers(app_wf_path)
    mkt_ns = _load_workflow_helpers(mkt_wf_path)

    # (a) Deterministic gates in app_triad.py & marketing_triad.py
    validate_maker = app_ns["_validate_maker_handoff_deterministic"]
    critique_gate = app_ns["_enforce_deterministic_critique_gate"]
    qa_gate = app_ns["_enforce_deterministic_qa_gate"]
    mkt_gate = mkt_ns["_enforce_deterministic_marketing_gate"]

    bad_handoff = {
        "status": "READY_FOR_CRITIC",
        "workspace_path": str(tmp_path),
        "branch": "feat/x",
        "commit_sha": "invalid_sha",
        "modified_files": ["a.py"],
        "test_exit_code": 1,
        "summary": "This change should work fine.",
    }
    maker_issues = validate_maker(bad_handoff)
    assert any("commit_sha" in item for item in maker_issues)
    assert any("test_exit_code" in item for item in maker_issues)
    assert any("speculative" in item for item in maker_issues)

    good_handoff = {
        "status": "READY_FOR_CRITIC",
        "workspace_path": str(tmp_path),
        "branch": "feat/x",
        "commit_sha": "19a4149",
        "spec_sha256": "a" * 64,
        "modified_files": ["a.py"],
        "test_exit_code": 0,
        "summary": "Implemented parser and verified pytest exit code 0.",
    }
    assert validate_maker(good_handoff) == []

    crit_rej = critique_gate(
        {"verdict": "APPROVE", "summary": "Code should work as expected", "findings": []},
        maker_handoff=good_handoff,
    )
    assert crit_rej["verdict"] == "REJECT"

    qa_rej = qa_gate(
        {
            "verdict": "APPROVE",
            "summary": "QA verified",
            "executed_commands": [{"command": "pytest -q", "exit_code": 1}],
            "findings": [],
        },
        good_handoff,
    )
    assert qa_rej["verdict"] == "REJECT"

    # Hardened QA gate rejects trivial `echo ok`, leading shell no-op `echo pytest`, & spec_sha256 mismatch
    assert "spec_sha256" in app_ns["MAKER_HANDOFF_SCHEMA"]["properties"]
    qa_rubber_stamp = qa_gate(
        {
            "verdict": "APPROVE",
            "summary": "QA executed trivial command.",
            "spec_sha256": "b" * 64,
            "executed_commands": [{"command": "echo ok", "exit_code": 0}],
            "findings": [],
        },
        good_handoff,
    )
    assert qa_rubber_stamp["verdict"] == "REJECT"
    assert any("Deterministic QA Gate: spec_sha256 mismatch" in f for f in qa_rubber_stamp["findings"])
    assert any("real verification runner" in f for f in qa_rubber_stamp["findings"])

    qa_echo_pytest = qa_gate(
        {
            "verdict": "APPROVE",
            "summary": "QA spoofed pytest with echo.",
            "spec_sha256": "a" * 64,
            "executed_commands": [{"command": "echo pytest", "exit_code": 0}],
            "findings": [],
        },
        good_handoff,
        expected_spec_sha256="c" * 64,
    )
    assert qa_echo_pytest["verdict"] == "REJECT"
    assert any("Deterministic QA Gate: spec_sha256 mismatch" in f for f in qa_echo_pytest["findings"])
    assert any("real verification runner" in f for f in qa_echo_pytest["findings"])

    qa_clean = qa_gate(
        {
            "verdict": "APPROVE",
            "summary": "QA verified pytest suite green.",
            "spec_sha256": "a" * 64,
            "executed_commands": [{"command": "python scripts/run_pytest_windows.py -q", "exit_code": 0}],
            "findings": [],
        },
        good_handoff,
    )
    assert qa_clean["verdict"] == "APPROVE"

    dossier_with_unverified = {
        "claims": [
            {"claim_id": "C1", "statement": "Fact 1", "source_url": "https://example.org", "verified": True},
            {"claim_id": "C2", "statement": "Fact 2", "source_url": "https://example.org", "verified": False},
        ]
    }
    mkt_rej = mkt_gate(
        {
            "verdict": "APPROVE",
            "pillars": {
                "source_accuracy": "PASS",
                "policy": "PASS",
                "integrity": "PASS",
                "task_quality": "PASS",
            },
            "findings": [],
            "summary": "Audit complete.",
        },
        dossier=dossier_with_unverified,
        draft={"content": "Script body", "mapped_claim_ids": ["C1", "C2"], "summary": "Draft"},
    )
    assert mkt_rej["verdict"] == "REJECT"
    assert any("C2" in f for f in mkt_rej["findings"])

    # Hardened Marketing gate rejects mapped_claim_ids=[] when dossier contains claims
    mkt_empty_claims_rej = mkt_gate(
        {
            "verdict": "APPROVE",
            "pillars": {
                "source_accuracy": "PASS",
                "policy": "PASS",
                "integrity": "PASS",
                "task_quality": "PASS",
            },
            "findings": [],
            "summary": "Audit complete.",
        },
        dossier=dossier_with_unverified,
        draft={"content": "Ungrounded claims", "mapped_claim_ids": [], "summary": "Draft"},
    )
    assert mkt_empty_claims_rej["verdict"] == "REJECT"
    assert any(
        "Creator draft 'mapped_claim_ids' cannot be empty when dossier contains claims" in f
        for f in mkt_empty_claims_rej["findings"]
    )

    # (b) Source-level verification of hardened qa_workspace="share" default
    app_src = app_wf_path.read_text(encoding="utf-8")
    mkt_src = mkt_wf_path.read_text(encoding="utf-8")
    assert 'workflow_args.get("qa_workspace") or "share"' in app_src
    assert "git rev-parse --verify" in app_src
    assert 'role=f"Compliance Critic (R{round_idx})"' in mkt_src
    assert 'type_name="research"' in mkt_src


def test_t09_agents_md_broken_skill_paths_and_hallucination_trap(tmp_path: Path) -> None:
    """Verify clean AGENTS.md stub, CLAUDE.md gitignore protection, CLI fallback in gitnexus-guide.md, and global AGENTS.md links."""
    clean_agents_bytes = (REPO_ROOT / "AGENTS.md").read_bytes()
    assert len(clean_agents_bytes) < 1000

    canonical_target = ".claude/skills/gitnexus/gitnexus-exploring/SKILL.md"
    simulated_gitnexus_block = (
        "\n<!-- gitnexus:start -->\n"
        "# GitNexus — Code Intelligence\n\n"
        + ("- Always run impact() and detect_changes() before editing or committing symbols.\n" * 16)
        + f"| Understand architecture | `{canonical_target}` |\n"
        + "<!-- gitnexus:end -->\n"
    )
    clean_checkout = tmp_path / "clean_worktree"
    clean_checkout.mkdir()
    mutated_agents = clean_agents_bytes.decode("utf-8") + simulated_gitnexus_block
    (clean_checkout / "AGENTS.md").write_text(mutated_agents, encoding="utf-8")
    (clean_checkout / "CLAUDE.md").write_text(mutated_agents, encoding="utf-8")

    # (a) Simulated gitnexus analyze mutation breaks test_repo_integrity.py < 1,000-byte stub invariant unless restored
    assert len((clean_checkout / "AGENTS.md").read_bytes()) > 1000

    # (b) .gitignore ignores both .claude/ and CLAUDE.md
    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".claude/" in gitignore_text
    assert "CLAUDE.md" in gitignore_text

    git_tracked = subprocess.run(
        ["git", "ls-files", ".claude"],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert git_tracked.stdout.strip() == ""

    # (c) Clean checkout lacks untracked .claude/ cache -> citing skill path triggers missing_paths
    assert not (clean_checkout / canonical_target).exists()
    cite_check = verify_file_paths(
        f"Tham khảo tài liệu `{canonical_target}`.",
        base_dir=clean_checkout,
    )
    assert cite_check["valid"] is False
    assert canonical_target in cite_check["missing_paths"]

    # (d) docs/gitnexus-guide.md documents both connected MCP tools and deterministic local CLI fallback
    guide_text = (REPO_ROOT / "docs" / "gitnexus-guide.md").read_text(encoding="utf-8")
    for required_token in (
        "impact(",
        "context(",
        "detect_changes(",
        "when the `gitnexus` MCP server is connected",
        "gitnexus status",
        "git checkout -- AGENTS.md",
    ):
        assert required_token in guide_text

    global_agents = Path.home() / ".gemini" / "config" / "AGENTS.md"
    if global_agents.is_file():
        global_agents_text = global_agents.read_text(encoding="utf-8")
        assert "./docs/gitnexus-guide.md" not in global_agents_text
        assert "./GEMINI.md" not in global_agents_text


def test_t10_google_antigravity_2_0_customization_compliance() -> None:
    """Verify Antigravity 2.0 per-file & aggregate rule budgets, hooks.json events, plugins, and skills."""
    gemini_size = (REPO_ROOT / "GEMINI.md").stat().st_size
    agents_size = (REPO_ROOT / "AGENTS.md").stat().st_size
    assert gemini_size <= 24_000
    assert agents_size <= 24_000

    always_on_rule_files = [
        REPO_ROOT / "GEMINI.md",
        REPO_ROOT / "AGENTS.md",
        *sorted((REPO_ROOT / "plugins").glob("*/rules/*.md")),
    ]
    total_rule_bytes = sum(p.stat().st_size for p in always_on_rule_files if p.is_file())
    est_rule_tokens = total_rule_bytes // 4
    assert 0 < total_rule_bytes <= 80_000
    assert est_rule_tokens <= 20_000

    hooks_path = (
        REPO_ROOT / ".agents" / "hooks.json"
        if (REPO_ROOT / ".agents" / "hooks.json").is_file()
        else REPO_ROOT / "hooks.json"
    )
    hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
    allowed_events = {"PreInvocation", "PreToolUse", "PostToolUse", "Stop"}
    observed_events = {evt for group in hooks_data.values() if isinstance(group, dict) for evt in group.keys()}
    assert observed_events == allowed_events

    plugin_manifests = sorted((REPO_ROOT / "plugins").glob("*/plugin.json"))
    assert len(plugin_manifests) >= 1
    for manifest_path in plugin_manifests:
        manifest_obj = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert isinstance(manifest_obj.get("name"), str) and manifest_obj["name"]
        assert isinstance(manifest_obj.get("description"), str) and manifest_obj["description"]

    assert lint_harness_skills.lint(REPO_ROOT) == []

    frontmatter_re = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
    skill_files = lint_harness_skills._discover_skill_files(REPO_ROOT)
    assert len(skill_files) >= 70
    for sf in skill_files:
        m = frontmatter_re.match(sf.read_text(encoding="utf-8"))
        assert m is not None
        meta = yaml.safe_load(m.group(1))
        desc_bytes = len(str(meta.get("description") or "").encode("utf-8"))
        assert 0 < desc_bytes <= 280


def test_t11_core_orchestrator_workflow_store_and_unified_stop_perf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ChiefOrchestrator, AppWorkflowStore, unified stop latency, and Triad context multiplication."""
    isolated_brain = tmp_path / ".brain"
    isolated_cfg = tmp_path / "global_cfg"
    isolated_cfg.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARNESS_BRAIN_DIR", str(isolated_brain))
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(isolated_cfg))

    orch = ChiefOrchestrator()
    orch.trajectory_store = TrajectoryStore(path=isolated_brain / "trajectories" / "traj.jsonl")
    orch.learning_harvester = LearningHarvester(path=isolated_brain / "learnings" / "patterns.json")
    orch.skill_manager = SkillManager(repo_root=REPO_ROOT, brain_dir=isolated_brain)
    orch.skill_curator = SkillCurator(
        brain_dir=isolated_brain,
        skill_loader=orch.skill_loader,
        skill_manager=orch.skill_manager,
    )
    orch.evaluation_cache = EvaluationCache(cache_dir=isolated_brain / "eval_cache")
    orch.evidence_builder = EvidenceTreeBuilder(base_dir=isolated_brain / "evidence")
    orch.quality_gate.cache = orch.evaluation_cache
    orch.quality_gate.evidence_builder = orch.evidence_builder

    ctx_ok, verdict_ok = orch.process_task(
        "Implement deterministic validator",
        branch="app",
        mock_checker_output="VERDICT: APPROVE",
    )
    assert verdict_ok == Verdict.APPROVE
    assert ctx_ok.state == HarnessState.APPROVED

    fan_results = orch.fan_out_tasks(
        ["Build module A", "Build module B"],
        branch="app",
        max_concurrency=2,
        mock_checker_output="VERDICT: APPROVE",
    )
    assert len(fan_results) == 2
    assert all(v == Verdict.APPROVE for _, v in fan_results)

    ctx_esc, verdict_esc = orch.process_task(
        "Fix persistent defect",
        branch="app",
        mock_checker_output="VERDICT: REJECT",
        review_rounds=3,
    )
    assert verdict_esc == Verdict.ESCALATE
    assert ctx_esc.state == HarnessState.ESCALATED

    # AppWorkflowStore Maker != Checker actor enforcement
    proj_dir = tmp_path / "sample_proj"
    proj_dir.mkdir()
    (proj_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    store = AppWorkflowStore(root=isolated_brain)
    store.create("task-t11", "Verify Maker != Checker", proj_dir)
    spec_payload = {
        "scope": "Core module",
        "design": "Minimal module",
        "contracts": "VALUE == 1",
        "risks": "Low",
        "acceptance_criteria": [
            {"id": "AC-1", "description": "Module loads", "ui": False, "applicable": True}
        ],
        "verification_commands": [
            {"id": "cmd-1", "argv": ["python", "-c", "import app"], "cwd": ".", "ac_ids": ["AC-1"]}
        ],
    }
    submitted = store.submit_spec("task-t11", spec_payload, actor="agent-maker")
    with pytest.raises(WorkflowError, match="Maker and Checker actor must differ"):
        store.review_design(
            "task-t11",
            "APPROVE",
            actor="agent-maker",
            spec_sha256=submitted["spec_sha256"],
            report="Self-approval attempt",
        )

    # Unified Stop Pipeline single-parse execution < 0.5s on a 120-step hydrated transcript
    compact_steps: list[dict[str, Any]] = []
    full_steps: list[dict[str, Any]] = []
    for idx in range(120):
        if idx == 0:
            step = {"step_index": idx, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Inspect metrics"}
            compact_steps.append(step)
            full_steps.append(step)
        elif idx == 119:
            step = {
                "step_index": idx,
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "content": "Completed read-only inspection.",
            }
            compact_steps.append(step)
            full_steps.append(step)
        elif idx % 10 == 0:
            compact_steps.append(
                {
                    "step_index": idx,
                    "type": "TOOL_RESPONSE",
                    "name": "read_file",
                    "output": "<truncated 512 bytes>",
                    "truncated_fields": ["output"],
                }
            )
            full_steps.append(
                {
                    "step_index": idx,
                    "type": "TOOL_RESPONSE",
                    "name": "read_file",
                    "output": "Hydrated file content line.",
                }
            )
        else:
            step = {
                "step_index": idx,
                "type": "PLANNER_RESPONSE",
                "role": "model",
                "tool_calls": [{"name": "read_file", "args": {"Path": str(proj_dir / "app.py")}}],
            }
            compact_steps.append(step)
            full_steps.append(step)

    perf_dir = tmp_path / "perf_logs"
    perf_dir.mkdir()
    t_compact = _write_jsonl(perf_dir / "transcript.jsonl", compact_steps)
    _write_jsonl(perf_dir / "transcript_full.jsonl", full_steps)

    monkeypatch.setattr(
        auto_harvest_global,
        "harvest_from_transcript",
        lambda tp, conversation_id="": [],
    )
    t0 = time.perf_counter()
    stop_res = unified_stop_pipeline.run_unified_stop_pipeline(
        {
            "transcriptPath": str(t_compact),
            "workspacePaths": [str(proj_dir)],
            "terminationReason": "NO_TOOL_CALL",
            "conversationId": "perf-conv-120",
        }
    )
    elapsed = time.perf_counter() - t0
    assert stop_res == {"decision": "allow"}
    assert elapsed < 0.5

    # Context Multiplication & Token Overhead quantification across 4x Triad and 6x 1-strike retry
    rule_files = [
        REPO_ROOT / "GEMINI.md",
        REPO_ROOT / "AGENTS.md",
        *sorted((REPO_ROOT / "plugins").glob("*/rules/*.md")),
    ]
    rule_bytes = sum(p.stat().st_size for p in rule_files if p.is_file())
    frontmatter_re = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
    skill_catalog_bytes = 0
    skill_files = lint_harness_skills._discover_skill_files(REPO_ROOT)
    assert len(skill_files) == 80
    for sf in skill_files:
        fm_match = frontmatter_re.match(sf.read_text(encoding="utf-8"))
        assert fm_match is not None
        meta = yaml.safe_load(fm_match.group(1))
        catalog_entry = f"{meta.get('name', '')}: {meta.get('description', '')}"
        skill_catalog_bytes += len(catalog_entry.encode("utf-8"))

    base_session_bytes = rule_bytes + skill_catalog_bytes
    triad_4x_bytes = 4 * base_session_bytes
    triad_4x_tokens = triad_4x_bytes // 4
    retry_6x_bytes = 6 * base_session_bytes
    retry_6x_tokens = retry_6x_bytes // 4

    min_base_bytes = 20_000 if (REPO_ROOT / ".agents" / "hooks.json").is_file() else 15_000
    assert base_session_bytes > min_base_bytes
    assert triad_4x_bytes > 20_000
    assert triad_4x_tokens > 5_000
    assert retry_6x_bytes == 6 * base_session_bytes
    assert retry_6x_tokens > triad_4x_tokens


def test_t12_global_vs_workspace_hook_deferral_and_external_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify global hook defers inside Antigravity-Harness-HuB and exempts external non-Triad folders."""
    monkeypatch.delenv("ANTIGRAVITY_FORCE_GLOBAL_HOOK", raising=False)
    global_hook_script = Path.home() / ".gemini" / "config" / "scripts" / "unified_stop_pipeline.py"
    global_triad_script = Path.home() / ".gemini" / "config" / "scripts" / "enforce_triad_process_hook.py"

    # (a) Inside Antigravity-Harness-HuB (.agents/hooks.json + scripts/unified_stop_pipeline.py exist)
    if (REPO_ROOT / ".agents" / "hooks.json").is_file():
        ws_dir = REPO_ROOT
    else:
        ws_dir = tmp_path / "ws_with_hooks"
        (ws_dir / ".agents").mkdir(parents=True)
        (ws_dir / "scripts").mkdir(parents=True)
        (ws_dir / ".agents" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "python scripts/enforce_triad_process_hook.py",
                                    }
                                ]
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (ws_dir / "scripts" / "unified_stop_pipeline.py").write_text("# stub\n", encoding="utf-8")
        (ws_dir / "scripts" / "enforce_triad_process_hook.py").write_text("# stub\n", encoding="utf-8")

    defer_in_harness = _should_defer_global_hook_to_workspace(
        {"workspacePaths": [str(ws_dir)]},
        global_hook_script,
    )
    assert defer_in_harness is True
    assert is_external_non_triad_workspace({"workspacePaths": [str(ws_dir)]}, global_triad_script) is False

    # (b) External non-Harness folder without .agents/hooks.json or Triad GEMINI.md is exempted from global Triad enforcement
    with tempfile.TemporaryDirectory() as ext_tmp:
        external_folder = Path(ext_tmp) / "Tiktok_Chang_Vlog"
        external_folder.mkdir()
        assert _should_defer_global_hook_to_workspace(
            {"workspacePaths": [str(external_folder)]},
            global_hook_script,
        ) is False
        assert is_external_non_triad_workspace(
            {"workspacePaths": [str(external_folder)]},
            global_triad_script,
        ) is True
        # Workspace script copy (is_global_copy == False) still returns False so direct unit tests enforce Triad
        assert is_external_non_triad_workspace(
            {"workspacePaths": [str(external_folder)]},
            ws_dir / "scripts" / "enforce_triad_process_hook.py",
        ) is False

        ext_transcript = _write_jsonl(
            tmp_path / "t12_ext.jsonl",
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Add .gitignore in video folder"},
                {
                    "type": "PLANNER_RESPONSE",
                    "role": "model",
                    "tool_calls": [
                        {
                            "name": "write_file",
                            "args": {"Path": str(external_folder / ".gitignore"), "Content": "*.mp4\n"},
                        }
                    ],
                    "content": "Created .gitignore.",
                },
            ],
        )
        monkeypatch.setattr(enforce_triad_process_hook, "__file__", str(global_triad_script))
        assert enforce_triad_process_hook.evaluate_hook_payload(
            {
                "transcriptPath": str(ext_transcript),
                "workspacePaths": [str(external_folder)],
                "terminationReason": "NO_TOOL_CALL",
            }
        ) == {"decision": "allow"}
