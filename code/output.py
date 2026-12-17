"""Serialize predictions to the submission CSV and check the file-level contract before writing.

Why a separate validator: AGENTS.md §6.7 requires "exactly one valid row per case"; a malformed
row costs the whole case, so the run refuses to finish silently with one.
"""
import csv
import json

from contract import CSV_HEADER, case_sort_key, validate_steps


def dumps_steps(steps):
    """Deterministic, compact JSON (key order fixed by STEP_FIELDS, no whitespace)."""
    return json.dumps(steps, ensure_ascii=False, separators=(",", ":"))


def write_predictions(path, rows, expected_case_ids):
    """rows: list of (case_id, status, steps). Validates, sorts by numeric case_id (D4), writes UTF-8 CSV.

    Returns a list of problems; raises ValueError if the row set doesn't match the input cases,
    because a missing or extra row can't be fixed downstream.
    """
    by_id = {}
    for case_id, status, steps in rows:
        if case_id in by_id:
            raise ValueError(f"duplicate prediction for {case_id}")
        by_id[case_id] = (status, steps)
    missing = set(expected_case_ids) - set(by_id)
    extra = set(by_id) - set(expected_case_ids)
    if missing or extra:
        raise ValueError(f"row set mismatch: missing={sorted(missing)[:5]} extra={sorted(extra)[:5]}")

    problems = []
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_HEADER)
        for case_id in sorted(by_id, key=case_sort_key):  # D4: numeric, as in deletion_requests.csv
            status, steps = by_id[case_id]
            for err in validate_steps(status, steps):
                problems.append(f"{case_id}: {err}")
            w.writerow((case_id, status, dumps_steps(steps)))
    return problems
