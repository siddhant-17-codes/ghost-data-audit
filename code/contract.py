"""Output contract for Ghost Data Still Exists: the single source of truth for phases, operations,
states and step order.

Everything here is transcribed from problem_statement.md ("Allowed Operations", "Rules") and
AGENTS.md §6.3-§6.4. Both the pipeline and the evaluator import it, so a contract mistake shows up
as a format error in every run instead of hiding in one module.
"""

import re

PHASES = ("FINDING", "REMEDIATION", "VERIFICATION")

# (phase, operation, state), in the exact table order of the problem statement. The position in this
# tuple is the within-phase sort rank: "follow the operation order in the table above".
OPERATIONS = (
    ("FINDING", "REPORT_REMAINING_RECORD", "PRESENT"),
    ("FINDING", "REPORT_EXPOSED_PII", "PRESENT"),
    ("FINDING", "REPORT_ACTIVE_DATA_FLOW", "ACTIVE"),
    ("FINDING", "REPORT_RESTORE_RISK", "ACTIVE"),
    ("REMEDIATION", "DISABLE_DATA_FLOW", "DISABLED"),
    ("REMEDIATION", "BLOCK_RESTORE", "BLOCKED"),
    ("REMEDIATION", "DELETE_RECORD", "ABSENT"),
    ("REMEDIATION", "REDACT_RECORD", "REDACTED"),
    ("REMEDIATION", "ANONYMIZE_RECORD", "ANONYMIZED"),
    ("VERIFICATION", "VERIFY_RECORD_ABSENT", "ABSENT"),
    ("VERIFICATION", "VERIFY_RECORD_PRESENT", "PRESENT"),
    ("VERIFICATION", "VERIFY_RECORD_REDACTED", "REDACTED"),
    ("VERIFICATION", "VERIFY_RECORD_ANONYMIZED", "ANONYMIZED"),
    ("VERIFICATION", "VERIFY_DATA_FLOW_DISABLED", "DISABLED"),
    ("VERIFICATION", "VERIFY_RESTORE_BLOCKED", "BLOCKED"),
)

OP_PHASE = {op: phase for phase, op, _ in OPERATIONS}
OP_STATE = {op: state for _, op, state in OPERATIONS}
OP_RANK = {op: i for i, (_, op, _) in enumerate(OPERATIONS)}
PHASE_RANK = {p: i for i, p in enumerate(PHASES)}

STATUSES = ("COMPLETE", "INCOMPLETE", "NOT_APPLICABLE")
STEP_FIELDS = ("step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id")
CSV_HEADER = ("case_id", "deletion_status", "steps_json")


def sort_key(step):
    """Phase, then table order of the operation, then system_id, then resource_id.

    resource_id is compared as a plain string (decision Q4: the README says "ascending", and the
    samples never put two resources with the same op and system side by side). Measured: all 32
    sample outputs already satisfy this key.
    """
    return (PHASE_RANK[step["phase"]], OP_RANK[step["operation"]], step["system_id"], step["resource_id"])


def case_sort_key(case_id):
    """Row order of output.csv: numeric by the number in the id (first to last request), which is the
    order of deletion_requests.csv (decision D4). A plain string sort would put the id ending 100 before
    the one ending 99. The number is used here only to order rows (R1 allows case_id for I/O and sorting);
    an id that does not end in digits sorts last, by its text, instead of crashing the run."""
    m = re.search(r"(\d+)$", case_id)
    return (0, int(m.group(1)), case_id) if m else (1, 0, case_id)


def validate_steps(status, steps):
    """Return a list of contract violations for one case (an empty list means valid)."""
    errors = []
    if status not in STATUSES:
        errors.append(f"bad status {status!r}")
    if not isinstance(steps, list):
        return errors + ["steps_json is not a JSON array"]
    if status == "NOT_APPLICABLE" and steps:
        errors.append("NOT_APPLICABLE must have []")
    if status == "COMPLETE" and not steps:
        errors.append("COMPLETE must include evidence-backed verification steps")
    if status == "INCOMPLETE" and not any(isinstance(s, dict) and s.get("phase") == "FINDING" for s in steps):
        errors.append("INCOMPLETE must report at least one finding")
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict) or set(s) != set(STEP_FIELDS):
            errors.append(f"step {i}: fields must be exactly {STEP_FIELDS}")
            continue
        if s["step_no"] != i:
            errors.append(f"step {i}: step_no={s['step_no']!r}, expected {i}")
        op = s["operation"]
        if op not in OP_PHASE:
            errors.append(f"step {i}: unknown operation {op!r}")
            continue
        if s["phase"] != OP_PHASE[op] or s["state"] != OP_STATE[op]:
            errors.append(f"step {i}: {op} must be phase {OP_PHASE[op]} / state {OP_STATE[op]}")
        future = status == "INCOMPLETE" and s["phase"] != "FINDING"
        if future and s["evidence_id"] != "":
            errors.append(f"step {i}: INCOMPLETE {s['phase']} step must have evidence_id ''")
        if not future and not s["evidence_id"]:
            errors.append(f"step {i}: finding/COMPLETE verification must cite evidence")
        if status == "COMPLETE" and s["phase"] != "VERIFICATION":
            errors.append(f"step {i}: COMPLETE may only contain VERIFICATION steps")
    if all(isinstance(s, dict) and s.get("operation") in OP_RANK and s.get("phase") in PHASE_RANK
           for s in steps):
        if [sort_key(s) for s in steps] != sorted(sort_key(s) for s in steps):
            errors.append("steps are not in contract order")
    return errors
