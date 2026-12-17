"""JSON evidence: snapshot bundles, service resource exports, ledger-style record lists and the two
flat collection files (analytics report, export jobs).

A unit here is one JSON record (or one empty container). Time handling follows Q2: a record's own
time (``recorded_at`` / ``observed_at``) is its ``source_time``; the snapshot/file time is only the
fallback, because evidence_02 holds snapshots days older than its export time (T2).
"""
import json

from evidence.common import (Coverage, FileContext, ParseError, ledger_observation,
                             record_observation, add_record_identifiers)
from evidence.schema import Identifiers, Observation, ObservedState, state_for_record

P = "json"


def parse(ctx: FileContext):
    try:
        doc = json.loads(ctx.abs_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ParseError(f"{ctx.path}: invalid JSON ({e})") from e
    cov = Coverage(units_label="records")
    if "snapshots" in doc:
        obs = _bundle(doc, ctx, cov)
    elif "service_exports" in doc:
        obs = _service_export(doc, ctx, cov)
    elif "record_count" in doc and "records" in doc:
        obs = _ledger(doc, ctx, cov)
    elif "collection" in doc and "records" in doc:
        obs = _flat(doc, ctx, cov)
    else:
        raise ParseError(f"{ctx.path}: unknown JSON layout, top-level keys {sorted(doc)}")
    return obs, cov


def _empty(ctx, cov, ref, system_id, collection, time, snapshot=False) -> Observation:
    """An empty collection is evidence in itself (a sample COMPLETE case: customer_profiles ``records: []`` proves
    no profile existed at that moment), so it becomes an observation instead of a skip."""
    cov.units += 1
    return Observation(source_id=ctx.file_id, source_kind="file", parser=P, line_ref=ref,
                       source_time=time, capture_time=ctx.captured_at, system_id=system_id,
                       record_type="COLLECTION_EMPTY", snapshot_time=time if snapshot else None,
                       fields={"collection": collection})


def _bundle(doc, ctx, cov):
    out = []
    for si, snap in enumerate(doc["snapshots"]):
        base = f"{ctx.path}#/snapshots/{si}"
        store, coll, snap_time = snap["data_store"], snap["collection"], snap["captured_at"]
        if not snap["records"]:
            out.append(_empty(ctx, cov, base, store, coll, snap_time, snapshot=coll != "operational_record_history"))
            cov.emit()
            continue
        for ri, rec in enumerate(snap["records"]):
            cov.units += 1
            ref = f"{base}/records/{ri}"
            if coll == "operational_record_history":
                # data_store here is the *reporting* service; the record's own ``system`` is the subject system.
                out.append(ledger_observation(rec=rec, ctx=ctx, source_time=rec["recorded_at"],
                                              line_ref=ref, parser=P, subject_key="lookup_value"))
            else:
                out.append(record_observation(rec=rec, system_id=store, collection=coll, ctx=ctx,
                                              source_time=snap_time, line_ref=ref, parser=P,
                                              extra={"snapshot_captured_at": snap_time},
                                              snapshot_time=snap_time))
            cov.emit()
    return out


def _ledger(doc, ctx, cov):
    out = []
    for ri, rec in enumerate(doc["records"]):
        cov.units += 1
        out.append(ledger_observation(rec=rec, ctx=ctx, source_time=rec["recorded_at"],
                                      line_ref=f"{ctx.path}#/records/{ri}", parser=P))
        cov.emit()
    if doc["record_count"] != len(doc["records"]):
        cov.fail(ctx.path, f"record_count {doc['record_count']} != {len(doc['records'])} records")
    return out


# flat collection files name their own collection; the system is implied by it.
_FLAT_SYSTEM = {"customer_analytics_reports": "analytics_platform", "customer_export_jobs": "export_service"}


def _flat(doc, ctx, cov):
    coll = doc["collection"]
    if coll not in _FLAT_SYSTEM:
        raise ParseError(f"{ctx.path}: unknown flat collection {coll!r}")
    out = []
    for ri, rec in enumerate(doc["records"]):
        cov.units += 1
        out.append(record_observation(rec=rec, system_id=_FLAT_SYSTEM[coll], collection=coll, ctx=ctx,
                                      source_time=doc["captured_at"], line_ref=f"{ctx.path}#/records/{ri}",
                                      parser=P))
        cov.emit()
    if not doc["records"]:
        out.append(_empty(ctx, cov, ctx.path, _FLAT_SYSTEM[coll], coll, doc["captured_at"]))
        cov.emit()
    return out


# (system, list key) -> (record_type, how to read it). Closed list: a new list key is a ParseError.
_SERVICE_LISTS = {
    ("account_service", "profile_lookups"): "USER_PROFILE",
    ("analytics_platform", "profiles"): "ANALYTICS_PROFILE",
    ("backup_service", "restore_entries"): "BACKUP_ARCHIVE",
    ("export_service", "exports"): "USER_EXPORT",
    ("integration_service", "connectors"): "DATA_FLOW",
    ("search_service", "index_queries"): "SEARCH_INDEX_ENTRY",
    ("security_service", "audit_records"): "SECURITY_AUDIT_LOG",
    ("support_platform", "tickets"): "SUPPORT_MESSAGE",
}


def _service_export(doc, ctx, cov):
    out = []
    for system, lists in doc["service_exports"].items():
        for key, rows in lists.items():
            if (system, key) not in _SERVICE_LISTS:
                raise ParseError(f"{ctx.path}: unknown service export list {system}.{key}")
            rtype = _SERVICE_LISTS[(system, key)]
            for ri, rec in enumerate(rows):
                cov.units += 1
                ref = f"{ctx.path}#/service_exports/{system}/{key}/{ri}"
                made = _service_row(rtype, system, rec, ctx, ref)
                out.extend(made)
                cov.emit(len(made))
    return out


def _service_row(rtype, system, rec, ctx, ref):
    t, rid = rec["observed_at"], rec["resource_id"]
    ids = add_record_identifiers(Identifiers(), rec)
    fields, raw = {}, None
    if rtype == "USER_PROFILE":
        # HTTP status is the state; a 200 whose profile fields were all nulled is still a *present* record.
        status = rec["status_code"]
        state = ObservedState.PRESENT if status == 200 else ObservedState.ABSENT if status == 404 else None
        if state is None:
            raise ParseError(f"{ref}: unexpected status_code {status}")
        raw = str(status)
    elif rtype == "DATA_FLOW":
        state = ObservedState.ENABLED if rec["enabled"] else ObservedState.DISABLED
        raw = f"enabled={rec['enabled']}"
        fields = {"enabled": rec["enabled"], "connector_name": rec["connector_name"],
                  "last_delivery_status": rec["last_delivery_status"]}
    elif rtype == "BACKUP_ARCHIVE":
        state = ObservedState.RESTORE_ALLOWED if rec["restore_allowed"] else ObservedState.RESTORE_BLOCKED
        raw = f"restore_allowed={rec['restore_allowed']}"
        fields = {"restore_allowed": rec["restore_allowed"]}
    elif rtype == "SEARCH_INDEX_ENTRY":
        return _search_rows(rec, ctx, ref, system)
    else:
        state, basis = state_for_record(rtype, ids)
        fields = {"state_basis": basis}
        if rtype == "SECURITY_AUDIT_LOG":
            fields.update(event_code=rec["event_code"], retention_until=rec["retention_until"])
    return [Observation(source_id=ctx.file_id, source_kind="file", parser=P, line_ref=ref, source_time=t,
                        capture_time=ctx.captured_at, system_id=system, resource_id=rid, record_type=rtype,
                        state=state, raw_state=raw, fields=fields, **ids.kwargs())]


def _search_rows(rec, ctx, ref, system):
    """One index query: a hit document is a PRESENT search entry, no hit is ABSENT. The query string
    is an identifier of the subject asked about."""
    t = rec["observed_at"]
    docs = rec["hits"]["documents"]
    out = []
    for di, doc in enumerate(docs):
        ids = add_record_identifiers(Identifiers(), doc).add_any(rec["query"])
        out.append(Observation(
            source_id=ctx.file_id, source_kind="file", parser=P, line_ref=f"{ref}/hits/{di}", source_time=t,
            capture_time=ctx.captured_at, system_id=system, resource_id=doc["resource_id"],
            record_type="SEARCH_INDEX_ENTRY", state=ObservedState.PRESENT, raw_state=f"hits={rec['hits']['total']}",
            fields={"query": rec["query"]}, **ids.kwargs()))
    if not docs:
        ids = Identifiers().add_any(rec["query"])
        out.append(Observation(
            source_id=ctx.file_id, source_kind="file", parser=P, line_ref=ref, source_time=t,
            capture_time=ctx.captured_at, system_id=system, resource_id=rec["resource_id"],
            record_type="SEARCH_INDEX_ENTRY", state=ObservedState.ABSENT, raw_state="hits=0",
            fields={"query": rec["query"]}, **ids.kwargs()))
    return out
