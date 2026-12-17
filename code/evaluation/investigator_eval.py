"""4d out-of-sample look: run the investigator on every evaluation-set case that still has 2+ account
candidates after pruning and tally picks vs abstentions (no gold exists there).
    python code/evaluation/investigator_eval.py"""
import collections, sys
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import data, llm  # noqa: E402
from pipeline import Pipeline  # noqa: E402

def main():
    start = llm.ledger_lines()
    S = data.load_requests(data.DATASET / "sample_deletion_requests.csv")
    E = data.load_requests(data.DATASET / "deletion_requests.csv")
    pipe = Pipeline(vision=True, prune=True, investigate=True)
    pipe.build_claims(S + E)
    tally, nsurv = collections.Counter(), collections.Counter()
    picks = []
    for r in E:
        t = pipe.run(r)
        c = t.candidates.get("account_service")
        if not c or len(c["survivors"]) < 2:
            continue
        k, why = c.get("investigator", (None, "n/a"))
        tally["pick" if k is not None else "abstain"] += 1
        nsurv[len(c["survivors"])] += 1
        if k is not None:
            picks.append((r.case_id, k, len(c["survivors"]), why[:160]))
    print("cases with 2+ candidates:", sum(tally.values()), dict(tally), "by survivors:", dict(sorted(nsurv.items())))
    for p in picks[:25]:
        print("  PICK", p)
    print("usage this run:", llm.usage_summary(purpose="investigator", since_line=start))

main()
