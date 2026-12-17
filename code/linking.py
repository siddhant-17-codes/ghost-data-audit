"""Subject -> resources: which records in the evidence belong to this person.

WHY tiers and not one fuzzy matcher (DECISIONS D3): every link records *how* it was made, so a wrong
step can be traced to a line, and a weaker tier can never override a stronger one. Exact identifier
matching is also the decoy defence (`g.silva76.jr@` is not `g.silva76@`).

Tiers implemented in this version:
  L1  direct       an observation holds one of the subject's identifiers (email, hash, phone,
                   user_id) next to the resource id.
  L2  trace join   the identifier came from the `*_started` line of the same trace_id (the parser
                   marks these with `fields.joined_from`). Strictly the same strength as L1 for the
                   resource it joins, but kept separate because it is inferred, not co-located.
  L3  catalog      (a) a LINK_RESOURCE_IDENTITY activity row naming the subject's email/user_id and a
                   resource id; (b) a linked search document's `source_resource_id` (the account the
                   document was indexed from). Both are weaker than an observation: an L3 link is
                   dropped when an observation of that resource names a *different* person (Q7: the
                   screenshot is the record, the catalog row is a claim).

  L4c pruned worker candidate (Phase 4c, `account_candidates`): the one account left after pruning.
  L4  workflow time  gap-filler only, see `_gapfill_l4` (experiment #1; off by default so r002 stays reproducible).

A link yields a *resource*, not a verdict. All non-claim observations of the resource then feed
`state.py`, including ones that carry no identifier at all (a 404 lookup, a nulled replica row).
Time: a resource is linked only through observations whose own time is <= audit_at (Q2), so later
evidence cannot change the answer (AGENTS.md 6.2).
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone

from evidence.index import ObservationIndex
from evidence.schema import Observation
from identity import Subject

SYSTEM_BY_PREFIX = {  # resource-id prefix -> system (1:1 in every sample, PROBLEM_ANALYSIS section 2)
    "account": "account_service", "search": "search_service", "support": "support_platform",
    "analytics": "analytics_platform", "export": "export_service", "backup": "backup_service",
    "data_flow": "integration_service", "audit_record": "security_service", "tombstone": "identity_service",
    "legal_hold": "legal_service", "marketing": "analytics_platform",
}
PREFIX_RECORD_TYPE = {  # fallback category for a resource with no observation of its own (Q8: content first)
    "account": "USER_PROFILE", "search": "SEARCH_INDEX_ENTRY", "support": "SUPPORT_MESSAGE",
    "analytics": "ANALYTICS_PROFILE", "export": "USER_EXPORT", "backup": "BACKUP_ARCHIVE",
    "data_flow": "DATA_FLOW", "audit_record": "SECURITY_AUDIT_LOG", "tombstone": "ACCOUNT_TOMBSTONE",
    "legal_hold": "LEGAL_HOLD_RECORD", "marketing": "MARKETING_PROFILE",
}
TIER_ORDER = {"L1": 0, "L2": 1, "L3": 2, "L4": 3}

# L4 gap-filler: system -> the deletion-worker event that carries out the policy for that system's
# default record. Siddhant's scope for experiment #1: account_service and analytics_platform only.
L4_SYSTEMS = {"account_service": "DELETE_RECORD", "analytics_platform": "ANONYMIZE_RECORD"}


@dataclass
class LinkedResource:
    system_id: str
    resource_id: str
    tier: str                                   # strongest tier that linked it
    via: list = field(default_factory=list)     # human-readable reasons, strongest first
    observations: list = field(default_factory=list)   # all usable non-claim observations of this resource
    claims: list = field(default_factory=list)         # activity claims about it (never used for state)

    @property
    def record_type(self):
        """Most frequent record_type among its observations (they agree in practice); with none, the
        resource-id prefix decides (a catalog-linked account with no observation is still an account)."""
        counts = {}
        for o in self.observations:
            if o.record_type:
                counts[o.record_type] = counts.get(o.record_type, 0) + 1
        if counts:
            return max(counts, key=lambda t: (counts[t], t))
        return PREFIX_RECORD_TYPE.get(self.resource_id.rsplit("_", 1)[0])


def system_for(resource_id: str):
    prefix = resource_id.rsplit("_", 1)[0]
    return SYSTEM_BY_PREFIX.get(prefix)


def link_resources(index: ObservationIndex, subject: Subject, audit_at: str,
                   requested_at: str = None, reported_at: str = None, l4=False,
                   claims: dict = None, candidates_out: dict = None, reported_status: str = None, chooser=None) -> dict:
    """(system_id, resource_id) -> LinkedResource for one case. `l4` enables the workflow-time
    gap-filler: True for every L4 system, or a collection of system ids (needs requested_at and reported_at)."""
    keys = subject.link_keys()
    found: dict[tuple, LinkedResource] = {}

    def add(system, rid, tier, why):
        lr = found.setdefault((system, rid), LinkedResource(system, rid, tier))
        if TIER_ORDER[tier] < TIER_ORDER[lr.tier]:
            lr.tier = tier
        if why not in lr.via:
            lr.via.append(why)

    usable = lambda o: o.source_time is None or o.source_time <= audit_at

    if keys:
        # L1 / L2: observations carrying a subject identifier
        for k in sorted(keys):
            for o in index.by_key(k):   # exact-match inverted map; no scan over 7k rows
                if o.is_claim or o.source_kind != "file" or not o.resource_id or not usable(o):
                    continue
                tier = "L2" if "joined_from" in o.fields else "L1"
                add(o.system_id, o.resource_id, tier, f"{tier} {k} @ {o.source_id} {o.line_ref}")

        # L3a: catalog rows (claims, but they name both a person and a resource)
        for k in sorted(keys):
            for o in index.by_key(k):
                if o.record_type != "LINK_RESOURCE_IDENTITY" or not usable(o):
                    continue
                for rid in o.fields.get("details_resource_ids", ()):
                    system = system_for(rid)
                    if system:
                        add(system, rid, "L3", f"L3 catalog {o.source_id} names {k}")

        # L3b: a linked search document says which account it was indexed from
        for (system, rid), lr in list(found.items()):
            for o in index.for_resource(rid):
                src = o.fields.get("source_resource_id")
                if src and not o.is_claim and usable(o) and system_for(src):
                    add(system_for(src), src, "L3", f"L3 {rid} was indexed from {src} ({o.source_id})")

    if claims is not None and not any(system == "account_service" for (system, _) in found):
        # Phase 4c: deterministic pruning of the account the deletion worker acted on. A single survivor is
        # linked; 2+ survivors are handed to the bounded investigator (4d) through `candidates_out`.
        cands, removed = account_candidates(index, subject, requested_at, reported_at, reported_status, audit_at, claims)
        if candidates_out is not None:
            candidates_out["account_service"] = {"survivors": cands, "removed": removed}
        if len(cands) == 1:
            rid, act, t = cands[0]
            lr = LinkedResource("account_service", rid, "L4")
            lr.via.append(f"L4c sole candidate after pruning: {act} @ {t} ({len(removed)} removed)")
            found[("account_service", rid)] = lr
        elif len(cands) >= 2 and chooser is not None:
            # 4d: a bounded investigator may pick ONE survivor by index (or abstain with None). It never types an id.
            k, why = chooser(cands)
            if candidates_out is not None:
                candidates_out["account_service"]["investigator"] = (k, why)
            if k is not None:
                rid, act, t = cands[k]
                lr = LinkedResource("account_service", rid, "L4")
                lr.via.append(f"L4d investigator chose candidate {k} of {len(cands)}: {why[:120]}")
                found[("account_service", rid)] = lr

    if l4:
        _gapfill_l4(index, found, keys, requested_at, reported_at, audit_at,
                     systems=L4_SYSTEMS if l4 is True else {s: L4_SYSTEMS[s] for s in l4})

    for (system, rid), lr in list(found.items()):
        obs = [o for o in index.for_resource(rid) if usable(o)]
        lr.observations = [o for o in obs if not o.is_claim and o.source_kind == "file"]
        lr.claims = [o for o in obs if o.is_claim]
        if lr.tier == "L3" and _conflicts(lr.observations, keys):
            del found[(system, rid)]   # Q7: an observation naming someone else beats a catalog link
    return found


# The deletion worker's `reported_result` is the same job's claim as the workflow's `reported_status`.
RESULT_FOR_STATUS = {"COMPLETE": "SUCCESS", "PARTIALLY_COMPLETE": "PARTIAL", "NOT_STARTED": "FAILED"}
# A worker event this close to `reported_at` can be the job behind the report. 5400 s = 1.2x the largest offset
# of a gold account step in the 17 reachable samples (4442 s): a parameter read off the samples, so its in-sample
# score is optimistic (CHANGES row 4c); the eval-set histogram is the only out-of-sample check we have.
REPORT_WINDOW_S = 5400


def account_candidates(index, subject: Subject, requested_at: str, reported_at: str, reported_status: str,
                       audit_at: str, claims: dict):
    """Accounts the deletion worker deleted inside [requested_at, audit_at] that survive three prunes.

    WHY these prunes (Phase 4c): the worker log names resources, not people, so every account it touched in
    the window is a candidate. An account can be ruled out without any model: (1) an observation of it
    names someone else, (2) another user's own evidence already claims it (`claims`: resource -> user_ids
    whose evidence links it; a claim by the SAME user is not a conflict, e.g. a second request by the same
    person), (3) it is not a plain DELETE_RECORD event of the deletion worker in the window.
    Returns (survivors [(resource_id, activity_id, time)], removed [(resource_id, reason)]); both sorted.
    """
    keys, mine = subject.link_keys(), set(subject.user_ids)
    seen, survivors, removed = set(), [], []
    for o in index.worker_activities("account_service", "DELETE_RECORD"):
        if not (requested_at <= o.source_time <= audit_at) or o.resource_id in seen:
            continue
        seen.add(o.resource_id)
        evid = [e for e in index.for_resource(o.resource_id) if not e.is_claim and e.source_kind == "file"
                and (e.source_time is None or e.source_time <= audit_at)]
        if _conflicts(evid, keys):
            removed.append((o.resource_id, "observation names a different person"))
        elif claims.get(o.resource_id, set()) - mine:
            removed.append((o.resource_id, "claimed by another user's evidence"))
        elif reported_status in RESULT_FOR_STATUS and o.raw_state.split("/")[-1] != RESULT_FOR_STATUS[reported_status]:
            removed.append((o.resource_id, "worker result disagrees with reported_status"))
        elif abs(_seconds(o.source_time) - _seconds(reported_at)) > REPORT_WINDOW_S:
            removed.append((o.resource_id, "outside the reported_at window"))
        else:
            survivors.append((o.resource_id, o.source_id, o.source_time))
    return sorted(survivors), sorted(removed)


def analytics_candidates(index, requested_at: str, reported_at: str, audit_at: str) -> list:
    """Analytics profiles the deletion worker reports anonymizing (SUCCESS) in [requested_at, audit_at] within
    REPORT_WINDOW_S of reported_at; sorted, distinct. The raw material of r005 (`Pipeline._anon_unique_verify`),
    which only uses it when the list has one element that no other request shares."""
    out = set()
    for o in index.worker_activities("analytics_platform", "ANONYMIZE_RECORD"):
        if requested_at <= o.source_time <= audit_at and o.raw_state.split("/")[-1] == "SUCCESS" \
                and abs(_seconds(o.source_time) - _seconds(reported_at)) <= REPORT_WINDOW_S:
            out.add(o.resource_id)
    return sorted(out)


def _seconds(t: str) -> float:
    return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _gapfill_l4(index, found, keys, requested_at, reported_at, audit_at, systems=L4_SYSTEMS):
    """L4, workflow-time link (experiment #1, DECISIONS D3 as amended by Siddhant 2026-10-25).

    WHY it exists: the records a deletion run touches in account_service and analytics_platform are
    often nulled or absent, so no identifier ties them to the person; the only link is the deletion
    worker activity that produced the case's `reported_status`, which sits close to `reported_at`.
    WHY it is only a gap-filler: used as a general linker it picked the right account for 6 of 18
    evidence-linked samples (PROBLEM_ANALYSIS T9). So it acts for a system ONLY when this case has no
    L1-L3 resource in that system, and it never replaces or adds to an evidence link.
    Rules: worker activities for the system's policy event inside [requested_at, audit_at] (the window
    belongs to *deletion-job association*, not to evidence scope); skip a resource that evidence
    attributes to someone else; pick the one nearest to reported_at. The candidate count and the gap to
    the runner-up are kept on the link so an ambiguous pick is visible (the Phase-4 investigator's input).
    """
    covered = {system for (system, _) in found}
    for system, event in systems.items():
        if system in covered:
            continue
        anchor = _seconds(reported_at)
        cands = []
        for o in index.worker_activities(system, event):
            if not (requested_at <= o.source_time <= audit_at):
                continue
            if _conflicts([e for e in index.for_resource(o.resource_id) if not e.is_claim and e.source_kind == "file"], keys):
                continue
            cands.append((abs(_seconds(o.source_time) - anchor), o.resource_id, o.source_id))
        if not cands:
            continue
        cands.sort()
        dist, rid, act = cands[0]
        runner = f", runner-up +{cands[1][0] - dist:.0f}s" if len(cands) > 1 else ""
        lr = LinkedResource(system, rid, "L4")
        lr.via.append(f"L4 workflow-time {act} {dist:.0f}s from reported_at, {len(cands)} candidate(s){runner}")
        found[(system, rid)] = lr


def _conflicts(observations: list[Observation], keys: frozenset) -> bool:
    """True if some observation of the resource names a person and none of its names is the subject."""
    for o in observations:
        named = {i for i in o.identifiers() if not i.startswith("name:")}
        if named and not (named & keys):
            return True
    return False
