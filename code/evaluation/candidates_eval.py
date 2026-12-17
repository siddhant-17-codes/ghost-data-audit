"""4c report: for cases with NO evidence-linked account, how many worker-delete candidates survive pruning,
and is the survivor the account the gold answer names?   python code/evaluation/candidates_eval.py
Claims are built from every request in samples + evaluation set (participant-facing data only)."""
import collections, csv, json, sys
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import data  # noqa: E402
from pipeline import Pipeline  # noqa: E402

def main():
    samples = data.load_requests(data.DATASET / "sample_deletion_requests.csv")
    evalset = data.load_requests(data.DATASET / "deletion_requests.csv")
    gold = {r["case_id"]: json.loads(r["steps_json"]) for r in csv.DictReader(open(data.DATASET / "sample_output.csv", encoding="utf-8"))}
    pipe = Pipeline(vision=True, prune=True)
    pipe.build_claims(samples + evalset)
    print(f"claimed accounts: {sum(r.startswith('account_') for r in pipe.claims)}")

    def survey(reqs, label, gold=None):
        hist = collections.Counter(); right = wrong = absent = 0; lines = []
        for r in reqs:
            t = pipe.run(r)
            c = t.candidates.get("account_service")
            if c is None:
                continue                      # evidence-linked account exists, prune not applicable
            n = len(c["survivors"]); hist[n] += 1
            if gold is not None:
                want = {s["resource_id"] for s in gold[r.case_id] if s["system_id"] == "account_service"}
                got = {x[0] for x in c["survivors"]}
                if n == 1:
                    ok = got == want
                    right += ok; wrong += not ok; absent += (not want)
                lines.append(f"  {r.case_id}: survivors={sorted(got)} removed={len(c['removed'])} gold={sorted(want)}"
                             + (f"  {'RIGHT' if (n == 1 and got == want) else 'WRONG' if n == 1 else ''}" if n else ""))
        print(f"\n== {label}: cases with no evidence-linked account: {sum(hist.values())}; survivors histogram {dict(sorted(hist.items()))}")
        if gold is not None:
            print(f"   exactly-one survivor: {hist[1]} -> right {right}, wrong {wrong} (of which gold has no account step: {absent})")
            print("\n".join(lines))
    survey(samples, "samples", gold)
    survey(evalset, "evaluation set (no gold)")

main()
