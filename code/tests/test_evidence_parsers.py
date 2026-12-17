"""One test group per parser, each on a small snippet copied from the real dataset files (the
quoted evidence id/line is in the comment). The last group checks the index and the fail-loudly
behaviour, which is the point of Phase 3a."""
import json

import pytest

from evidence import parse_activity, parse_json, parse_logs, parse_sql, parse_text, registry
from evidence.common import FileContext, ParseError
from evidence.index import ObservationIndex
from evidence.schema import Identifiers, ObservedState, norm_phone


def ctx_for(tmp_path, name, text, file_id="evidence_99", captured="2026-09-15T12:00:00Z", rel="evidence/x"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return FileContext(file_id, f"{rel}/{name}", p, captured, "test")


# --- normalisation -------------------------------------------------------------------------------

def test_identifiers_are_normalised_once():
    ids = Identifiers().add_any("CHOI.JIHOON94@GMAIL.COM").add_phone("+48 601 623 422").add_any("—")
    ids.add_any("No direct identifier").add_user("User_32")
    assert ids.emails == {"choi.jihoon94@gmail.com"}
    assert ids.phones == {"48601623422"}
    assert ids.users == {"user_32"}
    assert norm_phone("+81 90 6156 0005") == norm_phone("81-90-6156-0005")


# --- TXT handover (evidence_03) ----------------------------------------------------------------------

HANDOVER = """CUSTOMER PLATFORM - SHIFT HANDOVER
Snapshot: 2026-10-01T12:00:00Z

Account and downstream checks completed during the shift:

- 2026-10-01T12:00:00Z | account_service | account_1810 | USER_PROFILE | NOT_FOUND | CHOI.JIHOON94@GMAIL.COM
- 2026-10-01T12:00:00Z | analytics_platform | analytics_6830 | ANALYTICS_PROFILE | ANONYMIZED | no direct identifier
- 2026-10-01T12:00:00Z | backup_service | backup_706 | BACKUP_ARCHIVE | BLOCKED | user_39
- 2026-10-01T12:00:00Z | integration_service | data_flow_9522 | DATA_FLOW | ACTIVE | novak.tomasz@icloud.com
"""


def test_txt_handover(tmp_path):
    obs, cov = parse_text.parse(ctx_for(tmp_path, "h.txt", HANDOVER))
    assert (cov.units, cov.observations, len(cov.unparsed)) == (9, 4, 0)
    by = {o.resource_id: o for o in obs}
    assert by["account_1810"].emails == ("choi.jihoon94@gmail.com",)      # uppercase normalised
    assert by["account_1810"].state is ObservedState.ABSENT
    assert by["analytics_6830"].state is ObservedState.ANONYMIZED and not by["analytics_6830"].identifiers()
    assert by["backup_706"].state is ObservedState.RESTORE_BLOCKED and by["backup_706"].user_ids == ("user_39",)
    assert by["data_flow_9522"].state is ObservedState.ENABLED            # ACTIVE on a DATA_FLOW
    assert by["data_flow_9522"].source_time == "2026-10-01T12:00:00Z"


def test_txt_unknown_line_is_unparsed(tmp_path):
    _, cov = parse_text.parse(ctx_for(tmp_path, "h.txt", HANDOVER + "surprise line\n"))
    assert len(cov.unparsed) == 1


# --- JSON ---------------------------------------------------------------------------------------

BUNDLE = {  # evidence_51 (customer_data_snapshot_bundle_20260915.json), trimmed
    "exported_at": "2026-09-15T12:00:00Z", "source": "records_assurance_service",
    "snapshots": [
        {"captured_at": "2026-09-15T12:00:00Z", "data_store": "account_service", "collection": "customer_profiles", "records": []},
        {"captured_at": "2026-09-15T12:00:00Z", "data_store": "identity_service", "collection": "deleted_customer_references",
         "records": [
             {"resource_id": "tombstone_440", "subject_reference": "user_541", "name": None, "email": None, "phone": None,
              "email_hash": None, "account_status": "DELETED"},
             {"resource_id": "tombstone_9178", "subject_reference": "user_542", "name": "Kofi Addo", "email": "addo.kofi@gmail.com",
              "phone": "+233 24 991 1328", "email_hash": "4f4b9c98a05a2dad20e52313cce7809d18c3da544754dcd46d728b0173174b26",
              "account_status": "DELETED"}]},
         {"captured_at": "2026-09-15T12:00:00Z", "data_store": "security_service", "collection": "security_audit_events",
          "records": [{"resource_id": "audit_record_6909", "subject_reference": "user_541", "event_name": "account_deletion_reviewed",
                       "actor_type": "automated_privacy_workflow", "integrity_seal": "sha256:00"}]}]}


def test_json_bundle_tombstones_and_empty_collection(tmp_path):
    obs, cov = parse_json.parse(ctx_for(tmp_path, "b.json", json.dumps(BUNDLE)))
    by = {o.resource_id: o for o in obs if o.resource_id}
    assert by["tombstone_440"].state is ObservedState.REDACTED          # only the stable user_541 is left
    assert by["tombstone_440"].user_ids == ("user_541",) and not by["tombstone_440"].emails
    assert by["tombstone_9178"].state is ObservedState.PRESENT         # direct identifiers still there
    assert by["audit_record_6909"].record_type == "SECURITY_AUDIT_LOG"
    empty = [o for o in obs if o.record_type == "COLLECTION_EMPTY"]
    assert len(empty) == 1 and empty[0].system_id == "account_service"  # the proof of absence for a COMPLETE case
    assert not cov.unparsed


def test_json_unknown_layout_fails(tmp_path):
    with pytest.raises(ParseError):
        parse_json.parse(ctx_for(tmp_path, "u.json", json.dumps({"hello": 1})))


EXPORT = {  # evidence_92 (service_resource_export_20260915_114455.json), trimmed
    "exported_at": "2026-09-15T11:44:55Z", "region": "global", "source": "x",
    "service_exports": {
        "account_service": {"profile_lookups": [
            {"observed_at": "2026-09-15T09:31:40Z", "profile": None, "resource_id": "account_3136", "status_code": 404},
            {"observed_at": "2026-09-15T09:41:33Z", "resource_id": "account_5334", "status_code": 200,
             "profile": {"customer_reference": None, "email": "keiko.nakamura@gmail.com", "email_hash": None,
                         "full_name": None, "phone": None}}]}}}


def test_json_service_export_status_codes(tmp_path):
    obs, _ = parse_json.parse(ctx_for(tmp_path, "s.json", json.dumps(EXPORT)))
    by = {o.resource_id: o for o in obs}
    assert by["account_3136"].state is ObservedState.ABSENT      # 404: the claim "DELETE FAILED" is not the state
    assert by["account_5334"].state is ObservedState.PRESENT and by["account_5334"].emails == ("keiko.nakamura@gmail.com",)
    assert by["account_5334"].source_time == "2026-09-15T09:41:33Z"   # record time, not export time


def test_json_ledger_record(tmp_path):
    doc = {"exported_at": "2026-08-12T09:00:00Z", "origin": "o", "record_count": 1, "records": [
        {"recorded_at": "2026-08-12T09:00:00Z", "system": "account_service", "resource_id": "account_1084",
         "record_type": "USER_PROFILE", "result": "NOT_FOUND", "subject_reference": "mateo.alvarez@gmail.com"}]}
    (obs,), cov = parse_json.parse(ctx_for(tmp_path, "l.json", json.dumps(doc)))[0], None
    assert obs.state is ObservedState.ABSENT and obs.emails == ("mateo.alvarez@gmail.com",)


# --- SQL (primary vs replica stay separate) ----------------------------------------------------------

SQL_REPLICA = """-- Captured at: 2026-09-02T23:00:00Z
BEGIN TRANSACTION;
CREATE TABLE customer_profiles_failover_replica (resource_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, full_name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL, account_status TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO "customer_profiles_failover_replica" VALUES('account_005','user_05','Leila Haddad','leila.haddad@yahoo.com','+212 6 48 27 15 93','ACTIVE','2026-09-02T22:45:00Z');
INSERT INTO "customer_profiles_failover_replica" VALUES('account_8741','user_8741','Karim El-Masri','karim.elmasri@gmail.com','+971 50 731 6284','ACTIVE','2026-09-02T22:45:00Z');
CREATE TABLE customer_profiles_primary (resource_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, full_name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL, account_status TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO "customer_profiles_primary" VALUES('account_8741','user_8741','Karim El-Masri','karim.elmasri@gmail.com','+971 50 731 6284','ACTIVE','2026-09-02T22:45:00Z');
COMMIT;
"""


def test_sql_primary_and_replica_are_separate_copies(tmp_path):
    obs, cov = parse_sql.parse(ctx_for(tmp_path, "r.sql", SQL_REPLICA))
    got = {(o.resource_id, o.db_copy) for o in obs}
    assert got == {("account_005", "failover_replica"), ("account_8741", "failover_replica"),
                   ("account_8741", "primary")}   # account_005 exists ONLY in the replica: T3 drift is visible
    assert cov.units == 3 and not cov.unparsed


SQL_JSON = """BEGIN TRANSACTION;
CREATE TABLE customer_data_primary (resource_id TEXT PRIMARY KEY, origin_system TEXT NOT NULL, collection_name TEXT NOT NULL, record_json TEXT NOT NULL CHECK (json_valid(record_json)), updated_at TEXT NOT NULL);
INSERT INTO "customer_data_primary" VALUES('analytics_2572','analytics_platform','customer_analytics_reports','{"resource_id":"analytics_2572","user_id":null,"email":null,"phone":null,"email_hash":null,"reporting_window":"last_90_days","metrics":{"sessions_30d":18}}','2026-09-21T10:00:00Z');
CREATE TABLE customer_data_read_replica (resource_id TEXT PRIMARY KEY, origin_system TEXT NOT NULL, collection_name TEXT NOT NULL, record_json TEXT NOT NULL CHECK (json_valid(record_json)), updated_at TEXT NOT NULL);
INSERT INTO "customer_data_read_replica" VALUES('analytics_1738','analytics_platform','customer_analytics_reports','{"resource_id":"analytics_1738","user_id":"user_52","email":"bcarvalho6517@gmail.com","phone":"+55 41 90257-9346","email_hash":"da5e264130abacd259906dd79426f5ad182ed9e69c49fa2dd67166b655f644fa"}','2026-09-21T10:00:00Z');
COMMIT;
"""


def test_sql_json_topology_and_inventory_scope(tmp_path):
    obs, _ = parse_sql.parse(ctx_for(tmp_path, "t.sql", SQL_JSON))
    by = {o.resource_id: o for o in obs}
    assert by["analytics_2572"].state is ObservedState.ANONYMIZED and by["analytics_2572"].db_copy == "primary"
    assert by["analytics_1738"].state is ObservedState.PRESENT and by["analytics_1738"].db_copy == "read_replica"
    assert by["analytics_1738"].phones == ("554190257" "9346",)


SQL_INVENTORY = """BEGIN TRANSACTION;
CREATE TABLE snapshot_scope (origin_system TEXT PRIMARY KEY, captured_at TEXT NOT NULL);
CREATE TABLE connector_subscriptions (resource_id TEXT PRIMARY KEY, customer_reference TEXT, customer_email TEXT, connector_name TEXT NOT NULL, enabled INTEGER NOT NULL CHECK (enabled IN (0,1)), last_delivery_status TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE customer_exports (resource_id TEXT PRIMARY KEY, customer_reference TEXT, owner_email TEXT, owner_phone TEXT, object_key TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO snapshot_scope VALUES ('integration_service', '2026-09-16T08:37:39Z');
INSERT INTO connector_subscriptions VALUES ('data_flow_1','user_9',NULL,'sync-x',0,'stopped','2026-09-16T08:00:00Z');
COMMIT;
"""


def test_sql_inventory_scope_flags_and_empty_table(tmp_path):
    obs, cov = parse_sql.parse(ctx_for(tmp_path, "i.sql", SQL_INVENTORY))
    kinds = sorted(o.record_type for o in obs)
    assert kinds == ["COLLECTION_EMPTY", "DATA_FLOW", "SNAPSHOT_SCOPE"]
    flow = next(o for o in obs if o.record_type == "DATA_FLOW")
    assert flow.state is ObservedState.DISABLED and flow.fields["scope_captured_at"] == "2026-09-16T08:37:39Z"


def test_sql_unknown_table_fails(tmp_path):
    with pytest.raises(ParseError):
        parse_sql.parse(ctx_for(tmp_path, "z.sql", "CREATE TABLE mystery (a TEXT); INSERT INTO mystery VALUES ('x');"))


# --- logs: one snippet per framing, all from real files --------------------------------------------

LOG_KV = '''2026-09-15T08:51:45Z level=DEBUG service=search_service instance=search-2 pod=search-12cc region=ap-south-1 trace_id=tr-5887496 event=index_query_started match_key="g.silva76.jr@gmail.com" attempt=1
2026-09-15T08:51:53Z level=DEBUG service=search_service instance=search-2 pod=search-12cc region=ap-south-1 trace_id=tr-5887496 event=connection_acquired pool=search_service_replica wait_ms=56
2026-09-15T08:51:57Z level=INFO service=search_service instance=search-2 pod=search-12cc region=ap-south-1 trace_id=tr-5887496 resource_id=search_1874 event=index_query_completed index=customer_directory_v3 result=hit shard=2 took_ms=17
'''
LOG_JSON = '''2026-09-10T08:56:17Z {"severity":"DEBUG","logger":"account_service","service":"account_service","instance":"account-6","pod":"account-ca1e","region":"us-east-2","trace_id":"tr-5563868","event":"profile_lookup_started","lookup_key":"collins.grace@icloud.com","attempt":"1"}
2026-09-10T08:56:20Z {"severity":"DEBUG","logger":"account_service","service":"account_service","instance":"account-6","pod":"account-ca1e","region":"us-east-2","trace_id":"tr-5563868","resource_id":"account_6633","event":"profile_lookup_completed","rows":"1","http_status":"200","duration_ms":"84"}
'''
LOG_SYSLOG = '''2026-08-22T10:51:27Z <15>1 node-3 support_platform tr-6231467 - - level=DEBUG instance="support-3" pod="support-4ae9" region="eu-west-1" event="attachment_scan_started" scan_key="joao-santos@proton.me" attempt="1"
2026-08-22T10:51:33Z <12>1 node-3 support_platform tr-6231467 - - level=WARN instance="support-3" pod="support-4ae9" region="eu-west-1" resource_id="support_9309" event="attachment_pii_scan" matched_value="joao-santos@proton.me" file="delivery_confirmation_94.pdf" detector="direct_identifier"
'''
LOG_BRACKET = '''2026-02-22T10:58:45Z [DEBUG] [account_service] [tr-9071194] profile_lookup_started: instance="account-1" pod="account-0410" region="ap-south-1" lookup_key="isabela.rodrigues@gmail.com" attempt="1"
2026-02-22T10:58:51Z [DEBUG] [account_service] [tr-9071194] profile_lookup_completed: instance="account-1" pod="account-0410" region="ap-south-1" resource_id="account_7023" rows="1" http_status="200" duration_ms="59"
'''
LOG_PIPE = '''2026-07-03T07:51:32Z | DEBUG | security_service | tr-5156005 | audit_record_read_completed | instance="security-6" pod="security-9b" region="eu-central-1" resource_id="audit_record_4413" integrity_check="passed" rows="1" correlation_key="user_211"
2026-07-03T07:51:49Z | DEBUG | analytics_platform | tr-4862866 | analytics_profile_scan_started | instance="analytics-5" lookup_key="analytics_257" attempt="1"
2026-07-03T07:51:59Z | INFO | analytics_platform | tr-4862866 | analytics_profile_read | instance="analytics-5" resource_id="analytics_257" direct_identifiers="0" email="null" phone="null"
'''
LOG_CLOUD = ('2026-06-08T06:52:09Z requestId=tr-1108860 level=INFO function=search_service message="instance=\\"search-3\\" '
             'resource_id=\\"search_021\\" event=\\"index_query_completed\\" index=\\"customer_directory_v3\\" result=\\"hit\\" '
             'correlation_key=\\"mrios9507.jr@fastmail.com\\""\n')
LOG_READBACK = '''2026-09-26T07:51:26Z level=DEBUG service=integration_service trace_id=rb-075126-002 event=connector_config_read_started resource_id=data_flow_4713 lookup_key=user_49
2026-09-26T07:51:26Z level=INFO service=integration_service trace_id=rb-075126-002 event=connector_config_read_completed resource_id=data_flow_4713 enabled=false last_delivery_status=stopped connector_name=support_profile_sync customer_email=null customer_reference=user_49
2026-09-26T07:49:50Z level=INFO service=readback_collector event=export_started target_count=28 mode=point_in_time
'''
LOG_LOOKUP = '''2026-03-15T07:00:00Z INFO service=downstream_delivery_service event=record_lookup seq=1 system="account_service" resource_id="account_022" record_type="USER_PROFILE" result="NOT_FOUND" subject_reference="zofia-novak@gmail.com"
'''


@pytest.mark.parametrize("fname,text,rid,state,ident", [
    ("service_events_x.log", LOG_KV, "search_1874", ObservedState.PRESENT, "g.silva76.jr@gmail.com"),
    ("structured_service_events_x.log", LOG_JSON, "account_6633", ObservedState.PRESENT, "collins.grace@icloud.com"),
    ("syslog_archive_x.log", LOG_SYSLOG, "support_9309", ObservedState.PRESENT, "joao-santos@proton.me"),
    ("application_trace_x.log", LOG_BRACKET, "account_7023", ObservedState.PRESENT, "isabela.rodrigues@gmail.com"),
    ("operations_stream_x.log", LOG_PIPE, "audit_record_4413", ObservedState.PRESENT, "user_211"),
    ("cloud_runtime_export_x.log", LOG_CLOUD, "search_021", ObservedState.PRESENT, "mrios9507.jr@fastmail.com"),
    ("resource_lookup_trace_x.log", LOG_READBACK, "data_flow_4713", ObservedState.DISABLED, "user_49"),
    ("notification_delivery_x.log", LOG_LOOKUP, "account_022", ObservedState.ABSENT, "zofia-novak@gmail.com"),
])
def test_log_framings(tmp_path, fname, text, rid, state, ident):
    obs, cov = parse_logs.parse(ctx_for(tmp_path, fname, text, rel="evidence/logs"))
    assert not cov.unparsed
    o = next(x for x in obs if x.resource_id == rid)
    assert o.state is state
    assert f"{'email' if '@' in ident else 'user'}:{ident}" in o.identifiers()


def test_log_trace_join_keeps_line_time_and_provenance(tmp_path):
    obs, cov = parse_logs.parse(ctx_for(tmp_path, "service_events_x.log", LOG_KV, captured="2026-09-15T11:59:39Z",
                                        rel="evidence/logs"))
    (o,) = obs
    assert o.source_time == "2026-09-15T08:51:57Z" and o.capture_time == "2026-09-15T11:59:39Z"
    assert o.fields["joined_from"].endswith("service_events_x.log:1")   # L2 tier is auditable
    assert cov.units == 3 and cov.observations == 1 and sum(cov.explained.values()) == 2


def test_log_analytics_state_ignores_joined_key(tmp_path):
    obs, _ = parse_logs.parse(ctx_for(tmp_path, "operations_stream_x.log", LOG_PIPE, rel="evidence/logs"))
    o = next(x for x in obs if x.resource_id == "analytics_257")
    assert o.state is ObservedState.ANONYMIZED       # direct_identifiers="0", email/phone null


def test_log_unknown_event_and_bad_framing_are_unparsed(tmp_path):
    text = LOG_KV + "2026-09-15T09:00:00Z level=INFO service=search_service event=brand_new_event resource_id=search_1\n" \
                    "garbage without timestamp\n"
    _, cov = parse_logs.parse(ctx_for(tmp_path, "service_events_x.log", text, rel="evidence/logs"))
    assert len(cov.unparsed) == 2


# --- activity / audit CSV -----------------------------------------------------------------------------

def test_activity_rows_are_claims(tmp_path):
    p = tmp_path / "system_activity.csv"
    p.write_text(
        "activity_id,event_time,event_type,source_system,target_system,resource_id,reported_result,details\n"
        "activity_3814,2026-09-12T12:00:00Z,DELETE_RECORD,deletion_worker,search_service,search_052,FAILED,Deletion worker stopped after the target system returned an error. Target resource: search_052.\n"
        "activity_3801,2026-09-12T11:00:00Z,DELETE_RECORD,deletion_worker,account_service,account_4248,SUCCESS,Deletion worker reported the requested operation as completed. Target resource: account_4248.\n"
        "activity_3817,2026-09-12T12:05:00Z,CHECK_DATA_FLOW,deletion_worker,integration_service,data_flow_9522,SUCCESS,Connector status check confirmed that data flow data_flow_9522 remains enabled.\n"
        "activity_4000,2026-09-26T11:07:00Z,LINK_RESOURCE_IDENTITY,data_catalog,account_service,account_5762,SUCCESS,Data catalog linked account_5762 (account_5762) to Haruka.S1838@zoho.com and user_11.\n",
        encoding="utf-8")
    obs, cov = parse_activity.parse_activity(p)
    by = {o.source_id: o for o in obs}
    assert all(o.is_claim and o.source_kind == "activity" for o in obs)
    assert by["activity_3814"].state is ObservedState.UNKNOWN          # FAILED proves nothing
    assert by["activity_3801"].state is ObservedState.ABSENT           # SUCCESS claims ABSENT, still a claim
    assert by["activity_3817"].state is ObservedState.ENABLED          # SUCCESS that means "still enabled"
    assert by["activity_4000"].emails == ("haruka.s1838@zoho.com",) and by["activity_4000"].user_ids == ("user_11",)
    assert cov.observations == 4 and not cov.unparsed


def test_audit_log_keeps_old_and_new_values(tmp_path):
    p = tmp_path / "user_audit_log.csv"
    p.write_text("audit_id,user_id,event_time,field_name,old_value,new_value\n"
                 "audit_01,user_485,2024-12-14T16:31:44Z,phone,+33 6 24 34 80 16,+33 6 63 29 68 28\n"
                 "audit_283,user_12,2026-01-02T00:00:00Z,email_hash," + "a" * 64 + "," + "b" * 64 + "\n",
                 encoding="utf-8")
    obs, cov = parse_activity.parse_audit_log(p)
    assert obs[0].source_kind == "audit" and obs[0].phones == ("33624348016", "33663296828")
    assert obs[0].fields["old"] == "33624348016"
    assert obs[1].email_hashes == ("a" * 64, "b" * 64) and not cov.unparsed


# --- registry and index ---------------------------------------------------------------------------------

def test_registry_stops_on_unknown_extension_and_zero_observations(tmp_path):
    ds = tmp_path / "dataset"
    (ds / "evidence").mkdir(parents=True)
    (ds / "evidence" / "a.xml").write_text("<x/>", encoding="utf-8")
    (ds / "evidence_files.csv").write_text("file_id,file_path,origin,captured_at\n"
                                           "evidence_1,evidence/a.xml,o,2026-01-01T00:00:00Z\n", encoding="utf-8")
    with pytest.raises(ParseError, match="no parser for extension"):
        registry.build(ds)
    (ds / "evidence" / "a.xml").unlink()
    (ds / "evidence" / "empty.log").write_text("", encoding="utf-8")
    (ds / "evidence_files.csv").write_text("file_id,file_path,origin,captured_at\n"
                                           "evidence_1,evidence/empty.log,o,2026-01-01T00:00:00Z\n", encoding="utf-8")
    (ds / "system_activity.csv").write_text("activity_id,event_time,event_type,source_system,target_system,resource_id,reported_result,details\n", encoding="utf-8")
    (ds / "user_audit_log.csv").write_text("audit_id,user_id,event_time,field_name,old_value,new_value\n", encoding="utf-8")
    with pytest.raises(ParseError, match="zero observations"):
        registry.build(ds)


def test_pending_files_are_registered_not_parsed(tmp_path):
    ds = tmp_path / "dataset"
    (ds / "evidence").mkdir(parents=True)
    (ds / "evidence" / "s.png").write_bytes(b"\x89PNG")
    (ds / "evidence" / "ok.txt").write_text(HANDOVER, encoding="utf-8")
    (ds / "evidence_files.csv").write_text("file_id,file_path,origin,captured_at\n"
                                           "evidence_1,evidence/s.png,o,2026-01-01T00:00:00Z\n"
                                           "evidence_2,evidence/ok.txt,o,2026-10-01T12:00:00Z\n", encoding="utf-8")
    (ds / "system_activity.csv").write_text("activity_id,event_time,event_type,source_system,target_system,resource_id,reported_result,details\n"
                                            "activity_1,2026-01-01T00:00:00Z,SYNC_RECORD,a,b,search_1,SUCCESS,x\n", encoding="utf-8")
    (ds / "user_audit_log.csv").write_text("audit_id,user_id,event_time,field_name,old_value,new_value\n"
                                           "audit_1,user_1,2026-01-01T00:00:00Z,phone,+33 6 24 34 80 16,+33 6 63 29 68 28\n", encoding="utf-8")
    obs, reports, pending = registry.build(ds)
    assert [p.file_id for p in pending] == ["evidence_1"] and len(pending[0].sha256) == 64
    assert all(o.source_id != "evidence_1" for o in obs)


def test_index_lookup_by_identifier_and_resource(tmp_path):
    obs, _ = parse_text.parse(ctx_for(tmp_path, "h.txt", HANDOVER, file_id="evidence_03"))
    idx = ObservationIndex(obs)
    assert [o.resource_id for o in idx.mentioning("Choi.Jihoon94@gmail.com")] == ["account_1810"]
    assert [o.resource_id for o in idx.mentioning("user_39")] == ["backup_706"]
    assert idx.for_resource("data_flow_9522")[0].state is ObservedState.ENABLED
    with pytest.raises(ValueError):
        idx.mentioning("not an identifier")
