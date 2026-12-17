"""Turns per-resource states into the ordered steps and the status (AGENTS.md 6.3-6.6).

WHY it is mechanical: every decision it needs (state, citation, treatment) has already been made and
is recorded upstream, so the planner only assembles. That keeps the interview answer for any step a
three-hop trace: step -> (state, evidence) -> observation line.

Assembly rules, each measured on the 32 samples (PROBLEM_ANALYSIS section 4):
  * FINDING: one per non-compliant resource, citing the latest *citable* file that shows the
    violating state. A finding whose only evidence is not citable at audit_at is not emitted (we never
    cite a later capture); it is listed in `diagnostics`.
  * REMEDIATION: one per finding, `evidence_id` empty (future work).
  * VERIFICATION: one per relevant resource regardless of compliance, i.e. the *required final
    state* of everything the person has. In an INCOMPLETE case these are future checks (empty
    evidence_id); in a COMPLETE case each cites the file proving the current compliant state, and a
    resource with no citable proof cannot be verified, so it is left out and reported.
  * Status: INCOMPLETE iff any resource is non-compliant; otherwise COMPLETE.
  * Order and numbering come from contract.sort_key, so it cannot drift from the evaluator.
"""
from dataclasses import dataclass, field

from contract import OP_PHASE, OP_STATE, sort_key
from policy import Policy
from state import ResourceState


@dataclass
class CasePlan:
    status: str
    steps: list
    diagnostics: list = field(default_factory=list)


def _step(op, system, rid, evidence=""):
    return {"phase": OP_PHASE[op], "system_id": system, "resource_id": rid, "operation": op,
            "state": OP_STATE[op], "evidence_id": evidence}


def plan_case(states: list[ResourceState], policy: Policy) -> CasePlan:
    diagnostics, findings, remediation, verification = [], [], [], []
    noncompliant = False
    relevant = []
    for rs in states:
        t = policy.treatment(rs.record_type)
        if t is None:
            diagnostics.append(f"{rs.resource_id}: no policy mapping for record_type {rs.record_type!r}")
            continue
        relevant.append((rs, t))
        ok = policy.compliant(t, rs.state)
        if ok is None:
            diagnostics.append(f"{rs.resource_id}: state unknown (no observation, no absence proof)")
        elif not ok:
            noncompliant = True
            if rs.cite:
                findings.append(_step(t.finding_op, rs.system_id, rs.resource_id, rs.cite))
            else:
                diagnostics.append(f"{rs.resource_id}: violation with no citable evidence at audit_at")
            if t.remediate_op:
                remediation.append(_step(t.remediate_op, rs.system_id, rs.resource_id))
        if t.required.value == "present" and rs.state.value == "absent":
            diagnostics.append(f"{rs.resource_id}: retained record is missing (no output operation for this)")

    status = "INCOMPLETE" if noncompliant else "COMPLETE"
    for rs, t in relevant:
        if status == "COMPLETE":
            if rs.cite and rs.state is t.required:
                verification.append(_step(t.verify_op, rs.system_id, rs.resource_id, rs.cite))
            else:
                diagnostics.append(f"{rs.resource_id}: cannot verify {t.required.value} in a COMPLETE case "
                                   f"(state={rs.state.value}, citable={bool(rs.cite)})")
        else:
            verification.append(_step(t.verify_op, rs.system_id, rs.resource_id))

    return CasePlan(status, _number(findings + remediation + verification), diagnostics)


def _number(steps):
    steps = sorted(steps, key=sort_key)
    for i, s in enumerate(steps, 1):
        s["step_no"] = i
    return [{k: s[k] for k in ("step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id")}
            for s in steps]


def add_steps(plan: CasePlan, extra: list):
    """Merge steps decided after planning (r005) and renumber, through the same sort_key as everything else."""
    plan.steps = _number(plan.steps + extra)
