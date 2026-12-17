"""The deterministic core wired end to end (DECISIONS D1):

    request -> identity -> linking -> state at audit_at -> policy -> planner -> (status, steps)

Around the core:
  * Intent (is this a deletion request?) is an LLM job (intent.py): `classify_intent` fills `self.intents`
    before any case runs; a non-deletion short-circuits to NOT_APPLICABLE with []. Without it (--no-llm)
    every request is treated as a deletion.
  * Image/PDF facts enter through the evidence index (`vision=True`, evidence/parse_vision.py), so the core
    never knows which observations came from a screenshot.
  * Account pruning (`prune=True`) needs `build_claims` over every request first: an account another user's
    evidence links to cannot be this person's (linking.account_candidates).
  * The investigator (`investigate=True`, off by default) is passed to linking as a `chooser` callback, so the
    only thing it can ever return is an index into the candidate list linking built.
  * r005 (`anon_unique=True`, on in main.py) adds one cited VERIFY_RECORD_ANONYMIZED to a COMPLETE case when a
    single, unshared analytics candidate is shown fully nulled (`_anon_unique_verify`); it never changes a status.

Given the cached LLM answers, everything here is a pure function of (request, dataset): no clock and no
randomness, so two runs are byte-identical (AGENTS.md 6.7).
"""
from dataclasses import dataclass, field
from pathlib import Path

import data
from evidence.index import ObservationIndex
from identity import IdentityResolver, Subject
from linking import analytics_candidates, link_resources
from identity import Subject  # noqa: F811
from planner import CasePlan, _step, add_steps, plan_case
from policy import Policy
from state import resource_state


@dataclass
class CaseTrace:
    """Everything needed to explain one prediction (interview, debugging, the evaluator's root-cause view)."""
    subject: Subject
    plan: CasePlan
    links: dict = field(default_factory=dict)       # (system, resource) -> LinkedResource
    states: list = field(default_factory=list)      # ResourceState, in sorted resource order
    notes: list = field(default_factory=list)
    candidates: dict = field(default_factory=dict)   # system -> {survivors, removed} from the 4c prune


class Pipeline:
    def __init__(self, dataset: Path = data.DATASET, l4=False, vision=False, prune=False, investigate=False,
                 anon_unique=False):
        self.l4 = l4
        self.prune, self.claims = prune, None
        self.anon_unique, self.anon_cands, self.anon_owners = anon_unique, {}, {}
        self.investigator = None
        self.intents = {}       # case_id -> intent.Intent; empty = treat every request as a deletion
        self.index = ObservationIndex.from_dataset(dataset, vision=vision)
        self.resolver = IdentityResolver(data.load_identities(dataset), data.load_audit_events(dataset))
        self.policy = Policy(data.load_rules(dataset))
        if investigate:
            import csv
            from investigator import Investigator
            with open(dataset / 'system_activity.csv', encoding='utf-8', newline='') as f:
                self.investigator = Investigator(self.index, list(csv.DictReader(f)))

    def classify_intent(self, requests):
        """Run the LLM intent gate (intent.py) over `requests` once, before any case is processed. Without
        this call (the --no-llm path) every request counts as a deletion."""
        import intent
        self.intents = intent.classify([(r.case_id, r.request_text) for r in requests])

    def build_claims(self, requests):
        """resource_id -> user_ids whose own L1-L3 evidence links it, over every request we are given
        (samples + evaluation set: participant-facing data only). Used by the 4c prune."""
        claims = {}
        for r in requests:
            subj = self.resolver.resolve(r.email, r.audit_at)
            if not subj.user_ids:
                continue
            for (_, rid) in link_resources(self.index, subj, r.audit_at):
                for u in subj.user_ids:
                    claims.setdefault(rid, set()).add(u)
        self.claims = claims
        if self.anon_unique:
            self.anon_cands = {r.case_id: analytics_candidates(self.index, r.requested_at, r.reported_at, r.audit_at)
                               for r in requests}
            owners = {}
            for cid, cands in self.anon_cands.items():
                for rid in cands:
                    owners.setdefault(rid, set()).add(cid)
            self.anon_owners = owners

    def run(self, req: data.Request) -> CaseTrace:
        gate = self.intents.get(req.case_id)
        if gate is not None and not gate.authorizes_deletion:
            # Contract: a request that does not authorize deletion is NOT_APPLICABLE with steps_json=[].
            subject = Subject(req.email, (), "none", False, notes=(f"intent gate: {gate.reason}",))
            return CaseTrace(subject, CasePlan("NOT_APPLICABLE", []), notes=list(subject.notes))
        subject = self.resolver.resolve(req.email, req.audit_at)
        notes = list(subject.notes)
        if not subject.user_ids:
            notes.append("unresolved identity: no resources can be linked")
        cands = {}
        chooser = None
        if self.investigator is not None and subject.user_ids:
            def chooser(survivors):
                results = [next(o.raw_state.split('/')[-1] for o in self.index.worker_activities('account_service', 'DELETE_RECORD') if o.resource_id == rid) for rid, _, _ in survivors]
                return self.investigator.choose(req, subject, survivors, results)
        links = link_resources(self.index, subject, req.audit_at, req.requested_at, req.reported_at, self.l4,
                               claims=self.claims if self.prune else None, candidates_out=cands,
                               reported_status=req.reported_status, chooser=chooser) if subject.user_ids else {}
        states = [resource_state(links[k], self.index, subject, req.requested_at, req.audit_at)
                  for k in sorted(links)]
        plan = plan_case(states, self.policy)
        if self.anon_unique:
            self._anon_unique_verify(req, plan, links)
        notes += plan.diagnostics
        trace = CaseTrace(subject, plan, links, states, notes)
        trace.candidates = cands
        return trace

    def _anon_unique_verify(self, req: data.Request, plan: CasePlan, links: dict):
        """r005 `--anon-unique`: one cited VERIFY_RECORD_ANONYMIZED for an analytics profile no identifier links.

        WHY: in a COMPLETE case the anonymized analytics profile carries no identifier (that is what anonymized
        means), so L1-L3 can never link it, and the gold verification step is missed. Experiment #1 (L4, nearest
        in time) picked such profiles and lost F1 because it guessed among several candidates. This rule never
        guesses; it acts only when the evidence leaves exactly one possibility:
          * the case is already COMPLETE and has no analytics_platform link or step (never overrides evidence,
            never touches an INCOMPLETE case, so it cannot change a status);
          * exactly one deletion_worker ANONYMIZE_RECORD SUCCESS on analytics_platform in [requested_at,
            audit_at] within REPORT_WINDOW_S of reported_at (`analytics_candidates`), and no other request
            (samples + evaluation set) has that resource as a candidate;
          * the latest file captured at or before audit_at that observes the resource shows every identifier
            null; that file is the citation (one clock, D13).
        Measured by the reviewer on the samples before coding: 2 picks, 2 correct, 0 wrong.
        """
        if plan.status != "COMPLETE" or any(s["system_id"] == "analytics_platform" for s in plan.steps) \
                or any(system == "analytics_platform" for (system, _) in links):
            return
        cands = self.anon_cands.get(req.case_id, [])
        if len(cands) != 1 or self.anon_owners.get(cands[0]) != {req.case_id}:
            return
        rid = cands[0]
        seen = [o for o in self.index.for_resource(rid) if not o.is_claim and o.source_kind == "file"
                and o.capture_time is not None and o.capture_time <= req.audit_at]
        if not seen:
            return
        latest = max(seen, key=lambda o: (o.capture_time, o.source_time or "", o.source_id))
        if latest.identifiers():
            plan.diagnostics.append(f"r005: {rid} sole candidate but latest evidence {latest.source_id} names someone")
            return
        plan.diagnostics.append(f"r005: {rid} sole unique analytics candidate, identifiers null in {latest.source_id}")
        add_steps(plan, [_step("VERIFY_RECORD_ANONYMIZED", "analytics_platform", rid, latest.source_id)])

    def predict(self, req: data.Request):
        """(status, steps) for the CSV writer."""
        t = self.run(req)
        return t.plan.status, t.plan.steps
