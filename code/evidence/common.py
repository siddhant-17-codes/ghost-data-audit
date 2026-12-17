"""Shared plumbing for the format parsers: the per-file context, the coverage ledger and the
shared record-to-Observation mapping used by both JSON bundles and JSON-in-SQL replica rows.

Fail-loudly design (D3, Siddhant): a parser never skips silently. Every unit it reads (a line, a
JSON record, a SQL row) ends in exactly one of three buckets, and the registry prints them:
  * ``observations``  - at least one Observation emitted for it,
  * ``explained``     - recognised and deliberately ignored, with a *named reason* (log noise such
                        as ``cache_lookup``; a container with no rows),
  * ``unparsed``      - anything else. The registry turns any unparsed unit into a hard error.
"""
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from evidence.schema import (Identifiers, Observation, ObservedState, state_for_record,
                             state_from_label)


class ParseError(Exception):
    """A file or unit that no parser can explain. Stops the run (never guessed around)."""


@dataclass(frozen=True)
class FileContext:
    file_id: str
    path: str               # as in the manifest, e.g. "evidence/logs/x.log"
    abs_path: Path
    captured_at: str        # manifest captured_at: the citation cutoff
    origin: str

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class Coverage:
    units_label: str = "lines"          # what a "unit" is for this parser
    units: int = 0
    observations: int = 0
    explained: Counter = field(default_factory=Counter)   # reason -> units
    unparsed: list = field(default_factory=list)          # (line_ref, reason)

    def emit(self, n: int = 1):
        self.observations += n

    def skip(self, reason: str):
        self.explained[reason] += 1

    def fail(self, ref: str, reason: str):
        self.unparsed.append((ref, reason))


# --- collection records shared by snapshot bundles and replica SQL ---------------------------------

# collection name -> deletion_rules data_category. One explicit table (Q8): the category comes from
# what the record *is*, never from a guess about the system.
COLLECTION_TYPE = {
    "customer_profiles": "USER_PROFILE",
    "deleted_customer_references": "ACCOUNT_TOMBSTONE",
    "security_audit_events": "SECURITY_AUDIT_LOG",
    "customer_analytics_reports": "ANALYTICS_PROFILE",
    "backup_catalog": "BACKUP_ARCHIVE",
    "customer_export_jobs": "USER_EXPORT",
    "connector_configurations": "DATA_FLOW",
    "customer_search_documents": "SEARCH_INDEX_ENTRY",
    "support_conversations": "SUPPORT_MESSAGE",
    "ticket_attachments": "SUPPORT_ATTACHMENT",
    "retained_order_records": "LEGAL_HOLD_RECORD",
}

# field name -> identifier kind. Anything not listed here is not an identifier (metrics,
# recent_activity, archive_path ...), so decoy-looking text in them can never create a link.
_EMAIL_KEYS = {"email", "owner_email", "customer_email", "requester_email", "uploaded_by"}
_PHONE_KEYS = {"phone", "owner_phone", "requester_phone"}
_NAME_KEYS = {"name", "full_name", "display_name", "requester_name"}
_ANY_KEYS = {"customer_reference", "user_id", "subject_reference", "subject_ref", "subject_selector",
             "lookup_value", "lookup_key", "owner_key", "correlation_key", "match_key", "scan_key",
             "subject_key"}
_HASH_KEYS = {"email_hash"}
_TEXT_KEYS = {"message_text", "message_excerpt", "matched_value"}
_NESTED_KEYS = {"document", "profile"}


def add_record_identifiers(ids: Identifiers, rec: dict) -> Identifiers:
    for k, v in rec.items():
        if k in _EMAIL_KEYS:
            ids.add_email(v)
        elif k in _PHONE_KEYS:
            ids.add_phone(v)
        elif k in _NAME_KEYS:
            ids.add_name(v)
        elif k in _HASH_KEYS:
            ids.add_hash(v)
        elif k in _ANY_KEYS:
            ids.add_any(v)
        elif k in _TEXT_KEYS:
            ids.add_from_text(v)
        elif k in _NESTED_KEYS and isinstance(v, dict):
            add_record_identifiers(ids, v)
    return ids


def record_observation(*, rec: dict, system_id: str, collection: str, ctx: FileContext, source_time: str,
                       line_ref: str, parser: str, db_copy: str = "", extra: Optional[dict] = None,
                       snapshot_time: Optional[str] = None) -> Observation:
    """One stored record (bundle/replica/flat JSON) -> Observation. Raises ParseError on an
    unknown collection so a new record family cannot slip through unnoticed."""
    if collection not in COLLECTION_TYPE:
        raise ParseError(f"{line_ref}: unknown collection {collection!r}")
    rtype = COLLECTION_TYPE[collection]
    ids = add_record_identifiers(Identifiers(), rec)
    fields = dict(extra or {})
    raw = None
    if rtype == "DATA_FLOW":
        state, raw = (ObservedState.ENABLED if rec["enabled"] else ObservedState.DISABLED), f"enabled={rec['enabled']}"
        fields.update(enabled=rec["enabled"], mode=rec.get("mode"), connector_name=rec.get("connector_name"))
    elif rtype == "BACKUP_ARCHIVE":
        allowed = rec["restore_allowed"]
        state = ObservedState.RESTORE_ALLOWED if allowed else ObservedState.RESTORE_BLOCKED
        raw = f"restore_allowed={allowed}"
        fields.update(restore_allowed=allowed)
    else:
        state, basis = state_for_record(rtype, ids)
        fields["state_basis"] = basis
        if rtype == "USER_PROFILE":
            fields["account_status"] = rec.get("account_status")
        if rtype == "ACCOUNT_TOMBSTONE":
            fields["account_status"] = rec.get("account_status")
        if rtype == "SECURITY_AUDIT_LOG":
            fields["event_name"] = rec.get("event_name")
        if rtype == "LEGAL_HOLD_RECORD":
            fields["retained_until"] = rec.get("retained_until")
        if rtype == "USER_EXPORT":
            fields["download_available"] = rec.get("download_available")
    return Observation(
        source_id=ctx.file_id, source_kind="file", parser=parser, line_ref=line_ref,
        source_time=source_time, capture_time=ctx.captured_at, system_id=system_id,
        resource_id=rec["resource_id"], record_type=rtype, db_copy=db_copy, snapshot_time=snapshot_time,
        state=state, raw_state=raw,
        fields={k: v for k, v in fields.items() if v is not None}, **ids.kwargs())


def ledger_observation(*, rec: dict, ctx: FileContext, source_time: str, line_ref: str, parser: str,
                       subject_key: str = "subject_reference") -> Observation:
    """Records that carry their own ``system / record_type / result`` triple (connector, export
    and security ledgers; ``operational_record_history`` snapshots)."""
    rtype = rec["record_type"]
    ids = Identifiers().add_any(rec.get(subject_key)).add_any(rec.get("lookup_value"))
    return Observation(
        source_id=ctx.file_id, source_kind="file", parser=parser, line_ref=line_ref,
        source_time=source_time, capture_time=ctx.captured_at, system_id=rec["system"],
        resource_id=rec["resource_id"], record_type=rtype,
        state=state_from_label(rtype, rec["result"]), raw_state=rec["result"], **ids.kwargs())
