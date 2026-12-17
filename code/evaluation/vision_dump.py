"""Run (cached) vision extraction on the 15 pending files and print what the model transcribed, plus the
Observations that code derives from it. For human review of 4b.   python code/evaluation/vision_dump.py"""
import sys
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import data, llm  # noqa: E402
from evidence import registry, parse_vision  # noqa: E402
from evidence.common import FileContext  # noqa: E402

def main():
    start = llm.ledger_lines()
    _, _, pending = registry.build(data.DATASET)
    flags = 0
    for p in pending:
        path = data.DATASET / p.path
        ex = parse_vision.extract(p.file_id, path, p.sha256)
        print(f"\n=== {p.file_id}  {p.path}  (captured {p.captured_at})")
        if ex is None:
            print("   EXTRACTION FAILED"); flags += 1; continue
        ctx = FileContext(p.file_id, p.path, path, p.captured_at, "")
        obs = parse_vision.to_observations(ctx, ex)
        for r in ex.records:
            low = r.confidence != "high"
            flags += low
            print(f"  {'!! ' if low else '   '}{r.resource_id!s:<18} {r.record_type:<18} {r.shown_status:<14} ref_only={r.reference_only!s:<5} "
                  f"conf={r.confidence:<6} emails={r.emails} phones={r.phones} users={r.user_ids} names={r.names} hashes={[h[:8] for h in r.email_hashes]}"
                  + (f"\n        note: {r.note}" if r.note else ""))
        print(f"   -> {len(obs)} observation(s): " + ", ".join(f"{o.resource_id}/{o.record_type}/{o.state.value}" for o in obs))
    print(f"\nflagged (non-high confidence or failed): {flags}")
    print("usage this run:", llm.usage_summary(since_line=start))
main()
