"""The two CSV streams that are not under ``evidence/``: ``system_activity.csv`` and
``user_audit_log.csv``. They are cited by ``activity_id`` / ``audit_id`` instead of ``file_id``.

``system_activity`` rows are **claims** (AGENTS.md 6.6): ``is_claim=True`` on every one. A claimed
state is only filled in for the unambiguous SUCCESS cases below, and ``raw_state`` always keeps the
literal ``EVENT/RESULT``. FAILED and PARTIAL rows get ``UNKNOWN``: the workflow admitting failure
does not prove the record is still there either (a sample case: DELETE FAILED, yet the readback is 404).

``user_audit_log`` rows are identity history (old and new email / hash / phone). They are not
state evidence, but they are citable ids and they are how a historical identifier is recovered
(T5), so the index carries them as ``IDENTITY_CHANGE`` observations.
"""
import csv
import re
from pathlib import Path

from evidence.common import Coverage
from evidence.schema import Identifiers, Observation, ObservedState, norm_email, norm_hash, norm_phone

P_ACT, P_AUD = "activity_csv", "audit_csv"

# event_type -> state it *claims* when it reports SUCCESS. None = the event carries no state claim.
CLAIMED = {
    "DELETE_RECORD": ObservedState.ABSENT,
    "REDACT_RECORD": ObservedState.REDACTED,
    "ANONYMIZE_RECORD": ObservedState.ANONYMIZED,
    "DISABLE_DATA_FLOW": ObservedState.DISABLED,
    "BLOCK_RESTORE": ObservedState.RESTORE_BLOCKED,
    "RETAIN_RECORD": ObservedState.PRESENT,
    "CHECK_DATA_FLOW": None,        # decided by the details sentence, see below
    "CHECK_RESTORE_ACCESS": None,   # same
    "UPDATE_RECORD": None, "SYNC_RECORD": None, "INDEX_RECORD": None, "SEND_EMAIL": None,
    "REFRESH_CACHE": None, "CREATE_EXPORT": None, "LINK_RESOURCE_IDENTITY": None,
    "CLASSIFY_REQUEST": None, "RESTORE_BACKUP": None,
}
RESOURCE_IN_TEXT = re.compile(r"\b(?:account|search|support|analytics|export|backup|data_flow|audit_record|"
                              r"tombstone|legal_hold|marketing|object)_\d+\b")


def _claimed_state(event, result, details):
    if result != "SUCCESS":
        return ObservedState.UNKNOWN
    if event == "CHECK_DATA_FLOW":
        return ObservedState.ENABLED if "remains enabled" in details else ObservedState.UNKNOWN
    if event == "CHECK_RESTORE_ACCESS":
        return ObservedState.RESTORE_ALLOWED if "can still be restored" in details else ObservedState.UNKNOWN
    return CLAIMED[event] or ObservedState.UNKNOWN


def parse_activity(path: Path):
    cov = Coverage(units_label="rows")
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):  # line 1 is the header
            cov.units += 1
            ref = f"{path.name}:{n}"
            event, result = row["event_type"], row["reported_result"]
            if event not in CLAIMED:
                cov.fail(ref, f"unknown event_type {event!r}")
                continue
            if result not in ("SUCCESS", "FAILED", "PARTIAL"):
                cov.fail(ref, f"unknown reported_result {result!r}")
                continue
            ids = Identifiers().add_from_text(row["details"])
            linked = sorted(set(RESOURCE_IN_TEXT.findall(row["details"])))
            out.append(Observation(
                source_id=row["activity_id"], source_kind="activity", parser=P_ACT, line_ref=ref,
                source_time=row["event_time"], capture_time=row["event_time"], system_id=row["target_system"],
                resource_id=row["resource_id"], record_type=event,
                state=_claimed_state(event, result, row["details"]), raw_state=f"{event}/{result}", is_claim=True,
                fields={"source_system": row["source_system"], "reported_result": result,
                        "details": row["details"], "details_resource_ids": linked},
                **ids.kwargs()))
            cov.emit()
    return out, cov


_NORMALISER = {"email": norm_email, "email_hash": norm_hash, "phone": norm_phone}


def parse_audit_log(path: Path):
    cov = Coverage(units_label="rows")
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            cov.units += 1
            ref = f"{path.name}:{n}"
            field = row["field_name"]
            if field not in _NORMALISER:
                cov.fail(ref, f"unknown field_name {field!r}")
                continue
            old, new = _NORMALISER[field](row["old_value"]), _NORMALISER[field](row["new_value"])
            ids = Identifiers().add_user(row["user_id"])
            adder = {"email": ids.add_email, "email_hash": ids.add_hash, "phone": ids.add_phone}[field]
            adder(row["old_value"]); adder(row["new_value"])
            if not ids.users or old is None:
                cov.fail(ref, "audit row without a user_id or old_value")
                continue
            out.append(Observation(
                source_id=row["audit_id"], source_kind="audit", parser=P_AUD, line_ref=ref,
                source_time=row["event_time"], capture_time=row["event_time"], system_id="user_audit_log",
                record_type="IDENTITY_CHANGE", fields={"field_name": field, "old": old, "new": new},
                **ids.kwargs()))
            cov.emit()
    return out, cov
