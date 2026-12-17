"""Maps every manifest file to a parser, runs them all, and refuses to continue on anything it
cannot explain (D3: "parsers fail loudly").

The run stops with ``ParseError`` when:
  * a file has an extension no parser handles,
  * a file's path is missing on disk or its manifest row is malformed,
  * a parser reports any unparsed unit,
  * a file yields zero observations (a parser that "succeeded" on nothing is a bug, not a result;
    empty tables/collections are emitted as COLLECTION_EMPTY observations for exactly this reason).

PNG/PDF files are *registered* as ``PendingExtraction`` and produce no observations unless `build(vision=True)`
runs the cached multimodal pass (Phase 4b). Keeping them in the table makes the gap visible.
"""
import csv
import hashlib
from dataclasses import dataclass
from pathlib import Path

from evidence import parse_activity, parse_json, parse_logs, parse_sql, parse_text, parse_vision
from evidence.common import Coverage, FileContext, ParseError

PARSERS = {".json": parse_json.parse, ".sql": parse_sql.parse, ".log": parse_logs.parse, ".txt": parse_text.parse}
PENDING_EXT = {".png": "image", ".pdf": "pdf"}


@dataclass(frozen=True)
class PendingExtraction:
    file_id: str
    path: str
    kind: str
    sha256: str          # cache key for the later LLM extraction
    captured_at: str


@dataclass
class FileReport:
    source_id: str
    path: str
    parser: str
    coverage: Coverage


def load_manifest(dataset: Path):
    with open(dataset / "evidence_files.csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ParseError("evidence_files.csv is empty")
    return rows


def build(dataset: Path, vision: bool = False):
    """Parse everything. Returns (observations, reports, pending). Raises ParseError on any gap.
    With `vision`, PNG/PDF files are read by the cached vision extractor (parse_vision.py) and their
    observations are added; a file it cannot read stays in `pending` (visible, never guessed)."""
    observations, reports, pending, problems = [], [], [], []
    for row in sorted(load_manifest(dataset), key=lambda r: int(r["file_id"].split("_")[1])):
        path = dataset / row["file_path"]
        ext = path.suffix.lower()
        if not path.is_file():
            raise ParseError(f"{row['file_id']}: file not found: {row['file_path']}")
        if ext in PENDING_EXT:
            pe = PendingExtraction(row["file_id"], row["file_path"], PENDING_EXT[ext],
                                   hashlib.sha256(path.read_bytes()).hexdigest(), row["captured_at"])
            ex = parse_vision.extract(pe.file_id, path, pe.sha256) if vision else None
            if ex is None:
                pending.append(pe)
            else:
                ctx = FileContext(row["file_id"], row["file_path"], path, row["captured_at"], row["origin"])
                observations.extend(parse_vision.to_observations(ctx, ex))
            continue
        if ext not in PARSERS:
            raise ParseError(f"{row['file_id']}: no parser for extension {ext!r} ({row['file_path']})")
        ctx = FileContext(row["file_id"], row["file_path"], path, row["captured_at"], row["origin"])
        obs, cov = PARSERS[ext](ctx)
        reports.append(FileReport(ctx.file_id, ctx.path, ext[1:], cov))
        observations.extend(obs)
        problems += _check(ctx.file_id, ctx.path, cov)

    for name, fn, label in (("system_activity.csv", parse_activity.parse_activity, "activity"),
                            ("user_audit_log.csv", parse_activity.parse_audit_log, "audit")):
        obs, cov = fn(dataset / name)
        reports.append(FileReport(label, name, "csv", cov))
        observations.extend(obs)
        problems += _check(label, name, cov)

    if problems:
        raise ParseError(f"{len(problems)} problem(s):\n  " + "\n  ".join(problems[:40]))
    return observations, reports, pending


def _check(source_id, path, cov: Coverage):
    problems = [f"{ref}: {why}" for ref, why in cov.unparsed]
    if cov.observations == 0:
        problems.append(f"{source_id} ({path}): zero observations")
    return problems


def coverage_table(reports, pending) -> str:
    """Per-file table: units read, observations emitted, explained skips, unparsed."""
    head = f"{'source':<10} {'parser':<6} {'unit':<8} {'read':>5} {'obs':>5} {'explained':>9} {'unparsed':>8}  path"
    lines = [head, "-" * len(head)]
    for r in reports:
        c = r.coverage
        lines.append(f"{r.source_id:<10} {r.parser:<6} {c.units_label:<8} {c.units:>5} {c.observations:>5} "
                     f"{sum(c.explained.values()):>9} {len(c.unparsed):>8}  {r.path}")
    for p in pending:
        lines.append(f"{p.file_id:<10} {p.kind:<6} {'-':<8} {'-':>5} {'-':>5} {'-':>9} {'-':>8}  "
                     f"{p.path}  [pending LLM extraction]")
    tot = lambda f: sum(f(r.coverage) for r in reports)
    lines.append("-" * len(head))
    lines.append(f"{'TOTAL':<10} {'':<6} {'':<8} {tot(lambda c: c.units):>5} {tot(lambda c: c.observations):>5} "
                 f"{tot(lambda c: sum(c.explained.values())):>9} {tot(lambda c: len(c.unparsed)):>8}  "
                 f"({len(reports)} parsed sources, {len(pending)} pending)")
    return "\n".join(lines)


def explained_summary(reports) -> str:
    from collections import Counter
    total = Counter()
    for r in reports:
        total.update(r.coverage.explained)
    return "\n".join(f"  {n:>5}  {why}" for why, n in total.most_common())
