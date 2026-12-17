"""Evaluator: score a predictions CSV against the 32 labelled samples (dataset/sample_output.csv).

    python code/evaluation/main.py --pred code/evaluation/runs/baseline.csv --run-id r000_trivial
    python code/evaluation/main.py --diff r000_trivial r001_core

Built before the agent (PLAN phase 2) so that every change is measured, not claimed. Metrics:
  * case-level status accuracy (plus a confusion table)
  * step precision / recall / F1, micro-averaged; a step matches on the tuple
    (phase, operation, system_id, resource_id, state, evidence_id) as a multiset (step_no excluded,
    so one missing step doesn't make every later step "wrong")
  * per-field accuracy on aligned positions (gold step i vs predicted step i, where both exist), which
    shows *which* field breaks when the set is right but the order or citation is wrong
  * exact-sequence accuracy: a case counts only if BOTH the deletion_status equals gold AND the parsed
    steps_json array equals gold exactly (order and step_no included). Status is part of the definition
    (decision of 2026-10-25), so exact <= status accuracy always holds and a right sequence under a
    wrong status is not credited.
  * per-case failure list with missing and extra step tuples
  * contract/format violations of the predictions (shared rules in code/contract.py)
  * rule R1 lint: hard-coded case ids (`case_<digits>` literals) anywhere in code/ (DECISIONS.md R1)

Each run writes evaluation/runs/<run_id>.json; --diff compares two runs case by case.
Only the standard library is used, so the evaluator can't share a bug with the pipeline's dependencies.
"""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
REPO = CODE.parent
RUNS = Path(__file__).resolve().parent / "runs"
sys.path.insert(0, str(CODE))
from contract import OP_RANK, STEP_FIELDS, validate_steps  # noqa: E402

MATCH_FIELDS = ("phase", "operation", "system_id", "resource_id", "state", "evidence_id")
R1_PATTERN = re.compile(r"\bcase_\d+\b")


def load_csv(path):
    """Return {case_id: (status, steps, json_error)}. Invalid JSON scores as an empty array."""
    out = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                steps, err = json.loads(row["steps_json"]), None
            except (json.JSONDecodeError, TypeError) as e:
                steps, err = [], f"invalid JSON: {e}"
            out[row["case_id"]] = (row["deletion_status"], steps, err)
    return out


def step_tuple(step):
    return tuple(step.get(k, "") for k in MATCH_FIELDS) if isinstance(step, dict) else ("?",) * 6


def ratio(num, den):
    return round(num / den, 4) if den else None


def r1_lint():
    """Find hard-coded case ids in solution code: every .py under code/ except evaluation/ and tests/, which
    must name cases (they compare against gold and write reports) and are never imported by the predictor."""
    hits = []
    for py in sorted(CODE.rglob("*.py")):
        if {"runs", "evaluation", "tests"} & set(py.relative_to(CODE).parts):
            continue
        for n, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if R1_PATTERN.search(line):
                hits.append(f"{py.relative_to(REPO)}:{n}: {line.strip()[:100]}")
    return hits


def score(pred, gold):
    per_case = {}
    tp = fp = fn = 0
    status_ok = exact = 0
    confusion = collections.Counter()
    field_ok = collections.Counter()
    aligned = 0
    op_gold, op_hit = collections.Counter(), collections.Counter()
    format_errors = []

    for cid in sorted(gold):
        g_status, g_steps, _ = gold[cid]
        p_status, p_steps, p_err = pred.get(cid, ("<missing>", [], "no prediction row"))
        if p_err:
            format_errors.append(f"{cid}: {p_err}")
        elif p_status != "<missing>":
            format_errors += [f"{cid}: {e}" for e in validate_steps(p_status, p_steps)]
        if not isinstance(p_steps, list):
            p_steps = []

        g_c = collections.Counter(step_tuple(s) for s in g_steps)
        p_c = collections.Counter(step_tuple(s) for s in p_steps)
        hit = g_c & p_c
        c_tp, c_fp, c_fn = sum(hit.values()), sum((p_c - g_c).values()), sum((g_c - p_c).values())
        tp, fp, fn = tp + c_tp, fp + c_fp, fn + c_fn
        for t, n in g_c.items():
            op_gold[t[1]] += n
            op_hit[t[1]] += hit.get(t, 0)

        for gs, ps in zip(g_steps, p_steps):
            aligned += 1
            for k in STEP_FIELDS:
                field_ok[k] += isinstance(ps, dict) and ps.get(k) == gs.get(k)

        s_ok = p_status == g_status
        seq_ok = p_steps == g_steps
        status_ok += s_ok
        exact += s_ok and seq_ok
        confusion[(g_status, p_status)] += 1
        c_p = c_tp / (c_tp + c_fp) if c_tp + c_fp else (1.0 if not g_steps else 0.0)
        c_r = c_tp / (c_tp + c_fn) if c_tp + c_fn else 1.0
        per_case[cid] = {
            "gold_status": g_status, "pred_status": p_status, "status_ok": s_ok,
            "exact": s_ok and seq_ok, "tp": c_tp, "fp": c_fp, "fn": c_fn,
            "f1": round(2 * c_p * c_r / (c_p + c_r), 4) if c_p + c_r else 0.0,
            "missing": [list(t) for t in sorted(g_c - p_c, key=lambda t: (OP_RANK.get(t[1], 99), t))],
            "extra": [list(t) for t in sorted(p_c - g_c, key=lambda t: (OP_RANK.get(t[1], 99), t))],
        }

    n = len(gold)
    prec, rec = ratio(tp, tp + fp), ratio(tp, tp + fn)
    f1 = round(2 * prec * rec / (prec + rec), 4) if prec and rec else 0.0
    summary = {
        "cases": n,
        "status_accuracy": ratio(status_ok, n),
        "step_precision": prec, "step_recall": rec, "step_f1": f1,
        "steps_gold": tp + fn, "steps_pred": tp + fp, "steps_matched": tp,
        "exact_sequence_accuracy": ratio(exact, n),
        "mean_case_f1": ratio(sum(c["f1"] for c in per_case.values()), n),
        "aligned_positions": aligned,
        "field_accuracy": {k: ratio(field_ok[k], aligned) for k in STEP_FIELDS},
        "recall_by_operation": {op: ratio(op_hit[op], op_gold[op]) for op in sorted(op_gold, key=OP_RANK.get)},
        "status_confusion": {f"{g}->{p}": c for (g, p), c in sorted(confusion.items())},
        "missing_pred_rows": sum(1 for cid in gold if cid not in pred),
        "extra_pred_rows": sum(1 for cid in pred if cid not in gold),
        "format_errors": len(format_errors),
    }
    return summary, per_case, format_errors


def print_report(run_id, summary, per_case, format_errors, r1_hits, show):
    s = summary
    fmt = lambda v: "n/a" if v is None else f"{v:.4f}"
    print(f"\n=== run {run_id}: {s['cases']} sample cases ===")
    print(f"status accuracy        {fmt(s['status_accuracy'])}")
    print(f"step precision         {fmt(s['step_precision'])}   ({s['steps_matched']}/{s['steps_pred']} predicted)")
    print(f"step recall            {fmt(s['step_recall'])}   ({s['steps_matched']}/{s['steps_gold']} gold)")
    print(f"step F1                {fmt(s['step_f1'])}")
    print(f"exact sequence         {fmt(s['exact_sequence_accuracy'])}")
    print(f"mean case F1           {fmt(s['mean_case_f1'])}")
    print("field accuracy (aligned positions = %d): %s" % (
        s["aligned_positions"], ", ".join(f"{k}={fmt(v)}" for k, v in s["field_accuracy"].items())))
    print("recall by operation:", ", ".join(f"{k}={fmt(v)}" for k, v in s["recall_by_operation"].items()))
    print("status confusion (gold->pred):", s["status_confusion"])
    print(f"format errors {s['format_errors']} | missing rows {s['missing_pred_rows']} | "
          f"extra rows {s['extra_pred_rows']} | R1 hard-coded case ids {len(r1_hits)}")
    for e in format_errors[:10]:
        print("   format:", e)
    for h in r1_hits[:10]:
        print("   R1:", h)
    failing = [c for c, d in per_case.items() if not d["exact"]]
    print(f"\nfailing cases: {len(failing)}/{len(per_case)} (showing {min(show, len(failing))})")
    for cid in failing[:show]:
        d = per_case[cid]
        print(f"  {cid} status {d['pred_status']} vs gold {d['gold_status']}  f1={d['f1']}  "
              f"missing={len(d['missing'])} extra={len(d['extra'])}")
        for t in d["missing"][:6]:
            print("     - missing", " ".join(x or '""' for x in t))
        for t in d["extra"][:6]:
            print("     + extra  ", " ".join(x or '""' for x in t))


def diff_runs(a_id, b_id):
    a = json.loads((RUNS / f"{a_id}.json").read_text(encoding="utf-8"))
    b = json.loads((RUNS / f"{b_id}.json").read_text(encoding="utf-8"))
    print(f"\n=== diff {a_id} -> {b_id} ===")
    for k in ("status_accuracy", "step_precision", "step_recall", "step_f1", "exact_sequence_accuracy",
              "mean_case_f1"):
        va, vb = a["summary"][k], b["summary"][k]
        delta = "" if va is None or vb is None else f"{vb - va:+.4f}"
        print(f"{k:<24} {va!s:>8} -> {vb!s:<8} {delta}")
    better, worse = [], []
    for cid in sorted(set(a["per_case"]) | set(b["per_case"])):
        ca, cb = a["per_case"].get(cid), b["per_case"].get(cid)
        if not ca or not cb:
            continue
        ka = (ca["status_ok"], ca["exact"], ca["f1"])
        kb = (cb["status_ok"], cb["exact"], cb["f1"])
        if kb > ka:
            better.append((cid, ka, kb))
        elif kb < ka:
            worse.append((cid, ka, kb))
    print(f"\nbetter: {len(better)}")
    for cid, ka, kb in better:
        print(f"  {cid}  (status_ok, exact, f1) {ka} -> {kb}")
    print(f"worse: {len(worse)}")
    for cid, ka, kb in worse:
        print(f"  {cid}  (status_ok, exact, f1) {ka} -> {kb}")
    return 1 if worse else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score predictions against dataset/sample_output.csv")
    ap.add_argument("--pred", help="predictions CSV, relative to the repo root")
    ap.add_argument("--gold", default="dataset/sample_output.csv")
    ap.add_argument("--run-id", help="name of the run file (default: timestamp)")
    ap.add_argument("--note", default="", help="what changed in this run (stored in the run file)")
    ap.add_argument("--show", type=int, default=10, help="failing cases to print")
    ap.add_argument("--diff", nargs=2, metavar=("RUN_A", "RUN_B"), help="compare two saved runs")
    args = ap.parse_args(argv)

    if args.diff:
        return diff_runs(*args.diff)
    if not args.pred:
        ap.error("--pred is required unless --diff is used")

    pred_path, gold_path = (REPO / args.pred).resolve(), (REPO / args.gold).resolve()
    gold, pred = load_csv(gold_path), load_csv(pred_path)
    summary, per_case, format_errors = score(pred, gold)
    r1_hits = r1_lint()
    summary["r1_hardcoded_case_ids"] = len(r1_hits)

    run_id = args.run_id or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    RUNS.mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": run_id,
        "scored_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "pred": str(pred_path.relative_to(REPO)) if pred_path.is_relative_to(REPO) else str(pred_path),
        "pred_sha256": hashlib.sha256(pred_path.read_bytes()).hexdigest(),
        "gold": str(gold_path.relative_to(REPO)),
        "note": args.note,
        "summary": summary,
        "format_errors": format_errors,
        "r1_hits": r1_hits,
        "per_case": per_case,
    }
    out = RUNS / f"{run_id}.json"
    out.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    print_report(run_id, summary, per_case, format_errors, r1_hits, args.show)
    print(f"\nrun file: {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
