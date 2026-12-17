"""Submission gate for output.csv (AGENTS.md 6.3-6.6). Exits non-zero on any violation.

    python code/evaluation/validate_output.py [path]      # default: output.csv at the repo root

Checks: header exactly case_id,deletion_status,steps_json; one row per case_id in deletion_requests.csv,
in the same (numeric) order; valid JSON array per row; exactly the 7 step keys; allowed phases,
operations and states, with operation->phase and operation->state consistent; step_no 1..n; phase order
FINDING < REMEDIATION < VERIFICATION; empty evidence_id on INCOMPLETE remediation/verification; an
evidence_id on every finding and on every COMPLETE verification; [] for NOT_APPLICABLE; plus the shared
contract validator (contract.validate_steps), which the scorer uses too.
"""
import csv
import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
REPO = CODE.parent
sys.path.insert(0, str(CODE))
from contract import OP_PHASE, OP_STATE, STATUSES, validate_steps  # noqa: E402

KEYS = {"step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id"}
PHASE_RANK = {"FINDING": 0, "REMEDIATION": 1, "VERIFICATION": 2}


def check(path: Path) -> list[str]:
    errs = []
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = list(reader)
    if header != ["case_id", "deletion_status", "steps_json"]:
        errs.append(f"header is {header}")
    with open(REPO / "dataset" / "deletion_requests.csv", encoding="utf-8", newline="") as f:
        want = [r["case_id"] for r in csv.DictReader(f)]
    got = [r[0] for r in rows]
    if len(rows) != len(want):
        errs.append(f"{len(rows)} data rows, expected {len(want)}")
    if got != want:
        errs.append("case_id order/set differs from deletion_requests.csv")
    if got != sorted(got, key=lambda c: int(c.split("_")[1])):
        errs.append("rows not in numeric case_id order")
    for r in rows:
        if len(r) != 3:
            errs.append(f"{r[:1]}: {len(r)} columns"); continue
        cid, status, raw = r
        if status not in STATUSES:
            errs.append(f"{cid}: status {status!r}")
        try:
            steps = json.loads(raw)
        except json.JSONDecodeError as e:
            errs.append(f"{cid}: invalid JSON ({e})"); continue
        if not isinstance(steps, list):
            errs.append(f"{cid}: steps_json is not an array"); continue
        if status == "NOT_APPLICABLE" and steps != []:
            errs.append(f"{cid}: NOT_APPLICABLE must be []")
        last = -1
        for i, s in enumerate(steps, 1):
            if not isinstance(s, dict) or set(s) != KEYS:
                errs.append(f"{cid}: step {i} keys {sorted(s) if isinstance(s, dict) else type(s)}"); continue
            op = s["operation"]
            if s["step_no"] != i:
                errs.append(f"{cid}: step_no {s['step_no']} at position {i}")
            if op not in OP_PHASE or s["phase"] != OP_PHASE[op] or s["state"] != OP_STATE[op]:
                errs.append(f"{cid}: step {i} {s['phase']}/{op}/{s['state']} not an allowed combination")
                continue
            rank = PHASE_RANK[s["phase"]]
            if rank < last:
                errs.append(f"{cid}: step {i} phase {s['phase']} out of order")
            last = rank
            ev = s["evidence_id"]
            if s["phase"] == "FINDING" and not ev:
                errs.append(f"{cid}: finding step {i} has no evidence_id")
            if status == "INCOMPLETE" and s["phase"] != "FINDING" and ev:
                errs.append(f"{cid}: INCOMPLETE {s['phase']} step {i} must have empty evidence_id")
            if status == "COMPLETE" and (s["phase"] != "VERIFICATION" or not ev):
                errs.append(f"{cid}: COMPLETE step {i} must be an evidence-backed verification")
        errs += [f"{cid}: {e}" for e in validate_steps(status, steps)]
    return sorted(set(errs), key=errs.index)


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "output.csv"
    if not path.is_file():
        print(f"{path} not found: run `python code/main.py` first (it writes output.csv at the repository root)")
        return 2
    errs = check(path)
    with open(path, encoding="utf-8", newline="") as f:
        n = sum(1 for _ in f) - 1
    print(f"{path}: {n} data rows, {len(errs)} violation(s)")
    for e in errs:
        print("  ", e)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
