"""Build the evidence index and print the coverage table (Phase 3a command).

    python code/build_index.py                         # coverage table only
    python code/build_index.py --mentions mori.ren@gmail.com user_50

Exits non-zero (with the list of problems) if any file has unparsed units or zero observations.
"""
import argparse
import sys
from pathlib import Path

from evidence import registry
from evidence.common import ParseError
from evidence.index import ObservationIndex

REPO = Path(__file__).resolve().parents[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mentions", nargs="+", metavar="ID", help="list observations mentioning any of these identifiers")
    ap.add_argument("--explained", action="store_true", help="also list why units were deliberately skipped")
    args = ap.parse_args(argv)
    try:
        idx = ObservationIndex.from_dataset(REPO / "dataset")
    except ParseError as e:
        print(f"PARSE ERROR: {e}", file=sys.stderr)
        return 1
    print(registry.coverage_table(idx.reports, idx.pending))
    if args.explained:
        print("\nExplained skips:\n" + registry.explained_summary(idx.reports))
    if args.mentions:
        hits = idx.mentioning(*args.mentions)
        print(f"\n{len(hits)} observation(s) mention {', '.join(args.mentions)}:")
        for o in hits:
            print(f"  {o.source_time or '-':<21} {o.source_id:<12} {o.system_id or '-':<19} {o.resource_id or '-':<18} "
                  f"{o.record_type or '-':<20} {o.state.value:<15} {'CLAIM' if o.is_claim else 'obs  '} {o.line_ref}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
