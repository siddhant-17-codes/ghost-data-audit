"""Phase 4 tests: intent gate validation / repair / fail-safe, account pruning, investigator bounds.
No network: llm.call_json / llm.call_tools are replaced with fakes and the cache goes to tmp_path."""
import json
from types import SimpleNamespace

import pytest

import intent
import investigator
import linking
import llm
from evidence.schema import Observation
from identity import Subject


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(llm, "USAGE_LOG", tmp_path / "usage.jsonl")


def _reply(**verdicts):
    return json.dumps({"results": [{"case_id": k, "authorizes_deletion": v, "reason": "r"} for k, v in verdicts.items()]})


def test_intent_parse_rejects_missing_unknown_and_duplicate_ids():
    with pytest.raises(ValueError, match="missing"):
        intent._parse(_reply(a=True), ["a", "b"])
    with pytest.raises(ValueError, match="unknown"):
        intent._parse(_reply(a=True, z=True), ["a"])
    with pytest.raises(ValueError, match="duplicated"):
        intent._parse(json.dumps({"results": [{"case_id": "a", "authorizes_deletion": True, "reason": "r"}] * 2}), ["a"])
    with pytest.raises(ValueError, match="invalid JSON"):
        intent._parse("not json", ["a"])


def test_intent_repairs_once_then_caches(monkeypatch):
    answers = ["garbage", _reply(c1=False)]
    seen = []
    monkeypatch.setattr(llm, "call_json", lambda **kw: (seen.append(kw["content"][0]["text"]), answers.pop(0))[1])
    out = intent.classify([("c1", "just update my phone")])
    assert out["c1"].authorizes_deletion is False and out["c1"].source == "llm"
    assert "rejected" in seen[1]                      # the repair prompt quotes the error
    monkeypatch.setattr(llm, "call_json", lambda **kw: pytest.fail("cache must serve the second run"))
    assert intent.classify([("c9", "just update my phone")])["c9"].source == "cache"


def test_intent_fails_safe_to_deletion_after_one_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "call_json", lambda **kw: (calls.append(1), "garbage")[1])
    out = intent.classify([("c1", "x")])
    assert len(calls) == 2 and out["c1"].authorizes_deletion is True and out["c1"].source == "failsafe"


def test_intent_fails_safe_on_llm_error(monkeypatch):
    def boom(**kw):
        raise llm.LLMError("down")
    monkeypatch.setattr(llm, "call_json", boom)
    assert intent.classify([("c1", "x")])["c1"].authorizes_deletion is True


def test_identical_texts_are_classified_once(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "call_json", lambda **kw: (seen.append(kw["case_ids"]), _reply(**{kw["case_ids"][0]: True}))[1])
    out = intent.classify([("a", "same"), ("b", "same")])
    assert seen == [["a"]] and out["a"] == out["b"]


# ---- account pruning -------------------------------------------------------------------------------

def _act(rid, t, result="SUCCESS"):
    return Observation(source_id=f"act_{rid}", source_kind="activity", parser="t", line_ref="x", source_time=t,
                       system_id="account_service", resource_id=rid, record_type="DELETE_RECORD",
                       raw_state=f"DELETE_RECORD/{result}", is_claim=True, fields={"source_system": "deletion_worker"})


class FakeIndex:
    def __init__(self, acts, evidence=None):
        self.acts, self.evidence = acts, evidence or {}

    def worker_activities(self, system, event):
        return self.acts

    def for_resource(self, rid):
        return self.evidence.get(rid, [])


SUBJ = Subject("a@x.com", ("user_1",), "current", False, emails=frozenset({"a@x.com"}))
T0 = "2026-09-02T10:00:00Z"


def _cands(acts, claims=None, evidence=None, status="COMPLETE"):
    return linking.account_candidates(FakeIndex(acts, evidence), SUBJ, "2026-09-01T00:00:00Z", T0, status,
                                      "2026-09-09T00:00:00Z", claims or {})


def test_prune_keeps_the_event_that_matches_result_and_window():
    keep = _act("account_1", "2026-09-02T10:05:00Z")
    bad_result = _act("account_2", "2026-09-02T10:06:00Z", "FAILED")
    too_far = _act("account_3", "2026-09-02T14:00:00Z")
    survivors, removed = _cands([keep, bad_result, too_far])
    assert [s[0] for s in survivors] == ["account_1"]
    assert dict(removed) == {"account_2": "worker result disagrees with reported_status",
                             "account_3": "outside the reported_at window"}


def test_prune_claims_by_other_user_remove_but_same_user_does_not():
    a, b = _act("account_1", "2026-09-02T10:01:00Z"), _act("account_2", "2026-09-02T10:02:00Z")
    survivors, removed = _cands([a, b], claims={"account_1": {"user_2"}, "account_2": {"user_1"}})
    assert [s[0] for s in survivors] == ["account_2"] and removed[0][0] == "account_1"


def test_prune_removes_account_whose_evidence_names_someone_else():
    other = Observation(source_id="evidence_9", source_kind="file", parser="t", line_ref="x", system_id="account_service",
                        resource_id="account_1", record_type="USER_PROFILE", emails=("someone@else.com",))
    survivors, removed = _cands([_act("account_1", "2026-09-02T10:01:00Z")], evidence={"account_1": [other]})
    assert survivors == [] and removed == [("account_1", "observation names a different person")]


def test_prune_ignores_events_outside_request_window():
    early = _act("account_1", "2026-08-30T10:00:00Z")
    assert _cands([early])[0] == []


# ---- investigator bounds ---------------------------------------------------------------------------

def _resp(*calls):
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id=f"id{i}", name=n, input=a) for i, (n, a) in enumerate(calls)],
                           usage=SimpleNamespace(input_tokens=1, output_tokens=1), stop_reason="tool_use")


REQ = SimpleNamespace(case_id="c1", reported_status="COMPLETE", reported_at=T0, requested_at="2026-09-01T00:00:00Z",
                      audit_at="2026-09-09T00:00:00Z")
SURV = [("account_1", "act_1", "2026-09-02T10:01:00Z"), ("account_2", "act_2", "2026-09-02T10:02:00Z")]


def _inv(monkeypatch, script):
    steps = iter(script)
    monkeypatch.setattr(llm, "call_tools", lambda **kw: _resp(*next(steps)))
    return investigator.Investigator(FakeIndex([]), [])


def test_investigator_returns_index_and_never_an_id(monkeypatch):
    inv = _inv(monkeypatch, [[("list_candidates", {})], [("decide", {"candidate_index": 1, "reason": "grounded"})]])
    assert inv.choose(REQ, SUBJ, SURV, ["SUCCESS", "SUCCESS"]) == (1, "grounded")


def test_investigator_out_of_range_or_invalid_decision_abstains(monkeypatch):
    inv = _inv(monkeypatch, [[("decide", {"candidate_index": 7, "reason": "x"})]])
    assert inv.choose(REQ, SUBJ, SURV, ["SUCCESS"] * 2)[0] is None
    inv = _inv(monkeypatch, [[("decide", {"candidate_index": "account_2", "reason": "x"})]])
    assert inv.choose(REQ, SUBJ, SURV, ["SUCCESS"] * 2)[0] is None


def test_investigator_refuses_calls_past_the_budget_and_never_loops_forever(monkeypatch):
    inv = _inv(monkeypatch, [[("list_candidates", {})]] * 20)
    idx, why = inv.choose(REQ, SUBJ, SURV, ["SUCCESS"] * 2)
    assert idx is None and "abstain" in why        # MAX_TURNS bounds the loop; no decision -> null


def test_investigator_tool_inputs_are_validated(monkeypatch):
    inv = investigator.Investigator(FakeIndex([]), [])
    ctx = {"cands": SURV, "results": ["SUCCESS"] * 2, "reported_at": T0, "audit_at": REQ.audit_at, "keys": frozenset()}
    assert "error" in inv._tool("get_observations", {"candidate_index": 9}, ctx)
    assert "error" in inv._tool("get_activity_window", {"candidate_index": 0, "minutes": 9999}, ctx)
