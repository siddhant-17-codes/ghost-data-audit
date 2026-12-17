"""r005 tests: the sole-unique analytics verification fires only when the evidence leaves one possibility."""
from types import SimpleNamespace

import linking
from evidence.schema import Observation
from pipeline import Pipeline
from planner import CasePlan

REQ = SimpleNamespace(case_id="case_1", requested_at="2026-09-01T00:00:00Z", reported_at="2026-09-02T10:00:00Z",
                      audit_at="2026-09-09T00:00:00Z")


def _anon(rid, t, result="SUCCESS"):
    return Observation(source_id=f"act_{rid}", source_kind="activity", parser="t", line_ref="x", source_time=t,
                       system_id="analytics_platform", resource_id=rid, record_type="ANONYMIZE_RECORD",
                       raw_state=f"ANONYMIZE_RECORD/{result}", is_claim=True, fields={"source_system": "deletion_worker"})


def _seen(fid, captured, **ids):
    return Observation(source_id=fid, source_kind="file", parser="t", line_ref="x", capture_time=captured,
                       system_id="analytics_platform", resource_id="analytics_1", record_type="ANALYTICS_PROFILE", **ids)


class FakeIndex:
    def __init__(self, acts, evidence=()):
        self.acts, self.evidence = acts, list(evidence)

    def worker_activities(self, system, event):
        return self.acts

    def for_resource(self, rid):
        return self.evidence


def _pipe(evidence, owners=None):
    p = object.__new__(Pipeline)
    p.index = FakeIndex([], evidence)
    p.anon_cands = {"case_1": ["analytics_1"]}
    p.anon_owners = owners or {"analytics_1": {"case_1"}}
    return p


def _verify(status="COMPLETE", **kw):
    plan = CasePlan(status, [])
    _pipe(**kw)._anon_unique_verify(REQ, plan, {})
    return plan.steps


def test_candidates_need_success_window_and_request_range():
    acts = [_anon("analytics_1", "2026-09-02T10:30:00Z"), _anon("analytics_2", "2026-09-02T10:31:00Z", "FAILED"),
            _anon("analytics_3", "2026-09-02T14:00:00Z"), _anon("analytics_4", "2026-08-30T10:00:00Z")]
    assert linking.analytics_candidates(FakeIndex(acts), REQ.requested_at, REQ.reported_at, REQ.audit_at) == ["analytics_1"]


def test_fires_on_sole_unique_candidate_with_null_identifiers_and_cites_latest_capture():
    ev = [_seen("evidence_1", "2026-09-03T00:00:00Z"), _seen("evidence_2", "2026-09-05T00:00:00Z"),
          _seen("evidence_3", "2026-09-10T00:00:00Z")]          # captured after audit_at: never cited
    steps = _verify(evidence=ev)
    assert [(s["operation"], s["resource_id"], s["evidence_id"], s["step_no"]) for s in steps] == \
        [("VERIFY_RECORD_ANONYMIZED", "analytics_1", "evidence_2", 1)]


def test_never_fires_when_shared_incomplete_or_identifiable():
    null = [_seen("evidence_1", "2026-09-03T00:00:00Z")]
    assert _verify(evidence=null, owners={"analytics_1": {"case_1", "case_2"}}) == []
    assert _verify(status="INCOMPLETE", evidence=null) == []
    named = null + [_seen("evidence_2", "2026-09-04T00:00:00Z", emails=("a@x.com",))]
    assert _verify(evidence=named) == []
    assert _verify(evidence=[]) == []
