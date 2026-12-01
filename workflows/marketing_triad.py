#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Native Antigravity 2.0 `run_workflow` script for the Marketing Triad (Web Researcher -> Creator -> Compliance Critic).

Invoked via Antigravity `run_workflow` tool:
    run_workflow(
        ScriptPath="<repo>/workflows/marketing_triad.py",
        Description="Execute Marketing Triad (Researcher -> Creator -> Compliance Critic)",
        Args={
            "task": "Write or revise marketing script / content",
            "mode": "pipeline",  # "pipeline" | "research-only" | "revision"
            "max_critique_rounds": 2,
        },
    )

Conventions (per `run-workflow/SKILL.md` and `docs/marketing-workflow-guide.md`):
- Uses `phase()`, `agent(prompt, schema, role, type_name, workspace, model)`, `log()`, and `args`.
- Compliance Critic runs in read-only sandbox (`type_name="research"`, `model="inherit"`).
- Enforces 4-pillar Compliance Critique (`source_accuracy`, `policy`, `integrity`, `task_quality`).
- Deterministic Circuit Breaker: `max_critique_rounds=2`.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict

DOSSIER_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "dossier_sha256": {"type": "string"},
        "sources": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "reference": {"type": "string"},
                    "retrieved_at": {"type": "string"},
                },
                "required": ["id", "reference"],
            },
        },
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim_id": {"type": "string"},
                    "statement": {"type": "string"},
                    "source_url": {"type": "string"},
                    "verified": {"type": "boolean"},
                    "units": {"type": "string"},
                    "timeframe": {"type": "string"},
                },
                "required": ["claim_id", "statement", "source_url", "verified"],
            },
        },
        "limitations": {
            "type": "array",
            "items": {"type": "string"},
        },
        "policy_risks": {
            "type": "array",
            "items": {"type": "string"},
            "description": "YPP, EDSA, Meta, or platform compliance risks detected.",
        },
        "summary": {"type": "string"},
    },
    "required": ["claims", "policy_risks", "summary"],
}

CREATOR_DRAFT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "content": {"type": "string"},
        "mapped_claim_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
        "summary": {"type": "string"},
    },
    "required": ["content", "mapped_claim_ids", "summary"],
}

MARKETING_CRITIQUE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["APPROVE", "REJECT", "ESCALATE"],
            "description": "Compliance Critic verdict: APPROVE, REJECT, or ESCALATE.",
        },
        "pillars": {
            "type": "object",
            "properties": {
                "source_accuracy": {"type": "string", "enum": ["PASS", "FAIL"]},
                "policy": {"type": "string", "enum": ["PASS", "FAIL"]},
                "integrity": {"type": "string", "enum": ["PASS", "FAIL"]},
                "task_quality": {"type": "string", "enum": ["PASS", "FAIL"]},
            },
            "required": ["source_accuracy", "policy", "integrity", "task_quality"],
        },
        "claim_checks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "evidence": {"type": "string"},
                },
                "required": ["claim_id", "status"],
            },
        },
        "findings": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Actionable policy/accuracy/quality findings (required when REJECT).",
        },
        "recommendations": {
            "type": "array",
            "items": {"type": "string"},
        },
        "summary": {"type": "string"},
    },
    "required": ["verdict", "pillars", "findings", "summary"],
}


REQUIRED_COMPLIANCE_PILLARS = ("source_accuracy", "policy", "integrity", "task_quality")

_HTTP_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
_MKT_SCOPE_GUARD = (
    "Scope Guard: You are a run_workflow worker, NOT the Root Orchestrator. "
    "Execute your assigned role directly; NEVER call invoke_subagent, manage_subagents, or ask_question "
    "(if blocked by missing requirements, return verdict='ESCALATE' or document limitations clearly)."
)


def _enforce_deterministic_marketing_gate(
    critique: Any,
    dossier: Any,
    draft: Any = None,
    *,
    check_draft_claims: bool = True,
) -> Dict[str, Any]:
    """Deterministically enforce 4-pillar PASS and verified dossier claim mapping before honoring APPROVE."""
    if not isinstance(critique, dict):
        return {
            "verdict": "REJECT",
            "pillars": {p: "FAIL" for p in REQUIRED_COMPLIANCE_PILLARS},
            "findings": ["Compliance critique payload must be an object"],
            "summary": "Invalid critique payload",
        }

    if critique.get("verdict") != "APPROVE":
        return critique

    gate_issues: list[str] = []
    pillars = critique.get("pillars") if isinstance(critique.get("pillars"), dict) else {}
    failed_pillars = [p for p in REQUIRED_COMPLIANCE_PILLARS if pillars.get(p) != "PASS"]
    if failed_pillars:
        gate_issues.append(
            f"All 4 compliance pillars must equal 'PASS' for APPROVE (failed: {', '.join(failed_pillars)})"
        )

    raw_claims = dossier.get("claims") if isinstance(dossier, dict) else []
    has_dossier_claims = isinstance(raw_claims, list) and any(
        isinstance(c, dict) and str(c.get("claim_id") or "").strip()
        for c in raw_claims
    )
    verified_claims_by_id: Dict[str, Dict[str, Any]] = {}
    for c in (raw_claims if isinstance(raw_claims, list) else []):
        if isinstance(c, dict) and str(c.get("claim_id") or "").strip() and c.get("verified") is True:
            verified_claims_by_id[str(c.get("claim_id")).strip()] = c
    verified_claim_ids = set(verified_claims_by_id.keys())

    if check_draft_claims:
        if not isinstance(draft, dict):
            gate_issues.append("Creator draft payload is missing or invalid")
        else:
            draft_content = str(draft.get("content") or "").strip()
            mapped_ids = draft.get("mapped_claim_ids")
            if not isinstance(mapped_ids, list):
                gate_issues.append("Creator draft 'mapped_claim_ids' must be a list")
            elif len(mapped_ids) == 0:
                if verified_claim_ids or has_dossier_claims:
                    gate_issues.append(
                        "Creator draft 'mapped_claim_ids' cannot be empty when dossier contains claims"
                    )
                elif len(draft_content) >= 50:
                    gate_issues.append(
                        "Creator draft with substantive content (>= 50 chars) requires at least 1 verified claim "
                        "with a valid http(s) source_url (cannot bypass with claims=[] and mapped_claim_ids=[])"
                    )
            else:
                normalized_mapped = [str(cid).strip() for cid in mapped_ids if str(cid).strip()]
                if not normalized_mapped:
                    gate_issues.append("Creator draft 'mapped_claim_ids' contains only blank entries")
                else:
                    unverified_mapped = [
                        cid for cid in normalized_mapped if cid not in verified_claim_ids
                    ]
                    if unverified_mapped:
                        gate_issues.append(
                            f"Draft mapped unverified or non-existent claim_ids: {', '.join(unverified_mapped)}"
                        )
                    invalid_url_claims = [
                        cid
                        for cid in normalized_mapped
                        if cid in verified_claims_by_id
                        and not _HTTP_URL_RE.match(
                            str(verified_claims_by_id[cid].get("source_url") or "").strip()
                        )
                    ]
                    if invalid_url_claims:
                        gate_issues.append(
                            "Mapped verified claims must have valid http(s) source_url "
                            f"(invalid: {', '.join(invalid_url_claims)})"
                        )

    if gate_issues:
        merged_findings = list(critique.get("findings") or [])
        for issue in gate_issues:
            msg = f"Deterministic Compliance Gate: {issue}"
            if msg not in merged_findings:
                merged_findings.append(msg)
        return {
            **critique,
            "verdict": "REJECT",
            "findings": merged_findings,
        }

    return critique


async def run_marketing_triad(workflow_args: Dict[str, Any]) -> Dict[str, Any]:
    """Execute the Marketing Triad pipeline/loop with deterministic circuit breaker."""
    task = str(workflow_args.get("task") or "").strip()
    if not task:
        raise ValueError("Args['task'] is required for workflows/marketing_triad.py")

    mode = str(workflow_args.get("mode") or "pipeline").strip()
    max_critique_rounds = int(workflow_args.get("max_critique_rounds", 2))
    provided_dossier = workflow_args.get("dossier")
    provided_previous_draft = workflow_args.get("previous_draft")

    # 1. Web Researcher -> Dossier (reuse provided dossier in revision mode when supplied)
    if mode == "revision" and isinstance(provided_dossier, dict) and provided_dossier:
        phase("Reuse Provided Research Dossier (Revision Mode)")
        dossier = provided_dossier
        log(f"Reused provided Research Dossier claims={len(dossier.get('claims', []))}")
    else:
        phase("Web Research (Dossier)")
        research_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: Web Researcher.\n"
            f"{_MKT_SCOPE_GUARD}\n"
            "Persona & Rubric: Follow `agents/marketing/web_researcher.md` and `rubrics/content_compliance_rubric.md`.\n"
            "Invariants: Gather verified facts with valid http(s) source_urls, assign claim_ids, include units/timeframe/limitations, "
            "and flag YPP/EDSA/Meta policy risks. Never invent sources.\n"
            f"Mode: {mode}\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Task:\n{task}"
        )
        dossier = await agent(
            prompt=research_prompt,
            schema=DOSSIER_SCHEMA,
            role="Web Researcher",
            type_name="self",
            workspace="inherit",
            model="inherit",
        )
        log(f"Research Dossier claims={len(dossier.get('claims', []))}")

    if mode == "research-only":
        res_critique: Dict[str, Any] = {}
        for round_idx in range(1, max_critique_rounds + 1):
            phase(f"Compliance Critique (Research-Only Round {round_idx}/{max_critique_rounds})")
            res_critique = await agent(
                prompt=(
                    "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
                    "Role: Compliance Critic (Research-Only Read-Only Mode).\n"
                    f"{_MKT_SCOPE_GUARD}\n"
                    "Persona & Rubric: Follow `agents/marketing/compliance_critic.md` and `rubrics/content_compliance_rubric.md`.\n"
                    "Audit the research dossier across source_accuracy, policy, integrity, and task_quality. "
                    "Do NOT modify files. If REJECT, provide non-empty actionable findings.\n\n"
                    "# VARIABLE TASK BRIEF:\n"
                    f"Task:\n{task}\n\n"
                    f"Dossier:\n{json.dumps(dossier, ensure_ascii=False)}"
                ),
                schema=MARKETING_CRITIQUE_SCHEMA,
                role=f"Compliance Critic (Research R{round_idx})",
                type_name="research",
                workspace="inherit",
                model="inherit",
            )
            res_critique = _enforce_deterministic_marketing_gate(
                res_critique,
                dossier,
                None,
                check_draft_claims=False,
            )
            log(f"Compliance Critic (Research) R{round_idx} verdict: {res_critique.get('verdict')}")

            if res_critique.get("verdict") == "APPROVE":
                return {
                    "final_status": "APPROVED",
                    "mode": mode,
                    "rounds_used": round_idx,
                    "dossier": dossier,
                    "critique": res_critique,
                }

            if round_idx >= max_critique_rounds or res_critique.get("verdict") == "ESCALATE":
                return {
                    "final_status": "ESCALATED",
                    "mode": mode,
                    "rounds_used": round_idx,
                    "dossier": dossier,
                    "critique": res_critique,
                }

            phase(f"Web Researcher Remediation (Round {round_idx})")
            dossier_fix_prompt = (
                "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
                "Role: Web Researcher — Remediation.\n"
                f"{_MKT_SCOPE_GUARD}\n"
                "Persona & Rubric: Follow `agents/marketing/web_researcher.md` and `rubrics/content_compliance_rubric.md`.\n"
                "Fix every finding raised by Compliance Critic, verify http(s) source_urls, and return updated Dossier.\n\n"
                "# VARIABLE TASK BRIEF:\n"
                f"Task:\n{task}\n\n"
                f"Previous Dossier:\n{json.dumps(dossier, ensure_ascii=False)}\n\n"
                f"Critic Findings:\n{json.dumps(res_critique, ensure_ascii=False)}"
            )
            dossier = await agent(
                prompt=dossier_fix_prompt,
                schema=DOSSIER_SCHEMA,
                role=f"Web Researcher (Revision R{round_idx})",
                type_name="self",
                workspace="inherit",
                model="inherit",
            )
        return {
            "final_status": "ESCALATED",
            "mode": mode,
            "dossier": dossier,
            "critique": res_critique,
        }

    # 2. Stateful Creator handle -> Draft mapped to Dossier claim IDs
    phase("Content Creation (Creator)")
    creator = agent(
        role="Content Creator",
        type_name="self",
        workspace="inherit",
        model="inherit",
    )
    prev_draft_section = ""
    if mode == "revision" and provided_previous_draft:
        prev_serialized = (
            json.dumps(provided_previous_draft, ensure_ascii=False)
            if isinstance(provided_previous_draft, (dict, list))
            else str(provided_previous_draft)
        )
        prev_draft_section = f"\n\nPrevious Draft to Revise:\n{prev_serialized}"
    creator_prompt = (
        "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
        "Role: Content Creator (Maker).\n"
        f"{_MKT_SCOPE_GUARD}\n"
        "Persona & Rubric: Follow `agents/marketing/creator.md` and `rubrics/content_compliance_rubric.md`.\n"
        "Invariants: Draft or revise content strictly grounded in the Research Dossier. "
        "Map every factual claim to a valid verified claim_id with an http(s) source_url from the dossier.\n"
        f"Mode: {mode}\n\n"
        "# VARIABLE TASK BRIEF:\n"
        f"Task:\n{task}\n\n"
        f"Dossier:\n{json.dumps(dossier, ensure_ascii=False)}"
        f"{prev_draft_section}"
    )
    draft = await creator(creator_prompt, schema=CREATOR_DRAFT_SCHEMA)
    log(f"Creator draft ready, mapped_claim_ids={draft.get('mapped_claim_ids', [])}")

    # 3. Compliance Critic loop (read-only research sandbox, max_critique_rounds = 2)
    critique: Dict[str, Any] = {}
    for round_idx in range(1, max_critique_rounds + 1):
        phase(f"Compliance Critique (Round {round_idx}/{max_critique_rounds})")
        critic_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: Compliance Critic (Independent Read-Only Reviewer).\n"
            f"{_MKT_SCOPE_GUARD}\n"
            "Persona & Rubric: Follow `agents/marketing/compliance_critic.md` and `rubrics/content_compliance_rubric.md`.\n"
            "Audit the Creator draft against the Dossier across all 4 pillars: "
            "source_accuracy, policy, integrity, task_quality. Do NOT modify files. "
            "If REJECT, provide non-empty actionable findings.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Task:\n{task}\n\n"
            f"Dossier:\n{json.dumps(dossier, ensure_ascii=False)}\n\n"
            f"Draft:\n{json.dumps(draft, ensure_ascii=False)}"
        )
        critique = await agent(
            prompt=critic_prompt,
            schema=MARKETING_CRITIQUE_SCHEMA,
            role=f"Compliance Critic (R{round_idx})",
            type_name="research",
            workspace="inherit",
            model="inherit",
        )
        critique = _enforce_deterministic_marketing_gate(
            critique,
            dossier,
            draft,
            check_draft_claims=True,
        )
        log(f"Compliance Critic R{round_idx} verdict: {critique.get('verdict')}")

        if critique.get("verdict") == "APPROVE":
            result = {
                "final_status": "APPROVED",
                "mode": mode,
                "dossier": dossier,
                "draft": draft,
                "critique": critique,
            }
            log(f"Marketing Triad APPROVED: {json.dumps(result, ensure_ascii=False)}")
            return result

        if round_idx >= max_critique_rounds or critique.get("verdict") == "ESCALATE":
            result = {
                "final_status": "ESCALATED",
                "mode": mode,
                "rounds_used": round_idx,
                "dossier": dossier,
                "draft": draft,
                "critique": critique,
            }
            log(f"Circuit breaker triggered at Compliance Critique: {json.dumps(result, ensure_ascii=False)}")
            return result

        phase(f"Creator Revision (Round {round_idx})")
        rev_prompt = (
            "# FIXED PREFIX: SYSTEM INVARIANTS & ROLE SPECIFICATION\n"
            "Role: Content Creator (Maker) — Revision.\n"
            f"{_MKT_SCOPE_GUARD}\n"
            "Persona & Rubric: Follow `agents/marketing/creator.md` and `rubrics/content_compliance_rubric.md`.\n"
            "Fix every finding raised by Compliance Critic while keeping all claims grounded in the Dossier.\n\n"
            "# VARIABLE TASK BRIEF:\n"
            f"Task:\n{task}\n\n"
            f"Dossier:\n{json.dumps(dossier, ensure_ascii=False)}\n\n"
            f"Previous Draft:\n{json.dumps(draft, ensure_ascii=False)}\n\n"
            f"Critic Findings:\n{json.dumps(critique, ensure_ascii=False)}"
        )
        draft = await creator(rev_prompt, schema=CREATOR_DRAFT_SCHEMA)

    return {"final_status": "ESCALATED", "stage": "UNKNOWN"}


result = await run_marketing_triad(args if "args" in globals() else {})
print(json.dumps(result, ensure_ascii=False))
