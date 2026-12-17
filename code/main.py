"""CLI entry point for the Ghost Data Still Exists deletion-audit agent.

    python code/main.py                                    # all 518 cases -> output.csv at repo root
    python code/main.py --input dataset/sample_deletion_requests.csv --output code/evaluation/runs/x.csv
    python code/main.py --cases <case_id>,<case_id> --no-llm

Architecture (DECISIONS.md D1): a deterministic core (evidence index -> identity -> linking ->
state at audit_at -> policy -> planner) with LLM calls only for intent, image/PDF extraction and a
bounded investigator. Paths resolve from the repository root, so the CLI works from any cwd and
from a fresh clone (AGENTS.md §6.7).

Predictors: `trivial` is the evaluator's floor (every case INCOMPLETE, no steps); `pipeline` is the agent.

Shipped defaults (each measured on the 32 samples before it was switched on): LLM intent gate, cached vision
transcriptions of the 15 images/PDFs, deterministic account pruning, and the r005 sole-unique analytics
verification (`--no-anon-unique` is its ablation). Off by default because they were measured
and reverted: `--l4` (nearest-in-time account link: F1 0.9106 -> 0.8822) and `--investigate` (abstained on every
case it saw). `--no-llm` runs rules only: every request counts as a deletion and images/PDFs add no evidence.
`--no-cache <namespaces>` re-asks the model instead of reading the cache (the submitted output was made with
`--no-cache intent`; vision comes from the reviewed cache because a fresh read is not reproducible, see llm.py).
"""
import argparse
import csv
import datetime
import sys
from pathlib import Path

from output import write_predictions

REPO = Path(__file__).resolve().parents[1]


def predict_trivial(request):
    """Floor predictor: claims nothing. Measures what an empty answer scores."""
    return "INCOMPLETE", []


def predict_pipeline(request, _cache={}, l4=False, requests=None, vision=True, prune=True, investigate=False, anon_unique=True):
    """Build the evidence index once per process, then answer each request from it. `requests` (all rows
    of this run) switches the LLM intent gate on; None = --no-llm."""
    import data
    from pipeline import Pipeline
    if "p" not in _cache:
        _cache["p"] = Pipeline(l4=l4, vision=requests is not None and vision, prune=prune, investigate=investigate,
                                anon_unique=anon_unique)
        if prune:       # claims come from every participant-facing request, samples + evaluation set
            import csv as _csv
            allreq = [data.Request(**{k: r[k] for k in data.Request.__dataclass_fields__})
                      for f in ("sample_deletion_requests.csv", "deletion_requests.csv")
                      for r in _csv.DictReader(open(data.DATASET / f, encoding="utf-8", newline=""))]
            _cache["p"].build_claims(allreq)
        if requests is not None:
            _cache["p"].classify_intent([data.Request(**{k: r[k] for k in data.Request.__dataclass_fields__}) for r in requests])
    return _cache["p"].predict(data.Request(**{k: request[k] for k in data.Request.__dataclass_fields__}))


PREDICTORS = {"trivial": predict_trivial, "pipeline": predict_pipeline}


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Ghost Data Still Exists deletion-audit agent")
    ap.add_argument("--input", default="dataset/deletion_requests.csv",
                    help="requests CSV, relative to the repo root")
    ap.add_argument("--output", default="output.csv", help="predictions CSV, relative to the repo root")
    ap.add_argument("--limit", type=int, help="process only the first N requests (after --cases)")
    ap.add_argument("--cases", help="comma-separated case_ids to process")
    ap.add_argument("--no-llm", action="store_true", help="rules-only fallbacks, no model calls")
    ap.add_argument("--no-prune", action="store_true", help="ablation: skip the 4c account pruning (shipped on by default, CHANGES row 4c)")
    ap.add_argument("--no-cache", default="", help="comma list of LLM cache namespaces to bypass (intent,vision,investigator or all)")
    ap.add_argument("--investigate", action="store_true", help="4d: bounded investigator for 2+ account candidates")
    ap.add_argument("--no-vision", action="store_true", help="skip image/PDF extraction (ablation)")
    ap.add_argument("--no-anon-unique", action="store_true",
                    help="ablation: skip the r005 sole-unique analytics verification (shipped on by default, CHANGES row 6)")
    ap.add_argument("--l4", action="store_true",
                    help="enable the workflow-time gap-filler (experiment #1, r003: REVERTED, off by default)")
    ap.add_argument("--run-id", default=None, help="label for logs, caches and the usage ledger")
    ap.add_argument("--predictor", choices=sorted(PREDICTORS), default="pipeline",
                    help="trivial = evaluator floor; pipeline = the deterministic core")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    run_id = args.run_id or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    import llm
    llm.RUN_ID, llm.BYPASS_CACHE = run_id, {x.strip() for x in args.no_cache.split(',') if x.strip()}
    in_path = (REPO / args.input).resolve()
    out_path = (REPO / args.output).resolve()

    with open(in_path, encoding="utf-8", newline="") as f:
        requests = list(csv.DictReader(f))
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",") if c.strip()}
        unknown = wanted - {r["case_id"] for r in requests}
        if unknown:
            sys.exit(f"unknown case ids: {sorted(unknown)}")
        requests = [r for r in requests if r["case_id"] in wanted]
    if args.limit is not None:
        requests = requests[: args.limit]

    predict = PREDICTORS[args.predictor]
    if args.predictor == "pipeline":
        predict = lambda r: predict_pipeline(r, l4=args.l4, requests=None if args.no_llm else requests, vision=not args.no_vision, prune=not args.no_prune, investigate=args.investigate, anon_unique=not args.no_anon_unique)
    rows = [(r["case_id"], *predict(r)) for r in requests]
    problems = write_predictions(out_path, rows, [r["case_id"] for r in requests])

    print(f"run_id={run_id} predictor={args.predictor} cases={len(rows)} -> {out_path}")
    print(f"llm usage this run: {llm.usage_summary(run_id=run_id)}")
    if problems:
        print(f"FORMAT PROBLEMS ({len(problems)}):")
        for p in problems[:20]:
            print("  ", p)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
