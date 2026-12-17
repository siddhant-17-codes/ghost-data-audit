"""Scores the intent gate: custom cases (known expected) + sample requests (all deletions in gold) and
reports the split on the 518 eval requests (no gold there; the count is a sanity check, not a score).
    python code/evaluation/intent_eval.py
"""
import csv, sys
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import intent, llm  # noqa: E402

REPO = CODE.parent
rd = lambda p: list(csv.DictReader(open(p, encoding="utf-8", newline="")))

def main():
    start = llm.ledger_lines()
    custom = rd(CODE / "evaluation" / "custom_cases.csv")
    sample = rd(REPO / "dataset" / "sample_deletion_requests.csv")
    gold = {r["case_id"]: r["deletion_status"] for r in rd(REPO / "dataset" / "sample_output.csv")}
    evalset = rd(REPO / "dataset" / "deletion_requests.csv")
    res = intent.classify([(r["case_id"], r["request_text"]) for r in custom + sample + evalset])
    ok = 0
    for r in custom:
        i = res[r["case_id"]]
        want = r["expected_status"] == "DELETION"
        ok += i.authorizes_deletion == want
        print(f"{r['case_id']}: want={want} got={i.authorizes_deletion} [{i.source}] {i.reason}")
    print(f"custom correct {ok}/{len(custom)}")
    wrong = [r["case_id"] for r in sample if res[r["case_id"]].authorizes_deletion == (gold[r["case_id"]] == "NOT_APPLICABLE")]
    print(f"samples: gold NOT_APPLICABLE={sum(v == 'NOT_APPLICABLE' for v in gold.values())}, mismatches={wrong}")
    na = [r["case_id"] for r in evalset if not res[r["case_id"]].authorizes_deletion]
    print(f"eval set: {len(evalset)} requests, {len(set(r['request_text'] for r in evalset))} distinct texts, NOT_APPLICABLE predicted={len(na)}, failsafe={sum(res[r['case_id']].source == 'failsafe' for r in evalset)}")
    for cid in na[:8]:
        print("  NA", cid, res[cid].reason)
    print("usage this run:", llm.usage_summary(since_line=start))

main()
