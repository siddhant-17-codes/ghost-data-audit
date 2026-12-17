"""Intent gate (DECISIONS D2, R1): does `request_text` authorize deletion?

WHY an LLM and not keywords: requests come in many languages and registers, and the non-deletion
requests (access, correction, export, marketing opt-out) share vocabulary with deletion ones ("my data",
"remove", "account"). WHY only request_text (R1): no case_id, ordering or other field may decide this.

Design:
- Batched (BATCH texts per call) and de-duplicated: identical texts are classified once.
- Cached per text on disk by sha256(PROMPT_VERSION + text) (llm.cache_*), so re-runs are free and
  identical. Bump PROMPT_VERSION when the prompt changes; that invalidates the cache on purpose.
- Output is pydantic-validated JSON {case_id, authorizes_deletion, reason}. A batch with a missing,
  duplicated or unknown case_id, or invalid JSON, gets ONE repair retry that restates the error;
  items still unresolved fail safe to "deletion" with a logged warning.
- WHY fail safe to deletion: the cost asymmetry. A real deletion wrongly marked NOT_APPLICABLE loses a
  whole case (status + every step); a non-deletion wrongly audited as a deletion loses only that case.
  Both cost one case, but deletions are the large majority, so the prior favours "deletion". A model
  outage therefore degrades to the pre-Phase-4 behaviour instead of emitting empty answers.
- v1 -> v2 (evidence): v1 called "verify my deletion was completed" requests NOT deletions; 3 of 32
  sample requests (gold COMPLETE) are exactly that, because the task is an audit of a deletion the person
  asked for. v2 states that rule explicitly. The few-shot examples are written for this prompt; none is
  copied from dataset rows.
"""
import json
import logging
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

import llm

log = logging.getLogger("intent")
PROMPT_VERSION = "intent-v2"
BATCH = 20

SYSTEM = """You classify messages sent to a company's privacy desk. For each message decide whether the \
sender is asking the company to DELETE or ERASE their account or personal data.

authorizes_deletion = true when the message asks (in any language) for deletion, erasure, removal of \
the account, profile, records or copies of their personal data, or asks to close the account and \
remove the data, or reports an incomplete earlier deletion and asks for it to be finished, or asks the company to verify, audit or confirm that a deletion the sender requested or went through was carried out completely (that is an audit of a deletion request, so it counts).

authorizes_deletion = false when the message asks for something else: a copy/export/access to their \
data, a correction or update of details, opt-out from marketing or newsletters only, a status question \
with no deletion request, or explicitly says they are NOT asking for deletion. If a message mixes a \
deletion request with another request, it is true.

Judge only the meaning of the message text. Messages may be in any language. Return one result per \
message, using the exact case_id given, and a reason of at most 15 words in English.

Examples (illustrative, not from the data):
- "Please erase everything you hold about me and close my profile." -> true
- "Borren mi cuenta y todos mis datos personales, por favor." -> true
- "私のアカウントと個人情報をすべて削除してください。" -> true
- "मेरा खाता बंद करें और मेरी सारी जानकारी हटा दें।" -> true
- "Unsubscribe me from your promotional emails, but keep my account." -> false
- "Could you send me a copy of the information you store about me?" -> false
- "I am not asking for deletion, just change my phone number to the new one." -> false
- "I asked you to delete my profile last month. Please confirm nothing of mine remains." -> true
- "Please check that my earlier account closure removed everything it should have." -> true
- "Where is my parcel? The tracking page has not changed in days." -> false
- "I deleted my account last week but still get emails; finish removing my data." -> true"""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["results"],
    "properties": {"results": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["case_id", "authorizes_deletion", "reason"],
        "properties": {"case_id": {"type": "string"}, "authorizes_deletion": {"type": "boolean"},
                       "reason": {"type": "string"}}}}},
}


class IntentItem(BaseModel):
    case_id: str
    authorizes_deletion: bool
    reason: str


class IntentBatch(BaseModel):
    results: list[IntentItem]


@dataclass(frozen=True)
class Intent:
    authorizes_deletion: bool
    reason: str
    source: str          # "llm" | "cache" | "failsafe"


def _key(text: str) -> str:
    return llm.digest(PROMPT_VERSION, text)


def _parse(raw: str, wanted: list[str]) -> dict:
    """Validate one model answer against the ids we asked about. Raises ValueError with a message the
    repair prompt can quote."""
    try:
        batch = IntentBatch.model_validate_json(raw)
    except ValidationError as e:
        raise ValueError(f"invalid JSON for the schema: {e.errors()[:2]}") from e
    got = [r.case_id for r in batch.results]
    if sorted(got) != sorted(wanted):
        missing, extra = sorted(set(wanted) - set(got)), sorted(set(got) - set(wanted))
        dup = sorted({g for g in got if got.count(g) > 1})
        raise ValueError(f"case_ids must match exactly; missing={missing} unknown={extra} duplicated={dup}")
    return {r.case_id: r for r in batch.results}


def _ask(items: list[tuple[str, str]], purpose: str, repair: str = None) -> dict:
    msgs = "\n".join(f"[{cid}] {json.dumps(text, ensure_ascii=False)}" for cid, text in items)
    prompt = f"Classify these messages:\n{msgs}"
    if repair:
        prompt += f"\n\nYour previous answer was rejected: {repair}. Answer again, fixing exactly that."
    raw = llm.call_json(purpose=purpose, case_ids=[c for c, _ in items], system=SYSTEM,
                        content=[{"type": "text", "text": prompt}], schema=SCHEMA, max_tokens=2048)
    return _parse(raw, [c for c, _ in items])


def classify(requests: list[tuple[str, str]], purpose: str = "intent") -> dict[str, Intent]:
    """requests: [(case_id, request_text)] -> {case_id: Intent}. Never raises."""
    out: dict[str, Intent] = {}
    todo: dict[str, list[str]] = {}          # text -> case ids that share it, for uncached texts
    for cid, text in requests:
        hit = llm.cache_get("intent", _key(text))
        if hit:
            out[cid] = Intent(hit["authorizes_deletion"], hit["reason"], "cache")
        else:
            todo.setdefault(text, []).append(cid)

    texts = sorted(todo)                      # sorted: batch composition is deterministic
    for i in range(0, len(texts), BATCH):
        chunk = texts[i:i + BATCH]
        items = [(todo[t][0], t) for t in chunk]      # one representative id per distinct text
        results, err = None, None
        for attempt in range(2):                      # first try + ONE repair retry
            try:
                results = _ask(items, purpose, repair=err)
                break
            except (ValueError, llm.LLMError) as e:
                err = str(e)
                log.warning("intent batch attempt %d failed: %s", attempt + 1, err)
        for cid, t in items:
            if results and cid in results:
                r = results[cid]
                llm.cache_put("intent", _key(t), {"authorizes_deletion": r.authorizes_deletion, "reason": r.reason})
                it = Intent(r.authorizes_deletion, r.reason, "llm")
            else:
                log.warning("intent failsafe -> deletion for %s (%s)", cid, err)
                it = Intent(True, f"failsafe: {err}", "failsafe")     # not cached: retry next run
            for c in todo[t]:
                out[c] = it
    return out
