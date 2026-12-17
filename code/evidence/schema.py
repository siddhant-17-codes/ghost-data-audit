"""The one record type every parser emits, plus the identifier normalisation shared by all of them.

Why one schema: linking, state-at-audit_at and citation (D3) must not care whether a fact came
from a SQL replica, a syslog line or the activity stream. Every parser therefore reduces its
source to ``Observation`` and nothing downstream sees raw formats.

Why identifiers are normalised exactly once, here: D3 matches identifiers *exactly* (that is the
decoy defence against ``g.silva76.jr@`` vs ``g.silva76@``). If each parser normalised on its own,
one forgetting to lowercase (evidence_03 has ``CHOI.JIHOON94@GMAIL.COM``) would silently drop
links. Matching later is a plain equality test on the values built by ``Identifiers``.
"""
import re
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

ISO_Z = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")
USER_RE = re.compile(r"^user_\d+$", re.IGNORECASE)
PHONE_SHAPE = re.compile(r"\+?\d[\d ().-]{5,}\d")  # a whole value that is a phone number, e.g. "+81 90 6156 0005"

# Values that mean "there is no value here"; the dataset uses several spellings (T15).
PLACEHOLDERS = {"", "null", "none", "nan", "n/a", "-", "\u2014", "\u2013", "no direct identifier"}


class ObservedState(str, Enum):
    """What the source shows about the record/process itself, independent of any policy."""

    PRESENT = "present"                    # record exists (FOUND, IDENTIFIABLE, hit, HTTP 200 ...)
    ABSENT = "absent"                      # NOT_FOUND, HTTP 404, rows=0 ...
    REDACTED = "redacted"                  # record kept, direct identifiers removed
    ANONYMIZED = "anonymized"              # record kept, unlinked from the user
    ENABLED = "enabled"                    # data flow / connector active
    DISABLED = "disabled"                  # data flow / connector stopped
    RESTORE_ALLOWED = "restore_allowed"    # backup can be restored
    RESTORE_BLOCKED = "restore_blocked"    # backup cannot be restored
    UNKNOWN = "unknown"                    # the source says nothing about state (scope rows, failed claims)


class Observation(BaseModel):
    """One normalised fact. ``is_claim`` separates what a system *says it did* (activity
    ``reported_result``) from what an artefact *shows* (AGENTS.md 6.5/6.6); only observations may
    later establish state."""

    model_config = ConfigDict(frozen=True)

    source_id: str                         # file_id, activity_id or audit_id: the citable id
    source_kind: Literal["file", "activity", "audit"]
    parser: str
    line_ref: str                          # "evidence/x.log:12", "bundle.json#/snapshots/3/records/1", "t.sql:table#rowid"
    source_time: Optional[str] = None      # when the row/line says it was true (record time)
    capture_time: Optional[str] = None     # manifest captured_at: when the artefact existed (citation cutoff)
    system_id: Optional[str] = None
    resource_id: Optional[str] = None
    record_type: Optional[str] = None      # deletion_rules data_category, or a structural kind (SNAPSHOT_SCOPE ...)
    db_copy: str = ""                         # SQL copy: "primary", "read_replica", "replica_eu_west" ... ("" = n/a)
    emails: tuple[str, ...] = ()
    email_hashes: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    user_ids: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    snapshot_time: Optional[str] = None    # set only for rows of a full-table/collection snapshot: when that snapshot
                                           # was taken. Such rows (and empty-table markers) let state.py prove ABSENCE (D6)
    state: ObservedState = ObservedState.UNKNOWN
    raw_state: Optional[str] = None        # the source's own word (FOUND, 404, IDENTIFIABLE, SUCCESS ...)
    is_claim: bool = False
    fields: dict[str, Any] = Field(default_factory=dict)  # leftovers a later phase may need (enabled, retention_until ...)

    @field_validator("source_time", "capture_time", "snapshot_time")
    @classmethod
    def _iso(cls, v):
        # All dataset times are second-resolution UTC "...Z" strings, so string order is time order.
        if v is not None and not ISO_Z.match(v):
            raise ValueError(f"time {v!r} is not YYYY-MM-DDTHH:MM:SSZ")
        return v

    def identifiers(self) -> set[str]:
        """Every identifier as a typed, comparable key: ``email:a@b.c``, ``user:user_5`` ..."""
        out = {f"email:{e}" for e in self.emails}
        out |= {f"hash:{h}" for h in self.email_hashes}
        out |= {f"phone:{p}" for p in self.phones}
        out |= {f"user:{u}" for u in self.user_ids}
        out |= {f"name:{n}" for n in self.names}
        return out


def is_placeholder(value) -> bool:
    return value is None or str(value).strip().lower() in PLACEHOLDERS


def norm_email(value) -> Optional[str]:
    if is_placeholder(value):
        return None
    v = str(value).strip().lower()
    return v if EMAIL_RE.fullmatch(v) else None


def norm_phone(value) -> Optional[str]:
    """Digits only. The leading '+' is dropped as formatting, so '+33 6 24' == '33624'."""
    if is_placeholder(value):
        return None
    digits = re.sub(r"\D", "", str(value))
    return digits if len(digits) >= 6 else None


def norm_hash(value) -> Optional[str]:
    if is_placeholder(value):
        return None
    v = str(value).strip().lower()
    return v if HASH_RE.match(v) else None


def norm_user(value) -> Optional[str]:
    if is_placeholder(value):
        return None
    v = str(value).strip().lower()
    return v if USER_RE.match(v) else None


def norm_name(value) -> Optional[str]:
    if is_placeholder(value):
        return None
    return re.sub(r"\s+", " ", str(value)).strip().casefold() or None


class Identifiers:
    """Collects identifiers from labelled fields or from free text, deduplicated and sorted."""

    def __init__(self):
        self.emails, self.hashes, self.phones, self.users, self.names = set(), set(), set(), set(), set()

    def add_email(self, v):
        if (n := norm_email(v)): self.emails.add(n)
        return self

    def add_hash(self, v):
        if (n := norm_hash(v)): self.hashes.add(n)
        return self

    def add_phone(self, v):
        if (n := norm_phone(v)): self.phones.add(n)
        return self

    def add_user(self, v):
        if (n := norm_user(v)): self.users.add(n)
        return self

    def add_name(self, v):
        if (n := norm_name(v)): self.names.add(n)
        return self

    def add_any(self, v):
        """For fields that may hold an email, a hash or a user_id (lookup_key, subject_reference,
        correlation_key ...): classify by shape. Unrecognised shapes (a resource id such as
        'analytics_257') are ignored on purpose; they are not subject identifiers."""
        if is_placeholder(v):
            return self
        s = str(v).strip()
        if norm_user(s):
            self.add_user(s)
        elif norm_hash(s):
            self.add_hash(s)
        elif norm_email(s):
            self.add_email(s)
        elif PHONE_SHAPE.fullmatch(s):
            self.add_phone(s)
        return self

    def add_from_text(self, text):
        """Pull every email and user_id out of free text (support messages, activity details)."""
        if is_placeholder(text):
            return self
        for m in EMAIL_RE.findall(str(text)):
            self.add_email(m)
        for m in re.findall(r"\buser_\d+\b", str(text), flags=re.IGNORECASE):
            self.add_user(m)
        return self

    def kwargs(self) -> dict:
        return dict(
            emails=tuple(sorted(self.emails)), email_hashes=tuple(sorted(self.hashes)),
            phones=tuple(sorted(self.phones)), user_ids=tuple(sorted(self.users)),
            names=tuple(sorted(self.names)),
        )

    def any(self) -> bool:
        return bool(self.emails or self.hashes or self.phones or self.users or self.names)


# --- state vocabulary shared by every format that carries an explicit label -------------------------

_LABEL_STATE = {
    "FOUND": ObservedState.PRESENT, "IDENTIFIABLE": ObservedState.PRESENT,
    "NOT_FOUND": ObservedState.ABSENT,
    "REDACTED": ObservedState.REDACTED, "ANONYMIZED": ObservedState.ANONYMIZED,
    "DISABLED": ObservedState.DISABLED, "BLOCKED": ObservedState.RESTORE_BLOCKED,
}


def state_from_label(record_type: Optional[str], label: str) -> ObservedState:
    """Map the inventory vocabulary (handover TXT, readback logs, ledger JSON) to ObservedState.
    ACTIVE is ambiguous by itself: on a DATA_FLOW it means the flow runs, on a BACKUP_ARCHIVE it
    means the archive can still be restored."""
    label = label.strip().upper()
    if label == "ACTIVE":
        if record_type == "BACKUP_ARCHIVE":
            return ObservedState.RESTORE_ALLOWED
        return ObservedState.ENABLED
    try:
        return _LABEL_STATE[label]
    except KeyError:
        raise ValueError(f"unknown state label {label!r}") from None


# What "treated" looks like per category. ANALYTICS/TELEMETRY: rule_07/08 say "still attributable to a
# user", so ANY identifier (even a bare user_id) keeps it identifiable. SUPPORT_MESSAGE/ACCOUNT_TOMBSTONE:
# rule_05/15 allow the stable user_id to stay, so only DIRECT identifiers (email, hash, phone, name)
# count. Every other category is simply PRESENT when it exists (profiles are deleted, not redacted;
# audit logs and legal holds are retained as-is).
_ATTRIBUTABLE_ANY = {"ANALYTICS_PROFILE": ObservedState.ANONYMIZED, "PRODUCT_TELEMETRY": ObservedState.ANONYMIZED}
_ATTRIBUTABLE_DIRECT = {"SUPPORT_MESSAGE": ObservedState.REDACTED, "ACCOUNT_TOMBSTONE": ObservedState.REDACTED}


def state_for_record(record_type: Optional[str], ids: "Identifiers") -> tuple[ObservedState, str]:
    """State of a stored record from its own content: (state, basis). ``ids`` must come from the
    record's own fields only, never from identifiers joined in from another log line."""
    if record_type in _ATTRIBUTABLE_ANY:
        return (ObservedState.PRESENT, "identifiers_present") if ids.any() else (
            _ATTRIBUTABLE_ANY[record_type], "no_identifiers_inferred")
    if record_type in _ATTRIBUTABLE_DIRECT:
        direct = ids.emails or ids.hashes or ids.phones or ids.names
        return (ObservedState.PRESENT, "direct_identifiers_present") if direct else (
            _ATTRIBUTABLE_DIRECT[record_type], "no_direct_identifiers_inferred")
    return ObservedState.PRESENT, "exists"
