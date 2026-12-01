# -*- coding: utf-8 -*-
"""Comprehensive regression test suite for P0-1 through P0-6 security & reliability hardening."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_jsonl(path: Path, steps: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + "\n", encoding="utf-8")
    return path


def _write_brain_transcript(brain_dir: Path, conv_id: str, steps: list[dict[str, Any]]) -> Path:
    return _write_jsonl(
        brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl",
        steps,
    )


def _load_workflow_ns(workflow_path: Path, bindings: dict[str, Any] | None = None) -> dict[str, Any]:
    src = workflow_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    tree.body = [
        node
        for node in tree.body
        if not (
            (isinstance(node, (ast.Assign, ast.Expr)) and any(isinstance(n, ast.Await) for n in ast.walk(node)))
            or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call))
        )
    ]
    ns: dict[str, Any] = {"__name__": f"wf_{workflow_path.stem}"}
    if bindings:
        ns.update(bindings)
    exec(compile(tree, str(workflow_path), "exec"), ns)
    return ns


# =============================================================================
# P0-1: Block Hallucination Laundering at SubAgent Boundary (Both Directions)
# =============================================================================
def test_p0_1_blocks_hallucination_laundering_from_lying_subagent(tmp_path: Path) -> None:
    """SubAgent claiming 'pytest passed, exit code 0' without run_command in its transcript MUST be blocked."""
    from scripts.enforce_anti_hallucination_hook import GUARD_MARKER, evaluate_hook_payload

    brain_dir = tmp_path / "brain"

    # Case 1: SubAgent transcript exists but contains ZERO run_command executions
    _write_brain_transcript(
        brain_dir,
        "lying-qa-1",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=root-1 content=Run pytest"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Done.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "root-1", "Message": "pytest passed, exit code 0 (42 passed)"},
                    }
                ],
            },
        ],
    )
    parent_tp = _write_brain_transcript(
        brain_dir,
        "root-1",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Chạy kiểm thử"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=lying-qa-1 content=pytest passed, exit code 0 (42 passed)",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Báo cáo Sếp: tất cả test đã pass hoàn toàn.",
            },
        ],
    )
    res_lying = evaluate_hook_payload(
        {
            "conversationId": "root-1",
            "transcriptPath": str(parent_tp),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_lying["decision"] == "continue"
    assert GUARD_MARKER in res_lying["reason"]

    # Case 2: No SubAgent transcript at all -> prose MUST NOT inject "Command exited with code 0"
    orphan_tp = _write_brain_transcript(
        brain_dir,
        "root-orphan",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Chạy kiểm thử"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=missing-subagent content=pytest passed, exit code 0 (10 passed)",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Báo cáo Sếp: tất cả test đã pass hoàn toàn.",
            },
        ],
    )
    res_orphan = evaluate_hook_payload(
        {
            "conversationId": "root-orphan",
            "transcriptPath": str(orphan_tp),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_orphan["decision"] == "continue"
    assert GUARD_MARKER in res_orphan["reason"]

    # Case 3: SubAgent forging HTTP Evidence Tuple without curl/probe tool in its transcript -> BLOCKED
    _write_brain_transcript(
        brain_dir,
        "lying-api-sub",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=root-api content=Check URL"},
            {"type": "PLANNER_RESPONSE", "content": "Sent fake tuple."},
        ],
    )
    parent_api_tp = _write_brain_transcript(
        brain_dir,
        "root-api",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm tra redirect"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": (
                    "[Message] sender=lying-api-sub content=### [EVIDENCE TUPLE]\n"
                    "- Target URL: https://example.com/auth\n"
                    "- Probe Command: `curl -I https://example.com/auth`\n"
                    "- Raw Status Code: HTTP 302 Found\n"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": (
                    "Endpoint này bị redirect về trang chủ.\n\n"
                    "### [EVIDENCE TUPLE]\n"
                    "- Target URL: https://example.com/auth\n"
                    "- Probe Command: `curl -I https://example.com/auth`\n"
                    "- Raw Status Code: HTTP 302 Found\n"
                ),
            },
        ],
    )
    res_api = evaluate_hook_payload(
        {
            "conversationId": "root-api",
            "transcriptPath": str(parent_api_tp),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_api["decision"] == "continue"
    assert GUARD_MARKER in res_api["reason"]


def test_p0_1_allows_verified_signed_receipt_and_rejects_tampered_receipt(tmp_path: Path) -> None:
    """Signed ExecutionEvidenceStore receipt allows SubAgent claim; tampered signature is rejected."""
    from harness.execution_evidence import ExecutionEvidenceStore
    from scripts.enforce_anti_hallucination_hook import evaluate_hook_payload

    ev_store = ExecutionEvidenceStore(tmp_path / "evidence")
    receipt = ev_store.run(
        task_id="t-p01",
        actor="qa-1",
        spec_sha256="a" * 64,
        manifest_sha256="b" * 64,
        argv=[sys.executable, "-c", "print('ok')"],
        cwd=str(tmp_path),
        ac_ids=["AC1"],
        command_id="CMD1",
    )
    receipt_path = tmp_path / "evidence" / receipt["receipt_id"] / "receipt.json"
    assert receipt_path.is_file()

    parent_tp = _write_jsonl(
        tmp_path / "parent_signed.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm thử"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=qa-signed content=Verdict: PASS | receipt_path={receipt_path.as_posix()}",
            },
            {"type": "PLANNER_RESPONSE", "content": "Báo cáo: tất cả test đã pass."},
        ],
    )
    assert evaluate_hook_payload(
        {"transcriptPath": str(parent_tp), "workspacePaths": [str(REPO_ROOT)], "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # Tamper with receipt -> HMAC check fails -> blocked
    tampered = json.loads(receipt_path.read_text(encoding="utf-8"))
    tampered["actor"] = "forged"
    receipt_path.write_text(json.dumps(tampered), encoding="utf-8")
    res_tampered = evaluate_hook_payload(
        {"transcriptPath": str(parent_tp), "workspacePaths": [str(REPO_ROOT)], "terminationReason": "NO_TOOL_CALL"}
    )
    assert res_tampered["decision"] == "continue"


def test_p0_1_subagent_side_blocks_forged_claims_on_send_message_and_finish(tmp_path: Path) -> None:
    """SubAgent claiming fake test/HTTP pass inside send_message or finish is blocked; real run_command or clean research passes."""
    from scripts.enforce_anti_hallucination_hook import GUARD_MARKER, evaluate_hook_payload

    # 1. SubAgent lying via send_message without run_command -> BLOCKED
    tp_sm_lie = _write_jsonl(
        tmp_path / "sub_sm_lie.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Role: QA Auditor"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Sent report.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "parent-1", "Message": "pytest passed, exit code 0 (20 passed)"},
                    }
                ],
            },
        ],
    )
    res_sm_lie = evaluate_hook_payload(
        {
            "transcriptPath": str(tp_sm_lie),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_sm_lie["decision"] == "continue"
    assert GUARD_MARKER in res_sm_lie["reason"]

    # 2. Workflow worker lying via finish with fake HTTP 200 without probe -> BLOCKED
    tp_fin_lie = _write_jsonl(
        tmp_path / "sub_fin_lie.jsonl",
        [
            {"type": "USER_INPUT", "content": "Role: QA Auditor. Check /health."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Finished.",
                "tool_calls": [
                    {
                        "name": "finish",
                        "args": {"summary": "Verified endpoint returned HTTP 200 OK cleanly."},
                    }
                ],
            },
        ],
    )
    res_fin_lie = evaluate_hook_payload(
        {
            "transcriptPath": str(tp_fin_lie),
            "isWorkflowAgent": True,
            "workflowId": "wf-99",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res_fin_lie["decision"] == "continue"
    assert GUARD_MARKER in res_fin_lie["reason"]

    # 3. SubAgent with REAL pytest exit code 0 -> ALLOWED
    tp_real = _write_jsonl(
        tmp_path / "sub_real_test.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Role: QA Auditor"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 0.\n15 passed in 0.5s"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Đã hoàn tất kiểm định.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "parent-1", "Message": "pytest passed, exit code 0 (15 passed)"},
                    }
                ],
            },
        ],
    )
    assert evaluate_hook_payload(
        {
            "transcriptPath": str(tp_real),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    ) == {"decision": "allow"}

    # 4. Read-only research SubAgent analyzing code without test/API claims -> ALLOWED
    tp_research = _write_jsonl(
        tmp_path / "sub_readonly_research.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Role: Code Critic"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Reviewed architecture.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "parent-1", "Message": "Verdict: APPROVE. Logic is sound."},
                    }
                ],
            },
        ],
    )
    assert evaluate_hook_payload(
        {
            "transcriptPath": str(tp_research),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    ) == {"decision": "allow"}


# =============================================================================
# P0-2: Workspace Drift, Branch Blindness & Workflow Deterministic Gates
# =============================================================================
def test_p0_2_app_triad_fail_closed_sync_integration_handoff_and_spec_sha256() -> None:
    """app_triad.py fails closed on git sync error, rejects empty spec_sha256 bypass, and emits integration_handoff."""
    # 1. Fail-closed on sync command error (non-zero exit code)
    async def failing_call_tool(name: str, **kwargs: Any) -> str:
        return "Command exited with code 128.\nfatal: Needed a single revision"

    qa_called = {"n": 0}
    fix_prompts: list[str] = []

    def fake_agent(prompt=None, schema=None, role=None, type_name="self", workspace="inherit", model=None):
        if prompt is None:
            async def stateful_maker(p, schema=None):
                if "Remediation" in p:
                    fix_prompts.append(p)
                return {
                    "status": "READY_FOR_CRITIC",
                    "workspace_path": "/tmp/maker_wt",
                    "branch": "feat/p02",
                    "commit_sha": "deadbeef1234",
                    "spec_sha256": "a" * 64,
                    "modified_files": ["a.py"],
                    "test_exit_code": 0,
                    "summary": "Implemented cleanly",
                }
            return stateful_maker

        async def one_shot():
            if "Critic" in str(role):
                return {"verdict": "APPROVE", "summary": "Clean", "findings": []}
            qa_called["n"] += 1
            return {
                "verdict": "APPROVE",
                "summary": "All green",
                "spec_sha256": "a" * 64,
                "executed_commands": [{"command": "pytest -q", "exit_code": 0}],
            }
        return one_shot()

    ns_fail = _load_workflow_ns(
        REPO_ROOT / "workflows" / "app_triad.py",
        {"agent": fake_agent, "phase": lambda n: None, "log": lambda *a: None, "call_tool": failing_call_tool},
    )
    res_fail = asyncio.run(ns_fail["run_app_triad"]({"task": "Build X", "spec_sha256": "a" * 64}))
    assert res_fail["final_status"] == "ESCALATED"
    assert res_fail["stage"] == "QA_AUDIT"
    assert qa_called["n"] == 0, "QA must not approve when sync fails closed"
    assert any("Build X" in p and ("a" * 64) in p for p in fix_prompts)

    # 2. Passing sync -> APPROVED includes integration_handoff
    async def ok_call_tool(name: str, **kwargs: Any) -> str:
        return "Command exited with code 0.\ndeadbeef1234"

    qa_prompts_ok: list[str] = []

    def fake_agent_ok(prompt=None, schema=None, role=None, type_name="self", workspace="inherit", model=None):
        if prompt is None:
            return fake_agent(prompt=None)
        if "QA Auditor" in str(role):
            qa_prompts_ok.append(str(prompt))
        return fake_agent(prompt=prompt, schema=schema, role=role, type_name=type_name, workspace=workspace, model=model)

    ns_ok = _load_workflow_ns(
        REPO_ROOT / "workflows" / "app_triad.py",
        {"agent": fake_agent_ok, "phase": lambda n: None, "log": lambda *a: None, "call_tool": ok_call_tool},
    )
    res_ok = asyncio.run(ns_ok["run_app_triad"]({"task": "Build X", "spec_sha256": "a" * 64}))
    assert res_ok["final_status"] == "APPROVED"
    ih = res_ok["integration_handoff"]
    assert ih["maker_workspace_path"] == "/tmp/maker_wt"
    assert ih["branch"] == "feat/p02"
    assert ih["commit_sha"] == "deadbeef1234"
    assert ih["merge_required"] is True
    assert "git merge --no-ff deadbeef1234" in ih["merge_command"]
    assert any("git checkout --detach deadbeef1234" in p and "Scope Guard" in p for p in qa_prompts_ok)

    # 3. Empty spec_sha256 bypass blocked when expected_spec_sha256 is set
    qa_gate = ns_ok["_enforce_deterministic_qa_gate"]
    handoff_no_sha = {
        "status": "READY_FOR_CRITIC",
        "workspace_path": "/tmp/w",
        "branch": "b",
        "commit_sha": "deadbeef",
        "modified_files": ["a.py"],
        "test_exit_code": 0,
        "summary": "ok",
    }
    rej_empty_sha = qa_gate(
        {"verdict": "APPROVE", "summary": "ok", "executed_commands": [{"command": "vitest run", "exit_code": 0}]},
        handoff_no_sha,
        expected_spec_sha256="f" * 64,
    )
    assert rej_empty_sha["verdict"] == "REJECT"
    assert any("spec_sha256 missing in maker_handoff" in f for f in rej_empty_sha["findings"])
    assert any("spec_sha256 missing in qa_verdict" in f for f in rej_empty_sha["findings"])

    # 4. Expanded real runners accepted
    for runner_cmd in (
        "python scripts/run_security_audit.py",
        "npx playwright test",
        "python scripts/audit_code.py a.py",
        "python scripts/audit_markdown.py README.md",
        "python scripts/audit_crawl.py out",
        "npx vitest run",
        "node --test tests/sample.test.js",
    ):
        ok_runner = qa_gate(
            {
                "verdict": "APPROVE",
                "summary": "Runner passed",
                "spec_sha256": "a" * 64,
                "executed_commands": [{"command": runner_cmd, "exit_code": 0}],
            },
            {**handoff_no_sha, "spec_sha256": "a" * 64},
            expected_spec_sha256="a" * 64,
        )
        assert ok_runner["verdict"] == "APPROVE", f"Runner rejected unexpectedly: {runner_cmd}"


def test_p0_2_marketing_triad_gate_and_modes() -> None:
    """marketing_triad.py blocks claims=[] bypass and invalid URLs, loops research-only, and reuses revision inputs."""
    ns = _load_workflow_ns(REPO_ROOT / "workflows" / "marketing_triad.py")
    mkt_gate = ns["_enforce_deterministic_marketing_gate"]

    approve_critique = {
        "verdict": "APPROVE",
        "pillars": {
            "source_accuracy": "PASS",
            "policy": "PASS",
            "integrity": "PASS",
            "task_quality": "PASS",
        },
        "findings": [],
        "summary": "All good.",
    }

    # 1. Substantive draft (>= 50 chars) with claims=[] & mapped_claim_ids=[] -> REJECTED
    rej_empty = mkt_gate(
        approve_critique,
        dossier={"claims": [], "policy_risks": [], "summary": "empty"},
        draft={"content": "A" * 60, "mapped_claim_ids": [], "summary": "draft"},
    )
    assert rej_empty["verdict"] == "REJECT"

    # 2. Invalid non-http(s) source_url on verified claim -> REJECTED
    rej_url = mkt_gate(
        approve_critique,
        dossier={
            "claims": [{"claim_id": "C1", "statement": "Fact", "source_url": "not-a-url", "verified": True}],
            "policy_risks": [],
            "summary": "bad url",
        },
        draft={"content": "Fact text", "mapped_claim_ids": ["C1"], "summary": "draft"},
    )
    assert rej_url["verdict"] == "REJECT"
    assert any("source_url" in f for f in rej_url["findings"])

    # 3. research-only loops up to max_critique_rounds when Round 1 is REJECT
    research_calls = {"n": 0}
    critic_calls = {"n": 0}

    def fake_research_only_agent(prompt=None, schema=None, role=None, type_name="self", workspace="inherit", model=None):
        async def one_shot():
            if "Researcher" in str(role):
                research_calls["n"] += 1
                return {
                    "claims": [{"claim_id": "C1", "statement": "Fact", "source_url": "https://example.org", "verified": True}],
                    "policy_risks": [],
                    "summary": f"dossier v{research_calls['n']}",
                }
            critic_calls["n"] += 1
            if critic_calls["n"] == 1:
                return {
                    "verdict": "REJECT",
                    "pillars": {"source_accuracy": "FAIL", "policy": "PASS", "integrity": "PASS", "task_quality": "PASS"},
                    "findings": ["Add source URL"],
                    "summary": "Fix R1",
                }
            return approve_critique
        return one_shot()

    ns_ro = _load_workflow_ns(
        REPO_ROOT / "workflows" / "marketing_triad.py",
        {"agent": fake_research_only_agent, "phase": lambda n: None, "log": lambda *a: None},
    )
    res_ro = asyncio.run(ns_ro["run_marketing_triad"]({"task": "Research market", "mode": "research-only"}))
    assert res_ro["final_status"] == "APPROVED"
    assert research_calls["n"] == 2
    assert critic_calls["n"] == 2

    # 4. mode="revision" reuses provided dossier & previous_draft
    rev_research_calls = {"n": 0}
    creator_prompts: list[str] = []

    def fake_revision_agent(prompt=None, schema=None, role=None, type_name="self", workspace="inherit", model=None):
        if prompt is None:
            async def creator_fn(p, schema=None):
                creator_prompts.append(p)
                return {"title": "Revised", "content": "Grounded revised script " * 5, "mapped_claim_ids": ["C1"], "summary": "rev"}
            return creator_fn

        async def one_shot():
            if "Researcher" in str(role):
                rev_research_calls["n"] += 1
                return {"claims": [], "policy_risks": [], "summary": "should not be called"}
            return approve_critique
        return one_shot()

    ns_rev = _load_workflow_ns(
        REPO_ROOT / "workflows" / "marketing_triad.py",
        {"agent": fake_revision_agent, "phase": lambda n: None, "log": lambda *a: None},
    )
    res_rev = asyncio.run(
        ns_rev["run_marketing_triad"](
            {
                "task": "Revise CTA",
                "mode": "revision",
                "dossier": {
                    "claims": [{"claim_id": "C1", "statement": "Fact", "source_url": "https://example.org", "verified": True}],
                    "policy_risks": [],
                    "summary": "reused dossier",
                },
                "previous_draft": {"title": "Old", "content": "Old script body", "mapped_claim_ids": ["C1"]},
            }
        )
    )
    assert res_rev["final_status"] == "APPROVED"
    assert rev_research_calls["n"] == 0, "Revision mode should reuse provided dossier"
    assert any("Old script body" in p for p in creator_prompts)


def test_p0_2_subagent_guard_forwards_allow_primary_detach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SubagentGuard.sync_qa_workspace / ensure_qa_workspace_sync / sync_qa_branch forward allow_primary_detach."""
    from harness import subagent_guard, triad_protocol

    captured: list[dict[str, Any]] = []

    def fake_sync(maker_branch, target_workspace, repo_root=None, allow_dirty=False, allow_primary_detach=False):
        captured.append(
            {
                "maker_branch": maker_branch,
                "allow_dirty": allow_dirty,
                "allow_primary_detach": allow_primary_detach,
            }
        )
        return {"synced": True}

    monkeypatch.setattr(triad_protocol, "sync_workspace_for_qa", fake_sync)

    guard = subagent_guard.SubagentGuard(repo_root=tmp_path)
    guard.sync_qa_workspace("feat/a", target_dir=tmp_path, allow_dirty=True, allow_primary_detach=True)
    guard.ensure_qa_workspace_sync("feat/b", target_dir=tmp_path, allow_primary_detach=True)
    subagent_guard.sync_qa_branch("feat/c", target_dir=tmp_path, repo_root=tmp_path, allow_primary_detach=True)
    assert len(captured) == 3
    assert all(c["allow_primary_detach"] is True for c in captured)


# =============================================================================
# P0-3: Scope Guard & Unified is_subagent_session()
# =============================================================================
def test_p0_3_scope_guard_and_unified_is_subagent_session() -> None:
    """Scope Guard present in GEMINI.md & global_gemini.md within byte budgets; all hooks share one is_subagent_session."""
    from scripts import (
        _hook_common,
        auto_skill_router_hook,
        enforce_anti_hallucination_hook,
        enforce_triad_process_hook,
        verify_before_handoff_hook,
    )

    gemini_text = (REPO_ROOT / "GEMINI.md").read_text(encoding="utf-8")
    assert "Scope Guard" in gemini_text
    assert "agents/registry.md" in gemini_text
    assert "Build Triad" in gemini_text
    assert (REPO_ROOT / "GEMINI.md").stat().st_size < 8_500

    global_text = (REPO_ROOT / "configs" / "global_gemini.md").read_text(encoding="utf-8")
    assert "Scope Guard" in global_text
    assert (REPO_ROOT / "configs" / "global_gemini.md").stat().st_size < 2_000

    assert enforce_triad_process_hook.is_subagent_session is _hook_common.is_subagent_session
    assert verify_before_handoff_hook.is_subagent_session is _hook_common.is_subagent_session
    assert auto_skill_router_hook.is_subagent_session is _hook_common.is_subagent_session
    assert enforce_anti_hallucination_hook.is_subagent_session is _hook_common.is_subagent_session


# =============================================================================
# P0-4: Remove Hardcoded Fake Logs & Self-Attestation
# =============================================================================
def test_p0_4_app_workflow_no_fake_logs_and_no_placeholder_bypass(tmp_path: Path) -> None:
    """submit_implementation/audit never invent exit_code=0 logs; test_assertion placeholder is rejected."""
    from harness.app_workflow import AppWorkflowStore, WorkflowError

    project = tmp_path / "proj"
    project.mkdir()
    (project / "main.py").write_text("x = 1\n", encoding="utf-8")
    (project / "test_real.py").write_text("def test_real_check():\n    assert 1 == 1\n", encoding="utf-8")

    store = AppWorkflowStore(tmp_path / "brain")
    store.create("t-p04", "Harden workflow", project)
    spec = {
        "scope": "s",
        "design": "d",
        "contracts": "c",
        "risks": "r",
        "evidence_root": str(tmp_path),
        "acceptance_criteria": [{"id": "AC1", "description": "ok", "ui": False}],
        "verification_commands": [
            {"id": "FAIL_CMD", "argv": [sys.executable, "-c", "import sys; sys.exit(1)"], "cwd": ".", "ac_ids": ["AC1"]}
        ],
    }
    st = store.submit_spec("t-p04", spec, "arch")
    store.review_design("t-p04", "APPROVE", "rev", st["spec_sha256"], "ok")
    store.sign_off("t-p04", st["spec_sha256"], "SIGN_OFF: approved")

    # 1. submit_implementation claiming 'all tests passed' with no execution_logs -> REJECTED
    with pytest.raises(WorkflowError, match="Anti-Hallucination Guard"):
        store.submit_implementation("t-p04", "builder", "Đã sửa xong, tất cả test đã pass!")

    st = store.submit_implementation("t-p04", "builder", "Đã cập nhật main.py.")

    # 2. review_code referencing removed placeholder 'test_assertion' -> REJECTED
    with pytest.raises(WorkflowError, match="non-existent or empty test function: test_assertion"):
        store.review_code(
            "t-p04",
            "APPROVE",
            "critic",
            st["spec_sha256"],
            st["manifest_sha256"],
            "AC1 mapped to test_assertion.",
        )

    st = store.review_code(
        "t-p04",
        "APPROVE",
        "critic",
        st["spec_sha256"],
        st["manifest_sha256"],
        "AC1 mapped to test_real_check.",
    )

    # 3. audit with a FAILED execution receipt and self-claimed payload commands -> downgraded to REJECT
    exec_st = store.execute("t-p04", "qa", "FAIL_CMD")
    assert exec_st["execution_receipt"]["exit_code"] == 1
    audit_res = store.audit(
        "t-p04",
        "APPROVE",
        "qa",
        {
            "spec_sha256": st["spec_sha256"],
            "manifest_sha256": st["manifest_sha256"],
            "report": "All tests passed 100%!",
            "commands": [{"id": "FAIL_CMD", "receipt_id": exec_st["execution_receipt"]["receipt_id"]}],
        },
    )
    assert audit_res["overall_verdict"] == "REJECT"
    assert "Anti-Hallucination Guard Rejected" in audit_res["audit"]["report"]


def test_p0_4_harness_doctor_blocks_prose_self_attestation(tmp_path: Path) -> None:
    """harness_doctor Pillar 3 must reject 'All tests passed' prose with zero command exit-code-0 evidence."""
    from scripts.harness_doctor import HarnessDoctor

    report_md = tmp_path / "self_attested.md"
    report_md.write_text("# Report\nAll tests passed without errors!\n", encoding="utf-8")
    issues = HarnessDoctor(repo_root=tmp_path, target_file=report_md).check_pillar_3_hallucination()
    assert any(i.code == "ERR_HALLUCINATION_SPECULATION" and "thiếu log thực thi" in i.message for i in issues)


# =============================================================================
# P0-5: Stop Hook Logic Fixes & Live Observed Bugs
# =============================================================================
def test_p0_5_live_bugs_and_triad_logic_fixes(tmp_path: Path) -> None:
    """Verify Live Bug #1, Live Bug #2, is_researcher, last verdict match, QA rerun, Check 1, shell guard, Model Tiering, and VULN-05."""
    from scripts.enforce_triad_process_hook import (
        _is_shell_file_mutation,
        _is_token_report_artifact,
        classify_subagent_role,
        evaluate_hook_payload,
    )

    # Live Bug #1: Read-Only L1 Analysis with TypeName="research" Security Auditor & Model="inherit" -> ALLOW
    tp_l1 = _write_jsonl(
        tmp_path / "t_l1_readonly.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Audit bảo mật, không sửa code"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[AUTO-SKILL-ROUTER] branch=app | skill=security-review | skill_path=x | triad=Read-Only / L1 Analysis | directive=Read-only",
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Role": "Security Auditor", "Model": "inherit", "Prompt": "Audit"},
                    }
                ],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=aud-1 content=Found 0 critical issues."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Báo cáo audit.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    assert evaluate_hook_payload({"transcriptPath": str(tp_l1), "terminationReason": "NO_TOOL_CALL"}) == {"decision": "allow"}

    # Live Bug #2: Template placeholders excluded from REPORT_PATH_TOKEN_RE / _is_token_report_artifact
    assert _is_token_report_artifact("/brain/<ten-du-an>/report.md") is False
    assert _is_token_report_artifact(".brain/<task_id>.json") is False
    assert _is_token_report_artifact("/brain/conv-1/{id}_report.md") is False

    tp_template = _write_jsonl(
        tmp_path / "t_template_tokens.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Review code"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit", "Prompt": "Audit"}}
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=c1 content=Verdict: APPROVE. Note `.brain/<task_id>.json` and `/brain/illustrative/nonexistent_report.md`.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash", "Prompt": "Verify tests"}}
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=q1 content=Verdict: APPROVE | report_path: {(tmp_path / 'qa_rep.md').as_posix()}",
            },
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(tmp_path / "qa_rep.md")}},
                    {"name": "manage_subagents", "args": {"Action": "kill_all"}},
                ],
            },
        ],
    )
    (tmp_path / "qa_rep.md").write_text("# QA Report\nPASS\n", encoding="utf-8")
    assert evaluate_hook_payload(
        {"transcriptPath": str(tp_template), "workspacePaths": [str(tmp_path)], "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}

    # is_researcher fix: Critic(research) and Architect are NOT is_researcher
    assert classify_subagent_role({"Role": "Code Critic", "TypeName": "research"})["is_researcher"] is False
    assert classify_subagent_role({"Role": "Compliance Critic", "TypeName": "research"})["is_researcher"] is False
    assert classify_subagent_role({"Role": "System Architect", "TypeName": "self"})["is_researcher"] is False
    assert classify_subagent_role({"Role": "Web Researcher", "TypeName": "research"})["is_researcher"] is True

    # Check 1 bypass blocked: direct edit + calling ONLY a Researcher subagent -> BLOCKED
    tp_bypass = _write_jsonl(
        tmp_path / "t_check1_bypass.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix app.py"},
            {
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "edit_file", "args": {"Path": str(tmp_path / "app.py")}},
                    {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Codebase Researcher", "Model": "inherit", "Prompt": "Inspect"}},
                ],
            },
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=r1 content=Inspected."},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Done.",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}],
            },
        ],
    )
    res_bypass = evaluate_hook_payload({"transcriptPath": str(tp_bypass), "terminationReason": "NO_TOOL_CALL"})
    assert res_bypass["decision"] == "continue"
    assert "Quy tắc 1.5" in res_bypass["reason"]

    # Shell mutation guard: redirection, Copy-Item, Move-Item, node -e, and mixed .brain + code bypass
    assert _is_shell_file_mutation("echo x > src/app.py") is True
    assert _is_shell_file_mutation("Copy-Item .brain/tmp.py src/app.py") is True
    assert _is_shell_file_mutation("Move-Item .brain/a.py harness/a.py") is True
    assert _is_shell_file_mutation("node -e \"require('fs').writeFileSync('app.js','1')\"") is True
    assert _is_shell_file_mutation("Set-Content .brain/n.md 'ok'; Set-Content src/app.py 'evil'") is True
    assert _is_shell_file_mutation("Set-Content -Path .brain/note.md -Value 'ok'") is False
    assert _is_shell_file_mutation("pytest -q 2>&1") is False

    # Valid exempt PowerShell variable targets (.brain/ / scratch/ / ~/.gemini/{config,backups})
    assert _is_shell_file_mutation('$sb = "d:\\repo\\.brain\\tmp.md"; Set-Content $sb "ok"') is False
    assert _is_shell_file_mutation('$sb = "d:\\repo\\.brain\\tmp.md"; Remove-Item $sb') is False
    assert _is_shell_file_mutation(
        'Move-Item "C:\\Users\\Trong\\.gemini\\config\\hooks.json" "C:\\Users\\Trong\\.gemini\\backups\\hooks.json"'
    ) is False
    assert _is_shell_file_mutation(
        '$cfg = "C:\\Users\\Trong\\.gemini\\config\\GEMINI.md"; Copy-Item $cfg "C:\\Users\\Trong\\.gemini\\backups\\GEMINI.md"'
    ) is False
    assert _is_shell_file_mutation('$val = "ok"; Set-Content -Path ".brain/out.md" -Value $val') is False
    assert _is_shell_file_mutation('$val = "ok"; Set-Content -Path ".brain/out.md" -Value "$val"') is False
    assert _is_shell_file_mutation(
        'Move-Item "$HOME\\.gemini\\config\\hooks.json" "$HOME\\.gemini\\backups\\hooks.json"'
    ) is False
    assert _is_shell_file_mutation(
        'Copy-Item "$env:USERPROFILE\\.gemini\\config\\GEMINI.md" "$env:USERPROFILE\\.gemini\\backups\\GEMINI.md"'
    ) is False
    assert _is_shell_file_mutation(
        'Copy-Item "~/.gemini/config/hooks.json" "~/.gemini/backups/hooks.json"'
    ) is False

    # Bypass attempts via PowerShell variables, path traversal, or dynamic rebinding MUST remain blocked
    assert _is_shell_file_mutation('$sb = "scripts/foo.py"; Set-Content $sb "evil"') is True
    assert _is_shell_file_mutation('$sb = ".brain/a.txt"; $sb = "scripts/foo.py"; Set-Content $sb "evil"') is True
    assert _is_shell_file_mutation(
        'Move-Item "C:\\Users\\Trong\\.gemini\\config\\hooks.json" "scripts/foo.py"'
    ) is True
    assert _is_shell_file_mutation('Set-Content $unknownVar "evil"') is True
    # 2A: Path traversal
    assert _is_shell_file_mutation('Set-Content -Path ".brain/../scripts/foo.py" -Value "evil"') is True
    assert _is_shell_file_mutation(
        'Copy-Item "C:\\Users\\Trong\\.gemini\\config\\..\\..\\repo\\a.py" "C:\\Users\\Trong\\.gemini\\backups\\a.py"'
    ) is True
    assert _is_shell_file_mutation('$sb = ".brain/../scripts/foo.py"; Set-Content $sb "evil"') is True
    # 2B: Variable rebinding (+=, Join-Path, unquoted, subexpression)
    assert _is_shell_file_mutation('$sb = ".brain/a.txt"; $sb += "/../scripts/foo.py"; Set-Content $sb "evil"') is True
    assert _is_shell_file_mutation('$sb = ".brain/a.txt"; $sb = Join-Path "scripts" "foo.py"; Set-Content $sb "evil"') is True
    assert _is_shell_file_mutation('$sb = ".brain/a.txt"; $sb = scripts/foo.py; Set-Content $sb "evil"') is True
    assert _is_shell_file_mutation('$sb = "$(echo scripts/foo.py)"; Set-Content $sb "evil"') is True

    # Model Tiering & Sandbox: empty/pro QA Model and empty Critic TypeName blocked
    tp_bad_tier = _write_jsonl(
        tmp_path / "t_bad_tier.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build feature"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "Builder ok."},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "Code Critic", "Model": "inherit"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "Critic ok."},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "pro"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "QA ok."},
            {"type": "PLANNER_RESPONSE", "content": "Done.", "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}]},
        ],
    )
    res_bad_tier = evaluate_hook_payload({"transcriptPath": str(tp_bad_tier), "terminationReason": "NO_TOOL_CALL"})
    assert res_bad_tier["decision"] == "continue"
    assert "Sandbox" in res_bad_tier["reason"]
    assert "Model='pro'" in res_bad_tier["reason"]

    # VULN-05: Maker(share) + QA(share) without sync -> BLOCKED
    tp_dual_share = _write_jsonl(
        tmp_path / "t_dual_share.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build feature"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder", "Workspace": "share"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "Builder ok."},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "Critic ok."},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash", "Workspace": "share"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "QA ok."},
            {"type": "PLANNER_RESPONSE", "content": "Done.", "tool_calls": [{"name": "manage_subagents", "args": {"Action": "kill_all"}}]},
        ],
    )
    res_dual_share = evaluate_hook_payload({"transcriptPath": str(tp_dual_share), "terminationReason": "NO_TOOL_CALL"})
    assert res_dual_share["decision"] == "continue"
    assert "VULN-05 (Branch Blindness)" in res_dual_share["reason"]

    # QA rerun clears unresolved QA rejection + Last verdict match (not first)
    qa_rep2 = tmp_path / "qa_rep2.md"
    qa_rep2.write_text("# QA Rerun\nPASS\n", encoding="utf-8")
    tp_qa_rerun = _write_jsonl(
        tmp_path / "t_qa_rerun.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Build module"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Builder"}}]},
            {"type": "GENERIC", "status": "DONE", "content": "Builder ok."},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Code Critic", "Model": "inherit"}}]},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": "[Message] sender=c1 content=Round 1 had Verdict: REJECT. After checking edge case, final Verdict: APPROVE",
            },
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash"}}]},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"[Message] sender=q1 content=Verdict: REJECT (transient env timeout) | report_path: {qa_rep2.as_posix()}"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "QA Auditor", "Model": "flash", "Prompt": f"Rerun {qa_rep2.as_posix()}"}}]},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": f"[Message] sender=q2 content=Verdict: APPROVE | report_path: {qa_rep2.as_posix()}"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Done.",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(qa_rep2)}},
                    {"name": "manage_subagents", "args": {"Action": "kill_all"}},
                ],
            },
        ],
    )
    assert evaluate_hook_payload(
        {"transcriptPath": str(tp_qa_rerun), "workspacePaths": [str(tmp_path)], "terminationReason": "NO_TOOL_CALL"}
    ) == {"decision": "allow"}


def test_p0_5_unified_pipeline_emits_hard_stop_on_continuation_active(tmp_path: Path) -> None:
    """unified_stop_pipeline must emit [ESCALATED_HARD_STOP] before allowing on continuationActive."""
    from scripts.unified_stop_pipeline import run_unified_stop_pipeline

    steps = [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm tra"},
        {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[ANTI-HALLUCINATION-GUARD] retry 1"},
        {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[ANTI-HALLUCINATION-GUARD] retry 2"},
        {"type": "PLANNER_RESPONSE", "content": "Chắc là đoạn code này sẽ ổn."},
    ]
    tp = _write_jsonl(tmp_path / "t_cont_hardstop.jsonl", steps)
    res_emit = run_unified_stop_pipeline(
        {
            "transcriptPath": str(tp),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": True,
            "executionNum": 2,
        }
    )
    assert res_emit["decision"] == "continue"
    assert "[ESCALATED_HARD_STOP]" in res_emit["reason"]

    # Once [ESCALATED_HARD_STOP] is in transcript, allow turn closure
    steps.append({"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": res_emit["reason"]})
    _write_jsonl(tp, steps)
    res_allow = run_unified_stop_pipeline(
        {
            "transcriptPath": str(tp),
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": True,
            "executionNum": 2,
        }
    )
    assert res_allow == {"decision": "allow"}


def test_p0_5_verify_before_handoff_timeout_and_large_workspace_discovery(tmp_path: Path) -> None:
    """TARGET_PYTEST_TIMEOUT == 25 and large workspace (>25 test files) discovers top relevant tests <= 15."""
    from scripts.verify_before_handoff_hook import (
        TARGET_PYTEST_TIMEOUT,
        discover_tests_for_source_mutations,
    )

    assert TARGET_PYTEST_TIMEOUT == 25

    src_dir = tmp_path / "pkg"
    tests_dir = tmp_path / "tests"
    src_dir.mkdir()
    tests_dir.mkdir()
    mod_file = src_dir / "billing_engine.py"
    mod_file.write_text("def charge():\n    return 1\n", encoding="utf-8")

    # Create 30 test files (> FALLBACK_MAX_TEST_FILES=25), 2 of which import billing_engine
    for i in range(28):
        (tests_dir / f"test_unrelated_{i:02d}.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    t_rel1 = tests_dir / "test_invoices_flow.py"
    t_rel1.write_text("from pkg.billing_engine import charge\ndef test_c():\n    assert charge() == 1\n", encoding="utf-8")
    t_rel2 = tests_dir / "test_payments_billing.py"
    t_rel2.write_text("import billing_engine\ndef test_b():\n    assert True\n", encoding="utf-8")

    found = discover_tests_for_source_mutations([str(mod_file)], tmp_path)
    assert t_rel1.resolve() in found
    assert t_rel2.resolve() in found
    assert len(found) <= 15


def test_p0_5_gate_tracker_enforcer_and_audit_markdown_fixes(tmp_path: Path) -> None:
    """gate_tracker ignores errors/research/non-crawler cmds; gate_enforcer clears dirty flags at max retries; audit_markdown ignores code blocks."""
    from scripts.audit_markdown import audit_markdown_files

    tracker = REPO_ROOT / "scripts" / "gate_tracker.py"
    enforcer = REPO_ROOT / "scripts" / "gate_enforcer.py"
    art_dir = tmp_path / "art"
    art_dir.mkdir()

    def _run(script: Path, payload: dict[str, Any]) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip() or "{}")

    # 1. Errored tool call, research subagent, and non-crawler 'rg crawl' do NOT create state JSON
    for conv, extra in (
        ("err-conv", {"error": "write failed", "toolCall": {"name": "write_file", "args": {"Path": str(tmp_path / "a.py")}}}),
        ("res-conv", {"subagentType": "research", "toolCall": {"name": "write_file", "args": {"Path": str(tmp_path / "a.py")}}}),
        ("rg-conv", {"toolCall": {"name": "run_command", "args": {"CommandLine": "rg -n crawl tests/"}}}),
    ):
        _run(tracker, {"conversationId": conv, "artifactDirectoryPath": str(art_dir), "cwd": str(tmp_path), **extra})
        assert not (art_dir / f"gate_state_{conv}.json").exists()

    # 2. gate_enforcer clears dirty flags on MAX_GATE_RETRIES so next turn is NOT blocked
    bad_py = tmp_path / "broken_cb.py"
    bad_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
    base = {"conversationId": "cb-clear", "artifactDirectoryPath": str(art_dir), "cwd": str(tmp_path), "terminationReason": "NO_TOOL_CALL"}
    _run(tracker, {**base, "toolCall": {"name": "write_file", "args": {"Path": str(bad_py)}}})
    assert _run(enforcer, base)["decision"] == "continue"
    assert _run(enforcer, base)["decision"] == "continue"
    assert _run(enforcer, base) == {"decision": "allow"}
    state_after = json.loads((art_dir / "gate_state_cb-clear.json").read_text(encoding="utf-8"))
    assert state_after["dirty_code_files"] == []
    assert state_after["dirty_md_files"] == []
    assert state_after["needs_crawl_audit"] is False
    # Next turn allow immediately without re-blocking stale broken_cb.py
    assert _run(enforcer, base) == {"decision": "allow"}

    # 3. audit_markdown ignores broken links inside fenced code blocks and inline code
    md_code = tmp_path / "doc_code.md"
    md_code.write_text(
        "# Doc\n"
        "Inline example: `[ghost](./missing_inline.md)`.\n\n"
        "```markdown\n"
        "See [fenced ghost](./missing_fenced.md)\n"
        "```\n",
        encoding="utf-8",
    )
    assert audit_markdown_files([str(md_code)]) == []

    md_real_broken = tmp_path / "doc_broken.md"
    md_real_broken.write_text("See [real broken](./missing_real.md).\n", encoding="utf-8")
    errs = audit_markdown_files([str(md_real_broken)])
    assert len(errs) == 1 and "MD_BROKEN_LINK" in errs[0]


# =============================================================================
# Critic Round 1 Regression Tests (P0 Security Hardening)
# =============================================================================
def test_critic_r1_forged_json_receipt_without_key_bin_blocked(tmp_path: Path) -> None:
    """Unsigned/self-written JSON receipt without HMAC key.bin MUST be blocked (never accepted)."""
    from scripts.enforce_anti_hallucination_hook import GUARD_MARKER, evaluate_hook_payload

    forged_receipt = tmp_path / "fake_receipt.json"
    forged_receipt.write_text(
        json.dumps(
            {
                "verified": True,
                "status": "PASS",
                "exit_code": 0,
                "signature": "a" * 64,
                "receipt_sha256": "b" * 64,
            }
        ),
        encoding="utf-8",
    )
    parent_tp = _write_jsonl(
        tmp_path / "parent_forged.jsonl",
        [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Kiểm thử"},
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"[Message] sender=qa-forged content=Verdict: PASS | receipt_path={forged_receipt.as_posix()}",
            },
            {"type": "PLANNER_RESPONSE", "content": "Báo cáo: tất cả test đã pass."},
        ],
    )
    res = evaluate_hook_payload(
        {"transcriptPath": str(parent_tp), "workspacePaths": [str(REPO_ROOT)], "terminationReason": "NO_TOOL_CALL"}
    )
    assert res["decision"] == "continue"
    assert GUARD_MARKER in res["reason"]


def test_critic_r1_subagent_retry_trap_clean_correction_allowed(tmp_path: Path) -> None:
    """After [ANTI-HALLUCINATION-GUARD] blocks a forged send_message, a clean correction MUST allow escape."""
    from scripts.enforce_anti_hallucination_hook import GUARD_MARKER, evaluate_hook_payload

    tp = _write_jsonl(
        tmp_path / "sub_retry_escape.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Role: QA Auditor"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Sent initial report.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "parent-1", "Message": "pytest passed, exit code 0 (12 passed)"},
                    }
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "content": f"{GUARD_MARKER} Phát hiện ảo giác trung gian từ SubAgent.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Đính chính: em chưa chạy pytest trong phiên này.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {"Recipient": "parent-1", "Message": "Correction: pytest has not been executed yet."},
                    }
                ],
            },
        ],
    )
    res = evaluate_hook_payload(
        {
            "transcriptPath": str(tp),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res == {"decision": "allow"}


def test_critic_r1_readonly_code_critic_quoting_inline_code_not_false_positive(tmp_path: Path) -> None:
    """Read-only Code Critic quoting `exit_code == 0` or `HTTP 200` in inline backticks MUST be allowed."""
    from scripts.enforce_anti_hallucination_hook import evaluate_hook_payload

    tp = _write_jsonl(
        tmp_path / "code_critic_inline.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Role: Code Critic"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Completed code review.",
                "tool_calls": [
                    {
                        "name": "send_message",
                        "args": {
                            "Recipient": "parent-1",
                            "Message": (
                                "Verdict: REJECT. At `harness/api.py:42`, guard checks `exit_code == 0` "
                                "and expects `HTTP 200` from `/health`, but misses timeout handling."
                            ),
                        },
                    }
                ],
            },
        ],
    )
    res = evaluate_hook_payload(
        {
            "transcriptPath": str(tp),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res == {"decision": "allow"}


def test_critic_r1_subagent_round2_cannot_launder_round1_pytest_logs(tmp_path: Path) -> None:
    """SubAgent Round 2 claiming test pass after editing code MUST be blocked even if Round 1 had passing pytest."""
    from scripts.enforce_anti_hallucination_hook import GUARD_MARKER, evaluate_hook_payload

    tp = _write_jsonl(
        tmp_path / "sub_multiround.jsonl",
        [
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Round 1: Implement A"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_a.py -q"}}],
            },
            {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 0.\n5 passed in 0.2s"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Round 1 done.",
                "tool_calls": [
                    {"name": "send_message", "args": {"Recipient": "parent-1", "Message": "Round 1: pytest passed, exit code 0"}}
                ],
            },
            # Round 2 wakeup from parent -> new turn boundary!
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "[Message] sender=parent-1 content=Round 2: Fix bug in A"},
            {
                "type": "PLANNER_RESPONSE",
                "content": "Edited A without rerunning pytest.",
                "tool_calls": [
                    {"name": "edit_file", "args": {"Path": "src/a.py"}},
                    {"name": "send_message", "args": {"Recipient": "parent-1", "Message": "Round 2 fixed: pytest passed, exit code 0 (5 passed)"}},
                ],
            },
        ],
    )
    res = evaluate_hook_payload(
        {
            "transcriptPath": str(tp),
            "isSubagent": True,
            "parentConversationId": "parent-1",
            "workspacePaths": [str(REPO_ROOT)],
            "terminationReason": "NO_TOOL_CALL",
        }
    )
    assert res["decision"] == "continue"
    assert GUARD_MARKER in res["reason"]


def test_critic_r1_unified_stop_pipeline_error_recognized_as_hook_feedback() -> None:
    """[UNIFIED-STOP-PIPELINE-ERROR] MUST be classified by is_system_hook_feedback_step."""
    from scripts._hook_common import ALL_HOOK_MARKERS, is_system_hook_feedback_step

    assert "[UNIFIED-STOP-PIPELINE-ERROR]" in ALL_HOOK_MARKERS
    step = {
        "type": "SYSTEM_MESSAGE",
        "source": "SYSTEM",
        "content": "[UNIFIED-STOP-PIPELINE-ERROR] Cổng kiểm soát 'triad' gặp lỗi nội bộ.",
    }
    assert is_system_hook_feedback_step(step) is True


def test_critic_r1_app_workflow_round2_does_not_reuse_round1_receipt(tmp_path: Path) -> None:
    """submit_implementation in Round 2 after code edits MUST NOT reuse Round 1 execution receipt."""
    from harness.app_workflow import AppWorkflowStore, WorkflowError

    project = tmp_path / "proj_r2"
    project.mkdir()
    (project / "main.py").write_text("x = 1\n", encoding="utf-8")
    (project / "test_real.py").write_text("def test_real_check():\n    assert 1 == 1\n", encoding="utf-8")

    store = AppWorkflowStore(tmp_path / "brain")
    store.create("t-r2", "Prevent stale receipt reuse", project)
    spec = {
        "scope": "s",
        "design": "d",
        "contracts": "c",
        "risks": "r",
        "evidence_root": str(tmp_path),
        "acceptance_criteria": [{"id": "AC1", "description": "ok", "ui": False}],
        "verification_commands": [
            {"id": "PASS_CMD", "argv": [sys.executable, "-c", "print('ok')"], "cwd": ".", "ac_ids": ["AC1"]}
        ],
    }
    st = store.submit_spec("t-r2", spec, "arch")
    store.review_design("t-r2", "APPROVE", "rev", st["spec_sha256"], "ok")
    store.sign_off("t-r2", st["spec_sha256"], "SIGN_OFF: approved")

    # Round 1: submit clean -> code review approve -> QA executes PASS_CMD (stores manifest M1 receipt) -> QA rejects
    st = store.submit_implementation("t-r2", "builder", "Đã triển khai main.py v1.")
    st = store.review_code("t-r2", "APPROVE", "critic", st["spec_sha256"], st["manifest_sha256"], "AC1 mapped to test_real_check.")
    exec_st = store.execute("t-r2", "qa", "PASS_CMD")
    assert exec_st["execution_receipt"]["exit_code"] == 0
    store.audit(
        "t-r2",
        "REJECT",
        "qa",
        {
            "spec_sha256": st["spec_sha256"],
            "manifest_sha256": st["manifest_sha256"],
            "report": "Need refactor in main.py",
            "commands": [{"id": "PASS_CMD", "receipt_id": exec_st["execution_receipt"]["receipt_id"]}],
        },
    )

    # Round 2: Builder modifies main.py (new manifest M2 != M1) and claims "All tests passed" WITHOUT new logs -> REJECTED!
    (project / "main.py").write_text("x = 2\n", encoding="utf-8")
    with pytest.raises(WorkflowError, match="Anti-Hallucination Guard"):
        store.submit_implementation("t-r2", "builder", "Đã sửa main.py v2, tất cả test đã pass!")
