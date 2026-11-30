#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Native Antigravity 2.0 `run_workflow` script for the App Triad (Maker -> Code Critic -> QA Auditor).

Invoked via Antigravity `run_workflow` tool:
    run_workflow(
        ScriptPath="<repo>/workflows/app_triad.py",
        Description="Execute App Triad (Maker -> Code Critic -> QA Auditor)",
        Args={
            "task": "Implement feature X with unit tests",
            "spec_sha256": "<optional-64-hex-sha256>",
            "max_critique_rounds": 2,
            "max_qa_rounds": 2,
            "max_total_cycles": 3,
            "parallel_qa": False,  # Optional: run QA Audit + Security/Static check in parallel
            "qa_workspace": "share",  # Optional: "share" (default isolated) or "inherit" (with branch sync guard)
        },
    )

Conventions (per `run-workflow/SKILL.md`):
- Uses `phase()`, `agent(prompt, schema, role, type_name, workspace, model)`, `parallel(items, fn)`, `log()`, and `args`.
- Schemas `CRITIQUE_VERDICT_SCHEMA` and `AUDIT_VERDICT_SCHEMA` are aligned 1:1 with
  `CritiqueVerdictSchema.to_json_schema()` and `AuditVerdictSchema.to_json_schema()` in
  `harness/triad_protocol.py` (inlined here because `run_workflow` scripts cannot import local modules).
- Explicit Model Tiering: Maker (`inherit`, `workspace="share"`), Code Critic (`type_name="research"`, `model="inherit"`),
  QA Auditor (`model="flash"`).
- Deterministic Circuit Breakers: `max_critique_rounds=2`, `max_qa_rounds=2`, `max_total_cycles=3`
  (counts rejection/remediation cycles rather than APPROVE passes).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict

# Aligned with harness.triad_protocol.CritiqueVerdictSchema.to_json_schema()
CRITIQUE_VERDICT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["APPROVE", "REJECT", "ESCALATE"],
            "description": "Critic verdict: APPROVE, REJECT, or ESCALATE.",
        },
        "summary": {
            "type": "string",
            "description": "Concise summary of the critique.",
        },
        "findings": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of GAPs, logic flaws, or edge-case findings (required when REJECT).",
        },
        "ac_coverage": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ac_id": {"type": "string"},
                    "status": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["ac_id", "status"],
            },
            "description": "Acceptance criteria coverage mapping.",
        },
        "recommendations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Actionable remediation steps.",
        },
        "spec_sha256": {"type": "string"},
        "manifest_sha256": {"type": "string"},
    },
    "required": ["verdict", "summary", "findings"],
}

# Aligned with harness.triad_protocol.AuditVerdictSchema.to_json_schema()
AUDIT_VERDICT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["APPROVE", "REJECT", "ESCALATE"],
            "description": "QA Auditor verdict: APPROVE, REJECT, or ESCALATE.",
        },
        "summary": {
            "type": "string",
            "description": "Concise summary of the QA audit.",
        },
        "executed_commands": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "exit_code": {"type": "integer"},
                    "stdout": {"type": "string"},
                    "stderr": {"type": "string"},
                },
                "required": ["command", "exit_code"],
            },
            "description": "Executed verification commands with exit codes (required with exit_code == 0 when APPROVE).",
        },
        "findings": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of defects or test failures found.",
        },
        "evidence_paths": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Paths to test logs, screenshots, or reports.",
        },
        "spec_sha256": {"type": "string"},
        "manifest_sha256": {"type": "string"},
    },
    "required": ["verdict", "summary", "executed_commands"],
}

MAKER_HANDOFF_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["READY_FOR_CRITIC", "BLOCKED"]},
        "workspace_path": {"type": "string"},
        "branch": {"type": "string"},
        "commit_sha": {"type": "string"},
        "spec_sha256": {"type": "string"},
        "modified_files": {"type": "array", "items": {"type": "string"}},
        "test_command": {"type": "string"},
        "test_exit_code": {"type": "integer"},
        "summary": {"type": "string"},
    },
    "required": ["status", "workspace_path", "branch", "commit_sha", "modified_files", "summary"],
}


_SPECULATIVE_RE = re.compile(
    r"\b(?:should\s+work|probably|looks\s+good\s+to\s+me|seems\s+to|"
    r"it\s+should\s+be\s+fine|chắc\s+là|có\s+lẽ|dường\s+như)\b",
    re.IGNORECASE,
)

_SHELL_NOOP_PREFIX_RE = re.compile(
    r"^\s*(?:echo|rem|true|:)\b",
    re.IGNORECASE,
)

_REAL_TEST_CMD_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|"
    r"yarn\s+test|vitest|jest|cargo\s+test|go\s+test|ruff|mypy|tsc|py_compile|"
    r"compileall|eslint|biome|flake8|bandit|semgrep|gitleaks|trivy|"
    r"lint_harness_skills|audit_antigravity|harness_doctor|run_pytest_windows|"
    r"run_verification|clean_state_check)\b",
    re.IGNORECASE,
)


def _validate_maker_handoff_deterministic(maker_handoff: Any) -> list[str]:
    """Deterministically validate Maker handoff fields before allowing Critique/QA APPROVE."""
    issues: list[str] = []
    if not isinstance(maker_handoff, dict):
        return ["Maker handoff payload is not a JSON object"]

    test_ec = (
        maker_handoff.get("test_exit_code")
        if "test_exit_code" in maker_handoff
        else maker_handoff.get("verification_exit_code")
    )

    if "status" in maker_handoff:
        raw_status = maker_handoff.get("status")
        status_val = str(raw_status if raw_status is not None else "").strip().upper()
        if status_val != "READY_FOR_CRITIC":
            issues.append(f"Maker handoff status is {status_val!r} (expected 'READY_FOR_CRITIC')")
    else:
        if not (isinstance(test_ec, int) and not isinstance(test_ec, bool) and test_ec == 0):
            issues.append(
                "Maker handoff is missing 'status' and has no explicit test_exit_code/verification_exit_code == 0"
            )

    commit_sha = str(maker_handoff.get("commit_sha") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit_sha):
        issues.append(f"Maker commit_sha {commit_sha!r} is invalid (expected 7-40 hex chars)")

    if test_ec is not None and (
        not isinstance(test_ec, int) or isinstance(test_ec, bool) or test_ec != 0
    ):
        issues.append(f"Maker test_exit_code must be 0 (got {test_ec!r})")

    summary_val = str(maker_handoff.get("summary") or "")
    if _SPECULATIVE_RE.search(summary_val):
        issues.append("Maker handoff summary contains speculative language")

    return issues


def _enforce_deterministic_critique_gate(
    critique_verdict: Any,
    maker_handoff: Any = None,
) -> Dict[str, Any]:
    """Reject Critique APPROVE if summary uses speculative language or Maker handoff fails deterministic checks."""
    if not isinstance(critique_verdict, dict):
        return {
            "verdict": "REJECT",
            "summary": "Invalid critique payload",
            "findings": ["Critique payload must be an object"],
        }
    if critique_verdict.get("verdict") == "APPROVE":
        gate_issues: list[str] = []
        if maker_handoff is not None:
            gate_issues.extend(_validate_maker_handoff_deterministic(maker_handoff))
        summary_val = str(critique_verdict.get("summary") or "")
        if _SPECULATIVE_RE.search(summary_val):
            gate_issues.append("Code Critic summary contains speculative phrasing.")
        if gate_issues:
            findings = list(critique_verdict.get("findings") or [])
            for issue in gate_issues:
                msg = f"Deterministic Gate: {issue}"
                if msg not in findings:
                    findings.append(msg)
            return {**critique_verdict, "verdict": "REJECT", "findings": findings}
    return critique_verdict


def _enforce_deterministic_qa_gate(
    qa_verdict: Any,
    maker_handoff: Any,
    expected_spec_sha256: str = "",
) -> Dict[str, Any]:
    """Enforce deterministic QA evidence & Maker handoff validity before honoring APPROVE."""
    if not isinstance(qa_verdict, dict):
        return {
            "verdict": "REJECT",
            "summary": "Invalid QA audit payload",
            "executed_commands": [],
            "findings": ["QA verdict payload must be an object"],
        }

    if qa_verdict.get("verdict") != "APPROVE":
        return qa_verdict

    gate_issues: list[str] = _validate_maker_handoff_deterministic(maker_handoff)

    exp_spec_sha = str(expected_spec_sha256 or "").strip()
    maker_spec_sha = (
        str(maker_handoff.get("spec_sha256") or "").strip()
        if isinstance(maker_handoff, dict)
        else ""
    )
    qa_spec_sha = str(qa_verdict.get("spec_sha256") or "").strip()
    if exp_spec_sha and maker_spec_sha and exp_spec_sha != maker_spec_sha:
        gate_issues.append(
            f"spec_sha256 mismatch (expected={exp_spec_sha!r} vs maker={maker_spec_sha!r})"
        )
    if exp_spec_sha and qa_spec_sha and exp_spec_sha != qa_spec_sha:
        gate_issues.append(
            f"spec_sha256 mismatch (expected={exp_spec_sha!r} vs qa={qa_spec_sha!r})"
        )
    if maker_spec_sha and qa_spec_sha and maker_spec_sha != qa_spec_sha:
        gate_issues.append(
            f"spec_sha256 mismatch (maker={maker_spec_sha!r} vs qa={qa_spec_sha!r})"
        )

    summary_val = str(qa_verdict.get("summary") or "")
    if not summary_val.strip():
        gate_issues.append("QA summary is empty")
    elif _SPECULATIVE_RE.search(summary_val):
        gate_issues.append("QA summary contains speculative language")

    cmds = qa_verdict.get("executed_commands")
    if not isinstance(cmds, list) or len(cmds) == 0:
        gate_issues.append("APPROVE requires non-empty executed_commands with exit_code == 0")
    else:
        has_real_runner = False
        for idx, item in enumerate(cmds):
            if not isinstance(item, dict):
                gate_issues.append(f"executed_commands[{idx}] is not an object")
                continue
            cmd_str = str(item.get("command") or "").strip()
            ec = item.get("exit_code")
            if not cmd_str:
                gate_issues.append(f"executed_commands[{idx}].command is empty")
            elif not _SHELL_NOOP_PREFIX_RE.match(cmd_str) and _REAL_TEST_CMD_RE.search(cmd_str):
                has_real_runner = True
            if not isinstance(ec, int) or isinstance(ec, bool) or ec != 0:
                gate_issues.append(f"executed_commands[{idx}].exit_code must be 0 for APPROVE (got {ec!r})")
        if not has_real_runner:
            gate_issues.append(
                "APPROVE requires at least one real verification runner command in executed_commands"
            )

    if gate_issues:
        merged_findings = list(qa_verdict.get("findings") or [])
        for issue in gate_issues:
            msg = f"Deterministic QA Gate: {issue}"
            if msg not in merged_findings:
                merged_findings.append(msg)
        return {
            **qa_verdict,
            "verdict": "REJECT",
            "findings": merged_findings,
        }

    return qa_verdict


def _format_workspace_sync_context(maker_handoff: Dict[str, Any], sync_note: str = "") -> str:
    """Build explicit branch/worktree coordinates so Critic and QA never audit stale parent HEAD."""
    ws_path = str(maker_handoff.get("workspace_path") or "").strip() or "N/A"
    branch = str(maker_handoff.get("branch") or "").strip() or "N/A"
    commit_sha = str(maker_handoff.get("commit_sha") or "").strip() or "N/A"
    lines = [
        "Branch/Workspace Verification Coordinates (Anti-VULN-05):",
        f"- workspace_path: {ws_path}",
        f"- branch: {branch}",
        f"- commit_sha: {commit_sha}",
        "- Inspect/verify changes strictly against this exact workspace_path/commit_sha (never stale parent HEAD).",
    ]
    if sync_note:
        lines.append(f"- workspace_sync_status: {sync_note}")
    return "\n".join(lines)


async def run_app_triad(workflow_args: Dict[str, Any]) -> Dict[str, Any]:
    """Execute the App Triad loop with deterministic circuit breakers."""
    task = str(workflow_args.get("task") or "").strip()
    if not task:
        raise ValueError("Args['task'] is required for workflows/app_triad.py")

    spec_sha256 = str(workflow_args.get("spec_sha256") or "")
    max_critique_rounds = int(workflow_args.get("max_critique_rounds", 2))
    max_qa_rounds = int(workflow_args.get("max_qa_rounds", 2))
    max_total_cycles = int(workflow_args.get("max_total_cycles", 3))
    parallel_qa = bool(workflow_args.get("parallel_qa", False))
    qa_workspace = str(workflow_args.get("qa_workspace") or "share").strip() or "share"
    sync_before_qa = bool(workflow_args.get("sync_before_qa", True))
    total_cycles = 0

    # 1. Stateful Maker (Builder) handle in isolated share workspace
    phase("Implementation (Maker)")
    maker = agent(
        role="Maker / Builder",
        type_name="self",
        workspace="share",
        model="inherit",
    )
    maker_prompt = (
        "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
        "Role: App Builder (Maker).\n"
        "Invariants: Follow Karpathy principles, run deterministic tests/linters before handoff, "
        "commit changes on your branch, report exact workspace_path + branch + commit_sha in handoff, "
        "and never hardcode secrets.\n"
        f"Spec SHA256: {spec_sha256 or 'N/A'}\n\n"
        "# VARIABLE TASK BRIEF:\n"
        f"Task:\n{task}"
    )
    maker_handoff = await maker(maker_prompt, schema=MAKER_HANDOFF_SCHEMA)
    log(f"Maker handoff: {json.dumps(maker_handoff, ensure_ascii=False)}")

    # 2. Code Critic loop (read-only research sandbox, max_critique_rounds = 2)
    critique_verdict: Dict[str, Any] = {}
    for round_idx in range(1, max_critique_rounds + 1):
        phase(f"Code Critique (Round {round_idx}/{max_critique_rounds}, Rejections {total_cycles}/{max_total_cycles})")
        sync_ctx = _format_workspace_sync_context(maker_handoff)
        pre_critique_issues = _validate_maker_handoff_deterministic(maker_handoff)
        pre_critique_note = (
            "Pre-Critique Maker Handoff Validation: PASS"
            if not pre_critique_issues
            else "Pre-Critique Maker Handoff Validation: FAIL — "
            + "; ".join(pre_critique_issues)
            + " (MUST REJECT until Maker resolves these blockers)"
        )
        critic_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: Code Critic (Independent Read-Only Reviewer).\n"
            "Invariants: Read full context at Maker's workspace_path/commit_sha, verify GAPs, logic, edge cases, "
            "and AC coverage. Do NOT edit code. If REJECT, provide non-empty actionable findings.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Task:\n{task}\n\n"
            f"{sync_ctx}\n\n"
            f"{pre_critique_note}\n\n"
            f"Maker Handoff:\n{json.dumps(maker_handoff, ensure_ascii=False)}"
        )
        critique_verdict = await agent(
            prompt=critic_prompt,
            schema=CRITIQUE_VERDICT_SCHEMA,
            role=f"Code Critic (R{round_idx})",
            type_name="research",
            workspace="inherit",
            model="inherit",
        )
        critique_verdict = _enforce_deterministic_critique_gate(
            critique_verdict,
            maker_handoff=maker_handoff,
        )
        log(f"Code Critic R{round_idx} verdict: {critique_verdict.get('verdict')}")

        if critique_verdict.get("verdict") == "APPROVE":
            break

        total_cycles += 1
        if (
            round_idx >= max_critique_rounds
            or total_cycles >= max_total_cycles
            or critique_verdict.get("verdict") == "ESCALATE"
        ):
            result = {
                "final_status": "ESCALATED",
                "stage": "CRITIQUE",
                "rounds_used": round_idx,
                "total_cycles": total_cycles,
                "critique": critique_verdict,
            }
            log(f"Circuit breaker triggered at Code Critique: {json.dumps(result, ensure_ascii=False)}")
            return result

        phase(f"Maker Remediation for Critique (Round {round_idx})")
        fix_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: App Builder (Maker) — Remediation.\n"
            "Fix every finding raised by Code Critic, re-run tests, commit, and return updated workspace_path/branch/commit_sha.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Critic Findings:\n{json.dumps(critique_verdict, ensure_ascii=False)}"
        )
        maker_handoff = await maker(fix_prompt, schema=MAKER_HANDOFF_SCHEMA)

    # 3. QA Auditor loop (max_qa_rounds = 2, total_cycles <= max_total_cycles, model="flash")
    qa_verdict: Dict[str, Any] = {}
    for qa_idx in range(1, max_qa_rounds + 1):
        if total_cycles >= max_total_cycles:
            result = {
                "final_status": "ESCALATED",
                "stage": "QA_AUDIT",
                "rounds_used": qa_idx - 1,
                "total_cycles": total_cycles,
                "reason": "max_total_cycles reached before QA Audit",
            }
            log(f"Total cycle circuit breaker triggered: {json.dumps(result, ensure_ascii=False)}")
            return result

        sync_note = f"qa_workspace={qa_workspace}"
        maker_commit = str(maker_handoff.get("commit_sha") or "").strip()
        maker_ws_path = str(maker_handoff.get("workspace_path") or "").strip()
        if sync_before_qa and maker_commit:
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", maker_commit):
                sync_note = (
                    f"invalid commit_sha rejected ({maker_commit!r}); "
                    f"refused shell sync; QA MUST inspect workspace_path={maker_ws_path}"
                )
            else:
                call_tool_fn = globals().get("call_tool")
                if callable(call_tool_fn):
                    try:
                        sync_cmd = f"git rev-parse --verify {maker_commit}"
                        await call_tool_fn(
                            "run_command",
                            CommandLine=sync_cmd,
                            WaitMsBeforeAsync=5000,
                            toolSummary="Verify Maker commit sync",
                        )
                        sync_note = (
                            f"verified commit_sha={maker_commit} available for QA sync "
                            f"(qa_workspace={qa_workspace}; cwd={maker_ws_path})"
                        )
                    except Exception as exc:
                        sync_note = f"sync check warning ({exc}); QA MUST run tests inside workspace_path={maker_ws_path}"
                else:
                    sync_note = f"QA MUST run tests inside workspace_path={maker_ws_path} at commit_sha={maker_commit}"

        sync_ctx = _format_workspace_sync_context(maker_handoff, sync_note=sync_note)
        phase(f"QA Audit (Round {qa_idx}/{max_qa_rounds}, Rejections {total_cycles}/{max_total_cycles})")
        qa_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: QA Auditor (Independent Verifier).\n"
            f"Invariants: Rerun test suite deterministically with cwd at Maker's exact workspace_path ({maker_ws_path or 'N/A'}) "
            f"and commit_sha ({maker_commit or 'N/A'}) (never stale parent HEAD), verify physical paths, zero secrets, "
            "and attach real test runner executed_commands with exit_code == 0 for APPROVE.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Task:\n{task}\n\n"
            f"{sync_ctx}\n\n"
            f"Maker Handoff:\n{json.dumps(maker_handoff, ensure_ascii=False)}\n\n"
            f"Code Critic Verdict:\n{json.dumps(critique_verdict, ensure_ascii=False)}"
        )
        if parallel_qa:
            sec_prompt = (
                "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
                "Role: Security & Static Verifier (Parallel QA).\n"
                "Invariants: Scan modified files at Maker's exact workspace_path/commit_sha for hardcoded secrets, "
                "injection risks, and AST/lint errors; attach executed_commands with exit_code == 0 for APPROVE.\n\n"
                "# VARIABLE TASK BRIEF:\n"
                f"Task:\n{task}\n\n"
                f"{sync_ctx}\n\n"
                f"Maker Handoff:\n{json.dumps(maker_handoff, ensure_ascii=False)}"
            )
            qa_specs = [
                (f"QA Auditor (R{qa_idx})", qa_prompt),
                (f"Security Verifier (R{qa_idx})", sec_prompt),
            ]
            qa_verdict, sec_verdict = await parallel(
                qa_specs,
                lambda spec: agent(
                    prompt=spec[1],
                    schema=AUDIT_VERDICT_SCHEMA,
                    role=spec[0],
                    type_name="self",
                    workspace=qa_workspace,
                    model="flash",
                ),
            )
            qa_verdict = _enforce_deterministic_qa_gate(
                qa_verdict, maker_handoff, expected_spec_sha256=spec_sha256
            )
            sec_verdict = _enforce_deterministic_qa_gate(
                sec_verdict, maker_handoff, expected_spec_sha256=spec_sha256
            )
            log(f"Parallel Security Verifier R{qa_idx} verdict: {sec_verdict.get('verdict')}")
            if sec_verdict.get("verdict") != "APPROVE":
                merged_verdict = (
                    "ESCALATE"
                    if "ESCALATE" in (qa_verdict.get("verdict"), sec_verdict.get("verdict"))
                    else sec_verdict.get("verdict", "REJECT")
                )
                qa_verdict = {
                    **qa_verdict,
                    "verdict": merged_verdict,
                    "findings": list(qa_verdict.get("findings") or []) + list(sec_verdict.get("findings") or []),
                    "summary": f"{qa_verdict.get('summary', '')} | Security: {sec_verdict.get('summary', '')}".strip(" |"),
                }
        else:
            qa_verdict = await agent(
                prompt=qa_prompt,
                schema=AUDIT_VERDICT_SCHEMA,
                role=f"QA Auditor (R{qa_idx})",
                type_name="self",
                workspace=qa_workspace,
                model="flash",
            )
            qa_verdict = _enforce_deterministic_qa_gate(
                qa_verdict, maker_handoff, expected_spec_sha256=spec_sha256
            )
        log(f"QA Auditor R{qa_idx} verdict: {qa_verdict.get('verdict')}")

        if qa_verdict.get("verdict") == "APPROVE":
            result = {
                "final_status": "APPROVED",
                "total_cycles": total_cycles,
                "maker_handoff": maker_handoff,
                "critique": critique_verdict,
                "qa_audit": qa_verdict,
            }
            log(f"App Triad APPROVED: {json.dumps(result, ensure_ascii=False)}")
            return result

        total_cycles += 1
        if (
            qa_idx >= max_qa_rounds
            or total_cycles >= max_total_cycles
            or qa_verdict.get("verdict") == "ESCALATE"
        ):
            result = {
                "final_status": "ESCALATED",
                "stage": "QA_AUDIT",
                "rounds_used": qa_idx,
                "total_cycles": total_cycles,
                "qa_audit": qa_verdict,
            }
            log(f"Circuit breaker triggered at QA Audit: {json.dumps(result, ensure_ascii=False)}")
            return result

        phase(f"Maker Remediation for QA (Round {qa_idx})")
        qa_fix_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: App Builder (Maker) — QA Remediation.\n"
            "Fix every test failure or defect reported by QA Auditor, re-run tests, commit, "
            "and return updated workspace_path/branch/commit_sha.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"QA Findings:\n{json.dumps(qa_verdict, ensure_ascii=False)}"
        )
        maker_handoff = await maker(qa_fix_prompt, schema=MAKER_HANDOFF_SCHEMA)

    return {"final_status": "ESCALATED", "stage": "UNKNOWN", "total_cycles": total_cycles}


result = await run_app_triad(args if "args" in globals() else {})
print(json.dumps(result, ensure_ascii=False))
