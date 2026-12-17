"""The shift-handover TXT (evidence_03).

Each bullet is ``- time | system | resource_id | CATEGORY | STATE | subject`` where subject is an
email (sometimes UPPERCASE, T15), a ``user_NN`` reference, or ``no direct identifier``. The
placeholder is dropped by the shared normaliser, so such a line is an observation with no
identifiers, not a parse failure.
"""
import re

from evidence.common import Coverage, FileContext, ParseError
from evidence.schema import Identifiers, Observation, is_placeholder, state_from_label

P = "txt"
BULLET = re.compile(r"^- (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) \| (\w+) \| (\w+) \| ([A-Z_]+) \| ([A-Z_]+) \| (.+)$")
HEADERS = (
    (re.compile(r"^CUSTOMER PLATFORM - SHIFT HANDOVER$"), "title"),
    (re.compile(r"^Snapshot: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"), "snapshot header"),
    (re.compile(r"^Account and downstream checks completed during the shift:$"), "intro sentence"),
)


def parse(ctx: FileContext):
    cov = Coverage(units_label="lines")
    out = []
    for n, line in enumerate(ctx.abs_path.read_text(encoding="utf-8").splitlines(), start=1):
        ref = f"{ctx.path}:{n}"
        cov.units += 1
        if not line.strip():
            cov.skip("blank line")
            continue
        m = BULLET.match(line)
        if m:
            t, system, rid, rtype, label, subject = m.groups()
            ids = Identifiers().add_any(subject)
            if not ids.any() and not is_placeholder(subject):
                cov.fail(ref, f"subject {subject!r} is not an email, hash or user_id")
                continue
            try:
                state = state_from_label(rtype, label)
            except ValueError as e:
                cov.fail(ref, str(e))
                continue
            out.append(Observation(source_id=ctx.file_id, source_kind="file", parser=P, line_ref=ref,
                                   source_time=t, capture_time=ctx.captured_at, system_id=system,
                                   resource_id=rid, record_type=rtype, state=state, raw_state=label,
                                   **ids.kwargs()))
            cov.emit()
            continue
        for rx, why in HEADERS:
            if rx.match(line):
                cov.skip(why)
                break
        else:
            cov.fail(ref, f"unrecognised line: {line[:80]!r}")
    return out, cov
