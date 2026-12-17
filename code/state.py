"""State of each linked resource at audit_at, and the evidence that may be cited for it.

WHY these rules (DECISIONS D3, D6; AGENTS.md 6.2, 6.5, 6.6):
  * **One clock: evidence that existed at audit_at.** An observation decides state only if its line/record
    time AND its file's manifest captured_at are <= audit_at (AGENTS.md 6.2: "evidence created later must
    not change the answer"), so everything that decides state is also citable.
    Phase 5 change (CHANGES row 5): the earlier "two clocks" rule let a log line timed minutes before
    audit_at but exported days later decide state. In 5 eval cases that line said PRESENT while the last
    evidence captured before audit_at said REDACTED/absent, which produced INCOMPLETE cases whose finding
    could not be cited (a format violation). Samples: identical under both rules.
  * **Latest observation wins, per copy.** Primary, each replica and "no copy" (logs, bundles) are
    separate copies. Replica drift (T3) means a replica can still hold a record the primary dropped, so
    the resource's state is the *least treated* state across copies (PRESENT beats ABSENT, ENABLED beats
    DISABLED ...): one surviving copy is a surviving copy.
  * **Backups and data flows are live unless shown otherwise.** A BACKUP_ARCHIVE / DATA_FLOW that citable
    evidence shows to exist, with no observation of a blocked restore / disabled sync, is RESTORE_ALLOWED /
    ENABLED, citing the existence evidence. COMPLETE needs proof that no restore or sync path remains (6.5),
    and an unshown setting is not proof. This is the one exception to "unknown is not a violation": it applies
    only when the record itself is evidenced (e.g. a screenshot without a restore column).
  * **Claims never set state alone.** Activity `reported_result` is kept on the result for debugging
    only. A resource with only claims is UNKNOWN (T4: "SUCCESS" deletes that are still readable, "FAILED"
    deletes that are gone).
  * **Absence proof (D6).** If a resource has no usable observation, ABSENT may still be proven by a
    full snapshot of that system: a snapshot or table with known scope, taken at/before audit_at (and
    citable), taken after the request (a deletion cannot predate it), in which neither the resource id
    nor any identifier of the subject appears. The latest such file is cited. This is what makes
    "account_001 is gone" provable from a snapshot of the account system that never mentions the person.
    Limits (stated, not hidden): it is only used when no direct observation exists, so it never overrides
    an observation; and "full snapshot" is taken from the parser's `snapshot_time` flag (SQL tables and
    bundle snapshots), not guessed per file.
"""
from dataclasses import dataclass, field
from typing import Optional

from evidence.index import ObservationIndex
from evidence.schema import Observation, ObservedState
from identity import Subject
from linking import LinkedResource

S = ObservedState
# States that mean "something still exists / still runs / can still come back". Across copies these
# outrank every treated state, because a single surviving copy defeats the deletion.
EXPOSED = (S.PRESENT, S.ENABLED, S.RESTORE_ALLOWED)
TREATED = (S.ABSENT, S.REDACTED, S.ANONYMIZED, S.DISABLED, S.RESTORE_BLOCKED)


@dataclass
class ResourceState:
    system_id: str
    resource_id: str
    record_type: Optional[str]
    state: ObservedState = S.UNKNOWN
    basis: str = "none"                       # "observation" | "absence_proof" | "none"
    per_copy: dict = field(default_factory=dict)   # db_copy -> winning Observation
    proof: Optional["AbsenceProof"] = None
    cite: Optional[str] = None                # file_id that may be cited for this state, else None
    cite_obs: Optional[Observation] = None
    claims: list = field(default_factory=list)


@dataclass(frozen=True)
class AbsenceProof:
    source_id: str
    system_id: str
    snapshot_time: str
    capture_time: str


def _order(o: Observation):
    return (o.source_time or "", o.capture_time or "", o.source_id, o.line_ref)


def _aggregate(winners: list) -> ObservedState:
    states = [w.state for w in winners]
    for s in EXPOSED:                      # PRESENT first: for retained categories PRESENT is the wanted state anyway
        if s in states:
            return s
    # nothing exposed: prefer the most recent treated state
    return max(winners, key=_order).state if winners else S.UNKNOWN


def resource_state(lr: LinkedResource, index: ObservationIndex, subject: Subject,
                   requested_at: str, audit_at: str) -> ResourceState:
    """State from evidence that existed at audit_at (capture_time <= audit_at), see the module docstring."""
    existed = [o for o in lr.observations if o.capture_time is None or o.capture_time <= audit_at]
    return _state_from(lr, existed, index, subject, requested_at, audit_at)


def _state_from(lr, observations, index, subject, requested_at, audit_at) -> ResourceState:
    rs = ResourceState(lr.system_id, lr.resource_id, lr.record_type, claims=list(lr.claims))
    by_copy: dict[str, list] = {}
    for o in observations:
        if o.state is not S.UNKNOWN:
            by_copy.setdefault(o.db_copy, []).append(o)
    if by_copy:
        rs.per_copy = {c: max(obs, key=_order) for c, obs in by_copy.items()}
        rs.state = _aggregate(list(rs.per_copy.values()))
        rs.basis = "observation"
        agree = [o for o in observations if o.state is rs.state and o.capture_time and o.capture_time <= audit_at]
        if agree:
            rs.cite_obs = max(agree, key=lambda o: (o.capture_time, o.source_time or "", o.source_id))
            rs.cite = rs.cite_obs.source_id
        return rs

    # A backup / data flow that evidence shows to exist, with no evidence of being blocked / disabled, is
    # treated as live (Phase 5): COMPLETE needs proof that no restore or sync path remains (AGENTS.md 6.5),
    # and an unshown setting is not that proof. The existence observation is the citation.
    live = {"BACKUP_ARCHIVE": S.RESTORE_ALLOWED, "DATA_FLOW": S.ENABLED}.get(lr.record_type)
    seen = [o for o in observations if o.source_kind == "file" and o.capture_time and o.capture_time <= audit_at]
    if live and seen:
        rs.state, rs.basis = live, "exists_without_block_proof"
        rs.cite_obs = max(seen, key=lambda o: (o.capture_time, o.source_time or "", o.source_id))
        rs.cite = rs.cite_obs.source_id
        return rs

    proof = absence_proof(index, subject, lr, requested_at, audit_at)
    if proof:
        rs.state, rs.basis, rs.proof, rs.cite = S.ABSENT, "absence_proof", proof, proof.source_id
    return rs


def absence_proof(index: ObservationIndex, subject: Subject, lr: LinkedResource,
                  requested_at: str, audit_at: str) -> Optional[AbsenceProof]:
    """D6. Latest full snapshot of lr.system_id that is citable at audit_at, post-dates the request and
    mentions neither the resource id nor any subject identifier."""
    keys = subject.link_keys()
    best = None
    for u in index.snapshot_units(lr.system_id):
        if (lr.resource_id in u["resources"] or (u["keys"] & keys) or u["snapshot_time"] > audit_at
                or u["snapshot_time"] < requested_at or u["capture_time"] > audit_at):
            continue
        cand = AbsenceProof(u["source_id"], lr.system_id, u["snapshot_time"], u["capture_time"])
        if best is None or (cand.snapshot_time, cand.capture_time, cand.source_id) > (
                best.snapshot_time, best.capture_time, best.source_id):
            best = cand
    return best
