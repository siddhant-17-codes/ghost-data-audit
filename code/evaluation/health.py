"""Eval-set health check, run with every experiment (Siddhant, 2026-10-25).

The 32 labelled samples cannot see how the pipeline behaves on the 518 unlabelled cases, so this runs the
whole evaluation set and reports the things that must never be silently wrong, using no labels:

  * status counts (a collapse into one status is a red flag),
  * COMPLETE with zero steps and INCOMPLETE with zero findings (both are contract violations),
  * steps whose resource was linked ONLY by L4 (the weakest tier; this is the exposure of experiment #1),
  * resources with an unknown state, unresolved identities, ambiguous identities,
  * format errors from the shared validator.

    python code/evaluation/health.py --run-id r003_l4_gapfill --l4
Writes evaluation/runs/<run_id>.health.json. Imports the pipeline (unlike the scorer) because it has to
run it on the full set.
"""
import argparse
import collections
import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

import data  # noqa: E402
from contract import validate_steps  # noqa: E402
from pipeline import Pipeline  # noqa: E402


def health(l4: bool = False, vision: bool = False, prune: bool = False, investigate: bool = False, anon_unique: bool = False) -> dict:
    pipe = Pipeline(l4=l4, vision=vision, prune=prune, investigate=investigate, anon_unique=anon_unique)
    reqs = data.load_requests(data.DATASET / "deletion_requests.csv")
    if prune:
        pipe.build_claims(reqs + data.load_requests(data.DATASET / 'sample_deletion_requests.csv'))
    pipe.classify_intent(reqs)      # cached after the first run: zero tokens
    status = collections.Counter()
    out = collections.defaultdict(list)
    l4_steps = l4_cases = 0
    tier_counts = collections.Counter()
    for r in reqs:
        t = pipe.run(r)
        steps = t.plan.steps
        status[t.plan.status] += 1
        if t.plan.status == "COMPLETE" and not steps:
            out["complete_zero_steps"].append(r.case_id)
        if t.plan.status == "INCOMPLETE" and not any(s["phase"] == "FINDING" for s in steps):
            out["incomplete_zero_findings"].append(r.case_id)
        if not t.subject.user_ids:
            out["unresolved_identity"].append(r.case_id)
        if t.subject.ambiguous:
            out["ambiguous_identity"].append(r.case_id)
        for e in validate_steps(t.plan.status, steps):
            out["format_errors"].append(f"{r.case_id}: {e}")
        l4_here = 0
        for s in steps:
            lr = t.links.get((s["system_id"], s["resource_id"]))
            if lr is not None:
                tier_counts[lr.tier] += 1
                if lr.tier == "L4":
                    l4_steps += 1
                    l4_here += 1
        l4_cases += bool(l4_here)
        out["unknown_state_resources"] += [f"{r.case_id}:{rs.resource_id}" for rs in t.states if rs.state.value == "unknown"]
    return {"cases": len(reqs), "status_counts": dict(status), "steps_by_link_tier": dict(tier_counts),
            "steps_from_L4_only": l4_steps, "cases_with_L4_steps": l4_cases,
            "complete_with_zero_steps": len(out["complete_zero_steps"]),
            "incomplete_with_zero_findings": len(out["incomplete_zero_findings"]),
            "unresolved_identity": len(out["unresolved_identity"]), "ambiguous_identity": len(out["ambiguous_identity"]),
            "unknown_state_resources": len(out["unknown_state_resources"]),
            "format_errors": len(out["format_errors"]), "format_error_examples": out["format_errors"][:8],
            "complete_zero_step_cases": out["complete_zero_steps"][:15]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--investigate", action="store_true", help="4d investigator")
    ap.add_argument("--no-prune", action="store_true", help="ablation: skip the 4c account pruning")
    ap.add_argument("--no-vision", action="store_true", help="ablation: skip image/PDF extraction")
    ap.add_argument("--no-anon-unique", action="store_true", help="ablation: skip the r005 analytics verification")
    ap.add_argument("--l4", action="store_true", help="enable the L4 gap-filler (off by default since r003)")
    args = ap.parse_args(argv)
    h = health(l4=args.l4, vision=not args.no_vision, prune=not args.no_prune, investigate=args.investigate, anon_unique=not args.no_anon_unique)
    path = CODE / "evaluation" / "runs" / f"{args.run_id}.health.json"
    path.write_text(json.dumps(h, indent=1), encoding="utf-8", newline="\n")
    print(f"=== eval-set health ({args.run_id}): {h['cases']} cases ===")
    for k in ("status_counts", "steps_by_link_tier", "steps_from_L4_only", "cases_with_L4_steps", "complete_with_zero_steps",
              "incomplete_with_zero_findings", "unresolved_identity", "ambiguous_identity", "unknown_state_resources",
              "format_errors"):
        print(f"  {k:<30} {h[k]}")
    for e in h["format_error_examples"][:3]:
        print("   e.g.", e)


if __name__ == "__main__":
    main()
