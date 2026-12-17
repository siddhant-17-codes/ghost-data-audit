"""Image / PDF evidence -> Observations (Phase 4b, DECISIONS D2/D5).

WHY an LLM here and nowhere else in the evidence layer: the 15 PNG/PDF files hold the same kind of facts
as the text files (a record id, who it belongs to, what state it is in) but as rendered pixels or PDF
layout, so no fixed-format parser exists. Vision-capable Haiku *transcribes*; code *decides*:

- The model returns records {resource_id, record_type, shown_status, identifiers, confidence, note}
  in a pydantic-validated schema. It never produces an Observation, a state for a text-derived category,
  a link to a user, or a verdict.
- `to_observations` maps the transcription onto the same Observation schema every other parser emits, so
  linking, state-at-audit_at and citation need no special case for images (D3). The citation is the
  file_id of the image/PDF (AGENTS.md 6.6).
- State: for DATA_FLOW / BACKUP_ARCHIVE the model's `shown_status` (what the screen literally shows:
  enabled/disabled, restore allowed/blocked) is mapped; for every other category the state comes from
  `state_for_record` over the identifiers the screen shows, exactly as for JSON/SQL records, unless the
  screen shows the record as absent. So the policy-relevant judgement stays in one place.
- Record time: the manifest `captured_at` (a screenshot shows "updated moments ago", not a date).
- A record the page only *mentions* (`reference_only`, e.g. a ticket id in a side panel) is reported in
  the extraction but yields no Observation: a mention is not evidence of state.
- Hallucination guards: a resource_id must match a known prefix pattern or the record is dropped with a
  warning; identifiers are normalised and matched exactly downstream, so a mis-read digit simply fails to
  link rather than linking the wrong person.
- v1 -> v2 (evidence): v1 transcribed the evidence_58 PDF as a SUPPORT_MESSAGE with the id plus an id-less
  SUPPORT_ATTACHMENT; the document's second page is "Attachment properties and upload history", so the
  record is the attachment (rule_06, DELETE) and the printed id belongs to it. v2 says so in the prompt.
- Cached by sha256(file bytes + PROMPT_VERSION): 15 files are read once, ever. One repair retry on
  invalid JSON; then the file stays unextracted (no observations) and a warning is logged.
"""
import base64
import logging
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ValidationError

import llm
from evidence.common import FileContext
from evidence.schema import Identifiers, Observation, ObservedState, state_for_record

log = logging.getLogger("vision")
PROMPT_VERSION = "vision-v2"

CATEGORIES = ["USER_PROFILE", "SECONDARY_IDENTIFIER", "SEARCH_INDEX_ENTRY", "CACHE_ENTRY", "SUPPORT_MESSAGE",
              "SUPPORT_ATTACHMENT", "ANALYTICS_PROFILE", "PRODUCT_TELEMETRY", "USER_EXPORT", "MARKETING_PROFILE",
              "EMAIL_DELIVERY_LOG", "SECURITY_AUDIT_LOG", "LEGAL_HOLD_RECORD", "BACKUP_ARCHIVE",
              "ACCOUNT_TOMBSTONE", "DATA_FLOW", "OTHER"]
STATUSES = ["present", "absent", "enabled", "disabled", "restore_allowed", "restore_blocked", "not_shown"]

SYSTEM = f"""You transcribe business artifacts (admin-console screenshots and PDF documents of a commerce \
platform) into structured records. You only copy what is visible; you never infer, guess or complete.

For every distinct record the page presents, output one entry:
- resource_id: the record's own id exactly as printed (examples of the shapes: account_1234, support_001, \
search_77, analytics_5, export_9, backup_12, data_flow_3, audit_record_8, tombstone_4, legal_hold_2, \
marketing_1). Use null if the record shows no such id. Order numbers (ORD-...) and ticket numbers \
(CS-...) are NOT resource ids.
- record_type: one of {CATEGORIES}. USER_PROFILE = a customer account/profile; SEARCH_INDEX_ENTRY = a \
search-index document; SUPPORT_MESSAGE = a support conversation; SUPPORT_ATTACHMENT = a file uploaded to a \
ticket; ANALYTICS_PROFILE = an analytics record; USER_EXPORT = a data export/download; MARKETING_PROFILE = a \
marketing-platform profile; SECURITY_AUDIT_LOG = a security audit event; LEGAL_HOLD_RECORD = a retained \
order/tax record; BACKUP_ARCHIVE = a backup and its restore setting; ACCOUNT_TOMBSTONE = a deleted-account \
reference; DATA_FLOW = a sync/connector/import job; OTHER = anything else.
- reference_only: true when the id is merely mentioned (side panel, activity feed, link) and the page does \
not present that record itself.
- shown_status: what the page literally shows about the record: present (a normal record is displayed), \
absent (not found / deleted / no results), enabled or disabled (a connector or sync), restore_allowed or \
restore_blocked (a backup), not_shown.
- emails, phones, email_hashes, user_ids (user_NN), names: every one printed on that record, verbatim. \
Include identifiers even if masked-looking values are partly hidden only when they are fully readable; \
leave out anything you cannot read.
- shown_time: any date/time printed for the record, as printed (or null).
- confidence: high / medium / low for the whole entry; use low when text is small, cropped, ambiguous or \
you are unsure which record an identifier belongs to.
- note: one short sentence on anything unusual or uncertain (empty string if nothing).
A page listing several records (a register, a table) yields one entry per row.
An id printed in a document header belongs to the record the document is about. When a document describes an uploaded file (file name, size, uploader, checksum, upload history) it is about a SUPPORT_ATTACHMENT, so put the header id and the customer details printed in the document on ONE SUPPORT_ATTACHMENT entry; do not split it into a message entry plus an id-less attachment entry."""

_STR = {"type": "string"}
_STRS = {"type": "array", "items": _STR}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["records"],
    "properties": {"records": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["resource_id", "record_type", "reference_only", "shown_status", "emails", "phones",
                     "email_hashes", "user_ids", "names", "shown_time", "confidence", "note"],
        "properties": {
            "resource_id": {"type": ["string", "null"]}, "record_type": {"type": "string", "enum": CATEGORIES},
            "reference_only": {"type": "boolean"}, "shown_status": {"type": "string", "enum": STATUSES},
            "emails": _STRS, "phones": _STRS, "email_hashes": _STRS, "user_ids": _STRS, "names": _STRS,
            "shown_time": {"type": ["string", "null"]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]}, "note": _STR}}}},
}


class VRecord(BaseModel):
    resource_id: Optional[str]
    record_type: Literal[tuple(CATEGORIES)]
    reference_only: bool
    shown_status: Literal[tuple(STATUSES)]
    emails: list[str]
    phones: list[str]
    email_hashes: list[str]
    user_ids: list[str]
    names: list[str]
    shown_time: Optional[str]
    confidence: Literal["high", "medium", "low"]
    note: str


class VExtraction(BaseModel):
    records: list[VRecord]


def _content(path: Path) -> list[dict]:
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    if path.suffix.lower() == ".pdf":
        block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
    else:
        block = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
    return [block, {"type": "text", "text": "Transcribe every record on this page into the schema."}]


def extract(file_id: str, path: Path, sha256: str) -> Optional[VExtraction]:
    """Cached, validated extraction of one file; None if it could not be read (warning logged)."""
    key = llm.digest(PROMPT_VERSION, sha256)
    hit = llm.cache_get("vision", key)
    if hit is not None:
        return VExtraction.model_validate(hit)
    err = None
    for attempt in range(2):              # first try + ONE repair retry
        content = _content(path)
        if err:
            content[-1]["text"] += f" Your previous answer was rejected: {err}. Fix exactly that."
        try:
            raw = llm.call_json(purpose="vision", case_ids=[file_id], system=SYSTEM, content=content,
                                schema=SCHEMA, max_tokens=6000)
            ex = VExtraction.model_validate_json(raw)
            llm.cache_put("vision", key, ex.model_dump())
            return ex
        except (ValidationError, llm.LLMError) as e:
            err = str(e)[:300]
            log.warning("vision %s attempt %d failed: %s", file_id, attempt + 1, err)
    return None


def to_observations(ctx: FileContext, ex: VExtraction) -> list[Observation]:
    """Deterministic mapping from a transcription to Observations (see module docstring)."""
    from linking import system_for     # lazy: linking imports the evidence package
    out = []
    for i, r in enumerate(ex.records):
        ref = f"{ctx.path}#record{i}"
        if r.reference_only or not r.resource_id:
            continue
        rid = r.resource_id.strip().lower()
        system = system_for(rid)
        if system is None or not rid.rsplit("_", 1)[-1].isdigit():
            log.warning("vision %s: dropped record with unrecognised resource id %r", ctx.file_id, r.resource_id)
            continue
        ids = Identifiers()
        for v in r.emails: ids.add_email(v)
        for v in r.phones: ids.add_phone(v)
        for v in r.email_hashes: ids.add_hash(v)
        for v in r.user_ids: ids.add_user(v)
        for v in r.names: ids.add_name(v)
        rtype = r.record_type if r.record_type != "OTHER" else None
        fields = {"extracted_by": "vision", "confidence": r.confidence}
        if rtype == "DATA_FLOW" and r.shown_status in ("enabled", "disabled"):
            state = ObservedState(r.shown_status)
        elif rtype == "BACKUP_ARCHIVE" and r.shown_status in ("restore_allowed", "restore_blocked"):
            state = ObservedState(r.shown_status)
        elif r.shown_status == "absent":
            state = ObservedState.ABSENT
        elif rtype in ("DATA_FLOW", "BACKUP_ARCHIVE"):
            state = ObservedState.UNKNOWN     # the screen shows the record but not the enabled / restore setting
        else:
            state, basis = state_for_record(rtype, ids)
            fields["state_basis"] = basis
        out.append(Observation(
            source_id=ctx.file_id, source_kind="file", parser="vision", line_ref=ref,
            source_time=ctx.captured_at, capture_time=ctx.captured_at, system_id=system, resource_id=rid,
            record_type=rtype, state=state, raw_state=r.shown_status, fields=fields, **ids.kwargs()))
    return out
