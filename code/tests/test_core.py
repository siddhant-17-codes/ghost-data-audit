"""Tests for the deterministic core: identity, linking, state (incl. D6), policy, planner.
Synthetic observations keep each rule isolated; the last tests run the real dataset when present."""
import hashlib
from pathlib import Path

import pytest

import data
from data import AuditEvent, IdentityRow, Rule
from evidence.index import ObservationIndex
from evidence.schema import Observation, ObservedState as S
from identity import IdentityResolver
from linking import link_resources
from planner import plan_case
from policy import Policy
from state import resource_state


def ob(rid, system="account_service", rtype="USER_PROFILE", state=S.PRESENT, emails=(), users=(), t="2026-09-01T10:00:00Z",
       cap="2026-09-01T12:00:00Z", fid="evidence_01", copy="", claim=False, kind="file", snap=None, fields=None, hashes=()):
    return Observation(source_id=fid, source_kind="activity" if claim else kind, parser="t", line_ref=f"{fid}:1",
                       source_time=t, capture_time=cap, system_id=system, resource_id=rid, record_type=rtype,
                       state=state, db_copy=copy, emails=tuple(emails), user_ids=tuple(users), email_hashes=tuple(hashes),
                       is_claim=claim, snapshot_time=snap, fields=fields or {})


def sha(e):
    return hashlib.sha256(e.encode()).hexdigest()


IDS = [IdentityRow("user_1", "Ada Lovelace", "ada.new@x.com", "+44 20 7946 0001", sha("ada.new@x.com"), "2026-09-01T00:00:00Z"),
       IdentityRow("user_2", "Bob", "ada.old@x.com", "+44 20 7946 0002", sha("ada.old@x.com"), "2026-09-01T00:00:00Z")]
EVS = [AuditEvent("audit_1", "user_1", "2026-03-01T00:00:00Z", "email", "ada.old@x.com", "ada.mid@x.com"),
       AuditEvent("audit_2", "user_1", "2026-09-20T00:00:00Z", "email", "ada.mid@x.com", "ada.new@x.com")]
RULES = {c: Rule(f"rule_{i}", c, "", a) for i, (c, a) in enumerate([
    ("USER_PROFILE", "DELETE"), ("SEARCH_INDEX_ENTRY", "DELETE"), ("SUPPORT_MESSAGE", "REDACT"),
    ("ANALYTICS_PROFILE", "ANONYMIZE"), ("SECURITY_AUDIT_LOG", "RETAIN"), ("BACKUP_ARCHIVE", "RETAIN"),
    ("SECONDARY_IDENTIFIER", "DELETE"), ("MARKETING_PROFILE", "DELETE"), ("ACCOUNT_TOMBSTONE", "REDACT"),
    ("USER_EXPORT", "DELETE"), ("SUPPORT_ATTACHMENT", "DELETE"), ("LEGAL_HOLD_RECORD", "RETAIN")])}


# --- identity ------------------------------------------------------------------------------------

def test_identity_current_beats_historical_and_undoes_later_events():
    r = IdentityResolver(IDS, EVS)
    s = r.resolve("ADA.OLD@x.com", "2026-09-10T00:00:00Z")
    assert s.user_ids == ("user_2",) and s.matched_via == "current"          # user_2 owns it today
    assert any("also a historical email of ['user_1']" in n for n in s.notes)
    s = r.resolve("ada.mid@x.com", "2026-09-10T00:00:00Z")
    assert s.user_ids == ("user_1",) and s.matched_via == "historical"
    # audit_at 2026-09-10 is before the 09-20 change: the new address did not exist yet, the mid one did
    assert "ada.new@x.com" not in s.emails and {"ada.old@x.com", "ada.mid@x.com"} <= s.emails
    assert sha("ada.mid@x.com") in s.hashes                                    # derived hash of a historical email
    later = r.resolve("ada.mid@x.com", "2026-10-01T00:00:00Z")
    assert "ada.new@x.com" in later.emails
    assert "name:ada lovelace" not in s.link_keys()                            # names never link


def test_identity_unknown_email():
    s = IdentityResolver(IDS, EVS).resolve("nobody@x.com", "2026-09-10T00:00:00Z")
    assert s.user_ids == () and s.matched_via == "none"


# --- linking -------------------------------------------------------------------------------------

def subject(*emails, users=("user_1",)):
    return IdentityResolver(IDS, EVS).resolve(emails[0], "2026-09-10T00:00:00Z")


def test_linking_tiers_time_and_conflict():
    s = IdentityResolver(IDS, EVS).resolve("ada.mid@x.com", "2026-09-10T00:00:00Z")
    obs = [
        ob("search_1", "search_service", "SEARCH_INDEX_ENTRY", emails=["ada.old@x.com"]),                    # L1 via historical email
        ob("account_9", emails=["ada.mid@x.com"], fields={"joined_from": "x.log:3"}, fid="evidence_02"),      # L2
        ob("search_2", "search_service", "SEARCH_INDEX_ENTRY", emails=["ada.mid@x.com"], t="2026-09-11T00:00:00Z"),  # after audit_at
        ob("search_3", "search_service", "SEARCH_INDEX_ENTRY", emails=["ada.mid@x.com"], state=S.PRESENT,
           fields={"source_resource_id": "account_7"}),                                                      # L1 + L3b to account_7
        ob("support_1", "support_platform", "SUPPORT_MESSAGE", emails=["someone.else@x.com"]),               # decoy
        ob("account_5762", state=S.ABSENT, t="2026-09-02T00:00:00Z"),                                        # linked only by catalog
        ob("marketing_1", "analytics_platform", "MARKETING_PROFILE", emails=["sj.park@naver.com"]),          # conflicting observation
        ob("act_link", kind="activity", claim=True, rtype="LINK_RESOURCE_IDENTITY", emails=["ada.mid@x.com"], users=["user_1"],
           fid="activity_4000", fields={"details_resource_ids": ["account_5762", "marketing_1"]}, state=S.UNKNOWN),
    ]
    links = link_resources(ObservationIndex(obs), s, "2026-09-10T00:00:00Z")
    got = {rid: lr.tier for (_, rid), lr in links.items()}
    assert got == {"search_1": "L1", "account_9": "L2", "search_3": "L1", "account_7": "L3", "account_5762": "L3"}
    assert "search_2" not in got and "support_1" not in got                 # later evidence, decoy
    assert "marketing_1" not in got                                          # Q7: observation beats catalog claim
    assert [o.state for o in links[("account_service", "account_5762")].observations] == [S.ABSENT]


# --- state ---------------------------------------------------------------------------------------

def one_state(obs, rtype="USER_PROFILE", rid="account_1", audit="2026-09-10T12:00:00Z", requested="2026-08-01T00:00:00Z", extra_index=()):
    from linking import LinkedResource
    s = IdentityResolver(IDS, EVS).resolve("ada.mid@x.com", audit)
    lr = LinkedResource("account_service", rid, "L1", observations=obs)
    lr.observations = [o for o in obs if not o.is_claim and (o.source_time or "") <= audit]
    lr.claims = [o for o in obs if o.is_claim]
    return resource_state(lr, ObservationIndex(list(obs) + list(extra_index)), s, requested, audit)


def test_state_one_clock_file_captured_after_audit_does_not_decide():
    # Phase 5: line time 08:52 <= audit 09:00, but the file was exported after audit_at, so it did not exist at
    # audit_at and must not change the answer (AGENTS.md 6.2). The earlier, citable file decides and is cited.
    late = ob("account_1", state=S.ABSENT, t="2026-09-16T08:52:00Z", cap="2026-09-18T11:55:00Z", fid="evidence_06")
    early = ob("account_1", state=S.PRESENT, t="2026-09-10T08:00:00Z", cap="2026-09-10T09:00:00Z", fid="evidence_05")
    rs = one_state([early, late], audit="2026-09-16T09:00:00Z")
    assert rs.state is S.PRESENT and rs.basis == "observation" and rs.cite == "evidence_05"


def test_state_backup_seen_without_restore_setting_is_live():
    # Phase 5: a backup shown to exist (e.g. a screenshot with no restore column) is not proof of a block.
    seen = ob("backup_1", rtype="BACKUP_ARCHIVE", state=S.UNKNOWN, cap="2026-09-01T12:00:00Z", fid="evidence_32")
    rs = one_state([seen], rtype="BACKUP_ARCHIVE", rid="backup_1")
    assert rs.state is S.RESTORE_ALLOWED and rs.cite == "evidence_32" and rs.basis == "exists_without_block_proof"


def test_state_latest_wins_and_cites_latest_agreeing_file():
    a = ob("account_1", state=S.PRESENT, t="2026-09-01T00:00:00Z", cap="2026-09-01T01:00:00Z", fid="evidence_01")
    b = ob("account_1", state=S.ABSENT, t="2026-09-05T00:00:00Z", cap="2026-09-05T01:00:00Z", fid="evidence_02")
    c = ob("account_1", state=S.ABSENT, t="2026-09-07T00:00:00Z", cap="2026-09-07T01:00:00Z", fid="evidence_03")
    d = ob("account_1", state=S.PRESENT, t="2026-09-09T00:00:00Z", cap="2026-09-20T01:00:00Z", fid="evidence_04")  # after audit_at
    rs = one_state([a, b, c, d], audit="2026-09-08T00:00:00Z")
    assert rs.state is S.ABSENT and rs.cite == "evidence_03"


def test_state_replica_drift_one_surviving_copy_wins():
    prim = ob("account_1", state=S.ABSENT, copy="primary", t="2026-09-02T00:00:00Z")
    repl = ob("account_1", state=S.PRESENT, copy="failover_replica", t="2026-09-02T00:00:00Z")
    assert one_state([prim, repl]).state is S.PRESENT


def test_claims_never_set_state():
    claim = ob("account_1", claim=True, state=S.ABSENT, fid="activity_1", rtype="DELETE_RECORD")
    rs = one_state([claim], extra_index=())
    assert rs.state is S.UNKNOWN and rs.basis == "none" and len(rs.claims) == 1


def snap(system, fid, snap_t, rid, emails=(), cap=None):
    return ob(rid, system, "USER_PROFILE", emails=emails, fid=fid, snap=snap_t, t=snap_t, cap=cap or snap_t)


def test_absence_proof_d6_latest_valid_snapshot_and_its_limits():
    other = [snap("account_service", "evidence_54", "2026-09-02T23:00:00Z", "account_8741", ["other@x.com"]),
             snap("account_service", "evidence_55", "2026-09-04T00:00:00Z", "account_5", ["other@x.com"]),
             snap("account_service", "evidence_60", "2026-07-01T00:00:00Z", "account_5", ["other@x.com"])]  # before the request
    rs = one_state([], audit="2026-09-10T00:00:00Z", extra_index=other)
    assert (rs.state, rs.basis, rs.cite) == (S.ABSENT, "absence_proof", "evidence_55")
    # snapshot that mentions the resource or the subject proves nothing
    mentions = other + [snap("account_service", "evidence_56", "2026-09-06T00:00:00Z", "account_1", ["ada.mid@x.com"])]
    assert one_state([], audit="2026-09-10T00:00:00Z", extra_index=mentions).cite == "evidence_55"
    # snapshot after audit_at, or captured after audit_at, is excluded
    late = [snap("account_service", "evidence_57", "2026-09-09T00:00:00Z", "account_5", cap="2026-09-12T00:00:00Z")]
    assert one_state([], audit="2026-09-10T00:00:00Z", extra_index=late).state is S.UNKNOWN
    # another system's snapshot is not a proof
    wrong = [snap("search_service", "evidence_58", "2026-09-06T00:00:00Z", "search_5")]
    assert one_state([], audit="2026-09-10T00:00:00Z", extra_index=wrong).state is S.UNKNOWN


def test_absence_proof_never_overrides_an_observation():
    present = ob("account_1", state=S.PRESENT, t="2026-09-01T00:00:00Z")
    proof = [snap("account_service", "evidence_55", "2026-09-04T00:00:00Z", "account_5")]
    rs = one_state([present], audit="2026-09-10T00:00:00Z", extra_index=proof)
    assert rs.state is S.PRESENT and rs.basis == "observation"


# --- policy ----------------------------------------------------------------------------------------

def test_policy_category_mapping():
    p = Policy(RULES)
    assert p.treatment("SUPPORT_CONTACT").finding_op == "REPORT_REMAINING_RECORD"        # rule_02 DELETE, from the samples
    assert p.treatment("MARKETING_PROFILE").remediate_op == "DELETE_RECORD"
    b = p.treatment("BACKUP_ARCHIVE")
    assert (b.required, b.finding_op, b.remediate_op, b.verify_op) == (S.RESTORE_BLOCKED, "REPORT_RESTORE_RISK", "BLOCK_RESTORE", "VERIFY_RESTORE_BLOCKED")
    assert p.treatment("DATA_FLOW").verify_op == "VERIFY_DATA_FLOW_DISABLED"
    t = p.treatment("SECURITY_AUDIT_LOG")
    assert t.remediate_op is None and p.compliant(t, S.PRESENT) is True              # retained, never deleted
    assert p.treatment("ACCOUNT_TOMBSTONE").verify_op == "VERIFY_RECORD_REDACTED"
    assert p.treatment("SOMETHING_NEW") is None
    assert p.compliant(p.treatment("USER_PROFILE"), S.UNKNOWN) is None


# --- planner ---------------------------------------------------------------------------------------

def rstate(rid, rtype, state, cite=None, system="account_service"):
    from state import ResourceState
    return ResourceState(system, rid, rtype, state=state, basis="observation", cite=cite)


def test_planner_incomplete_assembles_and_orders():
    sts = [rstate("data_flow_1", "DATA_FLOW", S.ENABLED, "evidence_01", "integration_service"),
           rstate("search_1", "SEARCH_INDEX_ENTRY", S.PRESENT, "evidence_01", "search_service"),
           rstate("audit_record_1", "SECURITY_AUDIT_LOG", S.PRESENT, "evidence_01", "security_service"),
           rstate("account_1", "USER_PROFILE", S.ABSENT, "evidence_01")]
    plan = plan_case(sts, Policy(RULES))
    assert plan.status == "INCOMPLETE"
    ops = [(s["phase"][:3], s["operation"], s["resource_id"], s["evidence_id"]) for s in plan.steps]
    assert ops == [("FIN", "REPORT_REMAINING_RECORD", "search_1", "evidence_01"),
                   ("FIN", "REPORT_ACTIVE_DATA_FLOW", "data_flow_1", "evidence_01"),
                   ("REM", "DISABLE_DATA_FLOW", "data_flow_1", ""),
                   ("REM", "DELETE_RECORD", "search_1", ""),
                   ("VER", "VERIFY_RECORD_ABSENT", "account_1", ""),
                   ("VER", "VERIFY_RECORD_ABSENT", "search_1", ""),
                   ("VER", "VERIFY_RECORD_PRESENT", "audit_record_1", ""),
                   ("VER", "VERIFY_DATA_FLOW_DISABLED", "data_flow_1", "")]
    assert [s["step_no"] for s in plan.steps] == list(range(1, 9))


def test_planner_complete_cites_and_drops_uncitable():
    sts = [rstate("account_1", "USER_PROFILE", S.ABSENT, "evidence_09"),
           rstate("audit_record_1", "SECURITY_AUDIT_LOG", S.PRESENT, None, "security_service")]
    plan = plan_case(sts, Policy(RULES))
    assert plan.status == "COMPLETE"
    assert [(s["resource_id"], s["evidence_id"]) for s in plan.steps] == [("account_1", "evidence_09")]
    assert any("cannot verify" in d for d in plan.diagnostics)


def test_planner_violation_without_citable_evidence_is_reported_not_cited():
    plan = plan_case([rstate("search_1", "SEARCH_INDEX_ENTRY", S.PRESENT, None, "search_service")], Policy(RULES))
    assert plan.status == "INCOMPLETE" and not [s for s in plan.steps if s["phase"] == "FINDING"]
    assert any("no citable evidence" in d for d in plan.diagnostics)


# --- real dataset ------------------------------------------------------------------------------------

needs_data = pytest.mark.skipif(not (data.DATASET / "user_identities.csv").exists(), reason="dataset/ not present")


@needs_data
def test_derived_hash_convention_holds_for_every_identity():
    from identity import sha256_email
    assert all(sha256_email(i.email) == i.email_hash for i in data.load_identities())


@needs_data
def test_every_request_email_resolves_to_a_user():
    r = IdentityResolver(data.load_identities(), data.load_audit_events())
    reqs = data.load_requests(data.DATASET / "deletion_requests.csv") + data.load_requests(data.DATASET / "sample_deletion_requests.csv")
    unresolved = [q.case_id for q in reqs if not r.resolve(q.email, q.audit_at).user_ids]
    assert unresolved == []


# --- L4 gap-filler (experiment #1; off by default) ----------------------------------------------------

def worker(rid, system, event, t, fid):
    return Observation(source_id=fid, source_kind="activity", parser="t", line_ref=fid, source_time=t, capture_time=t,
                       system_id=system, resource_id=rid, record_type=event, state=S.UNKNOWN, is_claim=True,
                       fields={"source_system": "deletion_worker"})


def test_l4_gap_filler_scope_window_and_conflicts():
    subj = IdentityResolver(IDS, EVS).resolve("ada.mid@x.com", "2026-09-10T12:00:00Z")
    acts = [worker("account_10", "account_service", "DELETE_RECORD", "2026-09-05T10:50:00Z", "activity_1"),    # 600s before reported_at (nearest)
            worker("account_11", "account_service", "DELETE_RECORD", "2026-09-05T11:30:00Z", "activity_2"),    # 1800s after
            worker("account_12", "account_service", "DELETE_RECORD", "2026-09-05T10:59:00Z", "activity_3"),    # nearest, but attributed elsewhere
            worker("account_13", "account_service", "DELETE_RECORD", "2026-07-01T10:59:00Z", "activity_4"),    # before the request window
            worker("search_10", "search_service", "DELETE_RECORD", "2026-09-05T10:59:00Z", "activity_5")]      # system outside L4 scope
    other = ob("account_12", emails=["someone.else@x.com"])
    idx = ObservationIndex(acts + [other])
    args = (idx, subj, "2026-09-10T12:00:00Z", "2026-09-01T00:00:00Z", "2026-09-05T11:00:00Z")
    assert link_resources(*args) == {}                                    # off by default: no behaviour change
    got = link_resources(*args, l4=True)
    assert list(got) == [("account_service", "account_10")] and got[("account_service", "account_10")].tier == "L4"
    assert "2 candidate(s)" in got[("account_service", "account_10")].via[0]
    # gap-filler only: an evidence-linked account in the system blocks L4 entirely
    linked = ob("account_99", emails=["ada.mid@x.com"])
    got = link_resources(ObservationIndex(acts + [other, linked]), subj, *args[2:], l4=True)
    assert [rid for (_, rid) in got] == ["account_99"]
    # per-system switch used by the ablation
    assert link_resources(*args, l4={"analytics_platform"}) == {}
