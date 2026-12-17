"""Identity resolution: request email -> user_id(s) -> every identifier the person held at audit_at.

WHY this is its own module: evidence names a person by whichever identifier its system happened to
store (current email, an email from before a change, the sha256 of an old email, a phone, the
stable `user_N`). If resolution is incomplete we silently lose links (an old email hash was the only
link for one sample, T5); if it is too generous we link a stranger's records. So it is exact, and
every decision is recorded on the `Subject` so a wrong link can be traced to a line of the CSVs.

Rules (all measured on the 518+32 requests, see CHANGES row 2):
  * The request email may be current or historical. A *current* match beats a historical one
    (two requests match one user currently and another user historically; the person writing from an
    address owns it today).
  * Identifiers *at audit_at*: start from the current snapshot and walk the user's audit events
    backwards. An event after audit_at is undone (its new_value did not exist yet, its old_value
    did). Events at or before audit_at contribute both old and new values. This is how "use only
    information available at audit_at" (AGENTS.md 6.2) applies to identity.
  * Hashes: sha256(lowercase email) equals `email_hash` for all 850 identities, so the hash of every
    email the person held is derived as well, not only the ones the audit log happens to list.
  * Names are kept on the Subject but NOT used as linking keys (D3: exact identifiers only; people
    share names, and the dataset plants near-miss decoys).
"""
import hashlib
from dataclasses import dataclass, field

from data import AuditEvent, IdentityRow
from evidence.schema import norm_email, norm_hash, norm_name, norm_phone, norm_user


@dataclass(frozen=True)
class Subject:
    request_email: str
    user_ids: tuple[str, ...]            # normally exactly one
    matched_via: str                     # "current" | "historical" | "none"
    ambiguous: bool                      # more than one user matched at the winning precedence level
    emails: frozenset = frozenset()
    hashes: frozenset = frozenset()
    phones: frozenset = frozenset()
    names: frozenset = frozenset()
    notes: tuple[str, ...] = ()          # human-readable resolution trail

    def link_keys(self) -> frozenset:
        """Typed keys comparable with `Observation.identifiers()`. Names are deliberately absent."""
        return frozenset({f"email:{e}" for e in self.emails} | {f"hash:{h}" for h in self.hashes}
                         | {f"phone:{p}" for p in self.phones} | {f"user:{u}" for u in self.user_ids})


def sha256_email(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


class IdentityResolver:
    def __init__(self, identities: list[IdentityRow], audit_events: list[AuditEvent]):
        self._by_user = {i.user_id: i for i in identities}
        self._events: dict[str, list[AuditEvent]] = {}
        for e in sorted(audit_events, key=lambda e: (e.event_time, e.audit_id)):
            self._events.setdefault(e.user_id, []).append(e)
        self._current_email: dict[str, set] = {}
        for i in identities:
            self._current_email.setdefault(norm_email(i.email), set()).add(i.user_id)
        self._historical_email: dict[str, set] = {}
        for e in audit_events:
            if e.field_name == "email":
                for v in (e.old_value, e.new_value):
                    self._historical_email.setdefault(norm_email(v), set()).add(e.user_id)

    def resolve(self, request_email: str, audit_at: str) -> Subject:
        email = norm_email(request_email)
        notes = []
        cur = sorted(self._current_email.get(email, ()))
        hist = sorted(self._historical_email.get(email, ()))
        if cur:
            users, via = cur, "current"
            if hist and set(hist) != set(cur):
                notes.append(f"email is also a historical email of {hist}; current owner wins")
        elif hist:
            users, via = hist, "historical"
        else:
            return Subject(request_email=email or request_email, user_ids=(), matched_via="none",
                           ambiguous=False, notes=("request email matches no identity",))
        ambiguous = len(users) > 1
        if ambiguous:
            notes.append(f"{len(users)} users match at the {via} level: {users}")
        emails, hashes, phones, names = set(), set(), set(), set()
        for u in users:
            e, h, p, n = self._identifiers_at(u, audit_at)
            emails |= e; hashes |= h; phones |= p; names |= n
        return Subject(request_email=email, user_ids=tuple(users), matched_via=via, ambiguous=ambiguous,
                       emails=frozenset(emails), hashes=frozenset(hashes), phones=frozenset(phones),
                       names=frozenset(names), notes=tuple(notes))

    def _identifiers_at(self, user_id: str, audit_at: str):
        row = self._by_user[user_id]
        cur = {"email": norm_email(row.email), "email_hash": norm_hash(row.email_hash), "phone": norm_phone(row.phone)}
        seen = {k: {v} for k, v in cur.items() if v}
        norm = {"email": norm_email, "email_hash": norm_hash, "phone": norm_phone}
        for ev in reversed(self._events.get(user_id, [])):
            n = norm[ev.field_name]
            if ev.event_time > audit_at:
                # undo: the field held old_value at audit_at; new_value did not exist yet
                seen.get(ev.field_name, set()).discard(n(ev.new_value))
                if n(ev.old_value):
                    seen.setdefault(ev.field_name, set()).add(n(ev.old_value))
            else:
                for v in (ev.old_value, ev.new_value):
                    if n(v):
                        seen.setdefault(ev.field_name, set()).add(n(v))
        emails = set(seen.get("email", set()))
        hashes = set(seen.get("email_hash", set())) | {sha256_email(e) for e in emails}
        phones = set(seen.get("phone", set()))
        names = {n for n in (norm_name(row.name),) if n}
        return emails, hashes, phones, names
