"""All log evidence (26 files, six framings, one event vocabulary).

Layer 1, *framing*: the files differ only in how a line is wrapped (key=value, JSON, RFC-5424-ish
syslog, ``[LEVEL] [svc] [trace] event:``, pipe-separated, cloud-runtime ``message="..."``). Each
framing is reduced to ``(time, service, trace_id, event, attrs)`` by ``frame_line``.

Layer 2, *events*: every event name must be classified exactly once as
  * STARTED   - a ``*_started`` line. It carries the subject key (``lookup_key``, ``match_key``,
                ``scan_key``, ``subject_key``, ``subject_ref``, ``owner_key``) that the matching
                ``*_completed`` line does not repeat. Joined by ``trace_id`` (D3 tier L2).
  * OBSERVE   - a line that states the state of a resource: emits an Observation.
  * NOISE     - infrastructure chatter with no subject or resource state (named reason below).
An event in none of the three is an *unparsed* line, which the registry turns into a hard error,
so a new log event can never be ignored by accident.

Time: ``source_time`` is the line's own timestamp, not the file's capture time (T2: lines can
predate the file's ``captured_at`` by days).

Join rule: the keys of the *latest* ``*_started`` line of the same ``trace_id`` before the
observation are attached as identifiers. The line that supplied them is stored in
``fields['joined_from']`` so every inferred link is traceable (the interview asks "why this user?").
"""
import json
import re

from evidence.common import Coverage, FileContext, ParseError, add_record_identifiers
from evidence.schema import Identifiers, Observation, ObservedState, is_placeholder, state_for_record

P = "log"

KV = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (.*)$")
SYSLOG = re.compile(r"<\d+>1 (\S+) (\S+) (\S+) - - (.*)$")
BRACKET = re.compile(r"\[(\w+)\] \[([^\]]+)\] \[([^\]]+)\] (\w+): (.*)$")
CLOUD = re.compile(r'requestId=(\S+) level=(\w+) function=(\S+) message=(".*")$')


def _kvs(s: str) -> dict:
    out = {}
    for k, v in KV.findall(s):
        out[k] = json.loads(v) if v.startswith('"') else v
    return out


def frame_line(fname: str, line: str):
    """-> (time, service, trace_id, event, attrs). Raises ValueError when the line does not match
    the framing its file name promises."""
    m = TS.match(line)
    if not m:
        raise ValueError("no leading timestamp")
    ts, rest = m.groups()
    if fname.startswith("structured_"):
        d = json.loads(rest)
        return ts, d.get("service"), d.get("trace_id"), d["event"], d
    if fname.startswith("syslog_"):
        m2 = SYSLOG.match(rest)
        if not m2:
            raise ValueError("not syslog framing")
        a = _kvs(m2.group(4))
        return ts, m2.group(2), m2.group(3), a["event"], a
    if fname.startswith("application_"):
        m2 = BRACKET.match(rest)
        if not m2:
            raise ValueError("not bracket framing")
        return ts, m2.group(2), m2.group(3), m2.group(4), _kvs(m2.group(5))
    if fname.startswith("operations_"):
        p = [x.strip() for x in rest.split(" | ", 4)]
        if len(p) != 5:
            raise ValueError("not pipe framing")
        return ts, p[1], p[2], p[3], _kvs(p[4])
    if fname.startswith("cloud_"):
        m2 = CLOUD.match(rest)
        if not m2:
            raise ValueError("not cloud-runtime framing")
        a = _kvs(json.loads(m2.group(4)))
        return ts, m2.group(3), m2.group(1), a["event"], a
    a = _kvs(rest)  # service_events_*, resource_lookup_trace_*, notification_*, search_index_*, support_replica
    return ts, a.get("service"), a.get("trace_id"), a["event"], a


# --- event classification -----------------------------------------------------------------------

NOISE = {  # event -> why it is safe to ignore
    "cache_lookup": "cache miss chatter", "connection_acquired": "connection pool chatter",
    "dependency_retry": "retry chatter", "dependency_recovered": "retry chatter",
    "certificate_checked": "host housekeeping", "checkpoint_saved": "host housekeeping",
    "slow_call_rate": "host housekeeping", "cache_refresh": "host housekeeping",
    "disk_latency": "host housekeeping", "telemetry_flushed": "host housekeeping",
    "flag_snapshot_loaded": "host housekeeping", "connection_pool_pressure": "host housekeeping",
    "properties_reloaded": "host housekeeping", "lease_renewed": "host housekeeping",
    "lease_extended": "host housekeeping", "consumer_lag": "host housekeeping",
    "timer_tick": "host housekeeping", "pool_sample": "host housekeeping",
    "delivery_abandoned": "status-page webhook failure, no subject",
    "export_started": "log-export envelope", "export_completed": "log-export envelope",
    "batch_started": "replica batch envelope",
    "thumbnail_failed": "preview failure: names a resource but states neither identity nor state",
}
RESOURCE_LIKE = re.compile(r"^[a-z_]+_\d+$")
STARTED_KEYS = ("lookup_key", "match_key", "scan_key", "subject_key", "subject_ref", "owner_key")


def _b(v) -> bool:
    if str(v).lower() in ("true", "1"):
        return True
    if str(v).lower() in ("false", "0"):
        return False
    raise ValueError(f"not a boolean: {v!r}")


def _present(a, n=None):
    return ObservedState.PRESENT


def _spec(rtype, state_fn, raw_keys=(), system=None):
    return dict(rtype=rtype, state=state_fn, raw=raw_keys, system=system)


def _support(a, ids):
    return state_for_record("SUPPORT_MESSAGE", ids)[0]


def _http(a, ids):
    s, rows = int(a["http_status"]), int(a["rows"])
    if s == 200 and rows >= 1:
        return ObservedState.PRESENT
    if s == 404 and rows == 0:
        return ObservedState.ABSENT
    raise ValueError(f"inconsistent http_status={s} rows={rows}")


def _rows_present(a, ids):
    return ObservedState.PRESENT if int(a["rows"]) >= 1 else ObservedState.ABSENT


def _hit(a, ids):
    if a["result"] == "hit":
        return ObservedState.PRESENT
    if a["result"] in ("miss", "no_hit"):
        return ObservedState.ABSENT
    raise ValueError(f"unknown index result {a['result']!r}")


def _enabled(a, ids):
    return ObservedState.ENABLED if _b(a["enabled"]) else ObservedState.DISABLED


def _restore_allowed(a, ids):
    return ObservedState.RESTORE_ALLOWED if _b(a["restore_allowed"]) else ObservedState.RESTORE_BLOCKED


def _restore_candidate(a, ids):
    # A candidate that is eligible and not deletion-blocked can be restored (T8: restore risk).
    return (ObservedState.RESTORE_ALLOWED if _b(a["eligible"]) and not _b(a["deletion_block"])
            else ObservedState.RESTORE_BLOCKED)


def _restore_decision(a, ids):
    if a["decision"] == "deny":
        return ObservedState.RESTORE_BLOCKED
    if a["decision"] == "allow":
        return ObservedState.RESTORE_ALLOWED
    raise ValueError(f"unknown restore decision {a['decision']!r}")


def _identified(a, ids):
    return ObservedState.PRESENT if int(a["direct_identifiers"]) > 0 else ObservedState.ANONYMIZED


def _analytics_from_ids(a, ids):
    return state_for_record("ANALYTICS_PROFILE", ids)[0]


def _available(a, ids):
    return ObservedState.PRESENT if _b(a["available"]) else ObservedState.ABSENT


def _label(a, ids):
    from evidence.schema import state_from_label
    return state_from_label(a["record_type"], a["result"])


# event -> spec. ``raw`` lists the attribute(s) quoted into raw_state; ``fields`` the extras kept.
OBSERVE = {
    "profile_lookup_completed": (_spec("USER_PROFILE", _http, ("http_status",), "account_service"), ()),
    "index_query_completed": (_spec("SEARCH_INDEX_ENTRY", _hit, ("result",), "search_service"), ("index",)),
    "analytics_identity_scan": (_spec("ANALYTICS_PROFILE", _identified, ("direct_identifiers",)), ("detector",)),
    "analytics_profile_read": (_spec("ANALYTICS_PROFILE", _identified, ("direct_identifiers",)), ()),
    "analytics_profile_read_completed": (_spec("ANALYTICS_PROFILE", _analytics_from_ids), ("audience_cohort",)),
    # a contact lookup with email_opt_in is a marketing contact, not an analytics profile (T12/Q8)
    "contact_lookup_completed": (_spec("MARKETING_PROFILE", _rows_present, ("rows",), "analytics_platform"),
                                 ("email_opt_in",)),
    "restore_policy_read_completed": (_spec("BACKUP_ARCHIVE", _restore_allowed, ("restore_allowed",)),
                                      ("archive_present", "archive_key")),
    "restore_candidate_evaluated": (_spec("BACKUP_ARCHIVE", _restore_candidate, ("eligible", "deletion_block")), ()),
    "restore_authorization_completed": (_spec("BACKUP_ARCHIVE", _restore_decision, ("decision",)), ("policy",)),
    "export_download_check_completed": (_spec("USER_EXPORT", _available, ("available",)), ("file",)),
    "export_metadata_read_completed": (_spec("USER_EXPORT", _available, ("available",)), ("object_key",)),
    "connector_config_loaded": (_spec("DATA_FLOW", _enabled, ("enabled",)), ("scheduler_registered",)),
    "connector_heartbeat": (_spec("DATA_FLOW", _enabled, ("enabled",)), ("scheduler_registered", "last_run")),
    "connector_config_read_completed": (_spec("DATA_FLOW", _enabled, ("enabled",)),
                                        ("last_delivery_status", "connector_name")),
    "retained_order_loaded": (_spec("LEGAL_HOLD_RECORD", _present, ("access",)), ("reason", "access")),
    "audit_record_read_completed": (_spec("SECURITY_AUDIT_LOG", _rows_present, ("rows",)),
                                    ("event_code", "retention_until", "integrity_check")),
    "attachment_pii_scan": (_spec("SUPPORT_ATTACHMENT", _present, ("detector",)), ("file", "detector")),
    "message_pii_scan": (_spec("SUPPORT_MESSAGE", _present, ("detector",)), ("detector",)),
    "message_read": (_spec("SUPPORT_MESSAGE", _present), ()),
    "support_ticket_read_completed": (_spec("SUPPORT_MESSAGE", _support), ()),
    # support_replica: the category of a replicated contact row is decided later; keep it structural
    "contact_query_completed": (_spec("SUPPORT_CONTACT", _rows_present, ("rows",), "support_platform"), ("source",)),
    "deletion_marker_check": (_spec("SUPPORT_CONTACT", _present, ("marker_found",), "support_platform"),
                              ("marker_found", "last_write")),
    "record_lookup": (_spec(None, _label, ("result",)), ("seq",)),
}


def parse(ctx: FileContext):
    cov = Coverage(units_label="lines")
    out = []
    keys_by_trace = {}   # trace_id -> (joined_from line number, Identifiers)
    for n, line in enumerate(ctx.abs_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue  # trailing blank lines are not units
        cov.units += 1
        ref = f"{ctx.path}:{n}"
        try:
            ts, service, trace, event, a = frame_line(ctx.name, line)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            cov.fail(ref, f"framing: {e}: {line[:70]!r}")
            continue
        if event in NOISE:
            cov.skip(f"noise: {NOISE[event]}")
            continue
        if event.endswith("_started"):
            ids = Identifiers()
            for k in STARTED_KEYS:
                if k in a:
                    ids.add_any(a[k])
                    if not ids.any() and not is_placeholder(a[k]) and not RESOURCE_LIKE.match(str(a[k])):
                        cov.fail(ref, f"start key {k}={a[k]!r} is neither an identifier nor a resource id")
            if trace:
                keys_by_trace[trace] = (n, ids)
            cov.skip("start line (subject key joined by trace_id)")
            continue
        if event not in OBSERVE:
            cov.fail(ref, f"unclassified event {event!r} from {service}")
            continue
        try:
            out.append(_observation(ctx, ref, ts, service, trace, event, a, keys_by_trace.get(trace)))
            cov.emit()
        except (ValueError, KeyError) as e:
            cov.fail(ref, f"{event}: {type(e).__name__}: {e}")
    return out, cov


def _observation(ctx, ref, ts, service, trace, event, a, joined):
    spec, extra_keys = OBSERVE[event]
    ids = add_record_identifiers(Identifiers(), a)
    own = add_record_identifiers(Identifiers(), a)   # state must come from the line itself, not the joined key
    fields = {k: a[k] for k in extra_keys if k in a}
    if joined:
        ids.users |= joined[1].users; ids.emails |= joined[1].emails; ids.hashes |= joined[1].hashes; ids.phones |= joined[1].phones
        fields["joined_from"] = f"{ctx.path}:{joined[0]}"
    if trace:
        fields["trace_id"] = trace
    if "resource_id" not in a:
        raise KeyError("resource_id")
    rtype = spec["rtype"] or a["record_type"]
    system = a["system"] if event == "record_lookup" else (spec["system"] or service)
    state = spec["state"](a, own)
    raw = ",".join(f"{k}={a[k]}" for k in spec["raw"]) or None
    if event == "record_lookup":
        # the log itself names the subject in subject_reference
        ids.add_any(a.get("subject_reference"))
    return Observation(
        source_id=ctx.file_id, source_kind="file", parser=P, line_ref=ref, source_time=ts,
        capture_time=ctx.captured_at, system_id=system, resource_id=a["resource_id"], record_type=rtype,
        state=state, raw_state=raw, fields=fields, **ids.kwargs())
