"""Bounded investigator (Phase 4d, DECISIONS D2/D12): choose among 2+ account candidates, or abstain.

WHY it exists: after the deterministic prune (linking.account_candidates) some cases still have several
accounts the deletion worker acted on. Code cannot separate them; a model might, if the evidence holds a
grounded difference (an activity row near the event that names the subject, an observation that names
someone else).

WHY it is constrained (the part a reviewer should check):
- It can never type an id. Tools take and return candidate *indexes*; resource ids are hidden from the
  model (and scrubbed from activity text). The answer is {candidate_index | null, reason}; the index is
  range-checked in code and the id is looked up by code. A hallucinated id is impossible by construction.
- null is a first-class answer and means "emit no account step": a wrong account costs a wrong step plus
  the verification step built on it, an omitted one costs only recall.
- Hard bounds: MAX_TOOL_CALLS investigation calls (further calls are refused with an error result),
  at most MAX_TURNS model turns, a wall-clock DEADLINE_S per case, tool inputs validated (index range,
  window size), tool outputs capped. Any exception, timeout, budget overrun or invalid answer -> null.
- Time rule (AGENTS.md 6.2): tools never return a row or observation after the case's audit_at.
- Cached per (prompt version, case facts, candidate set); every model call lands in usage.jsonl.
"""
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import llm
from pydantic import BaseModel, ValidationError

log = logging.getLogger("investigator")
PROMPT_VERSION = "inv-v1"
MAX_TOOL_CALLS = 6
MAX_TURNS = MAX_TOOL_CALLS + 2
DEADLINE_S = 90.0
MAX_WINDOW_MIN = 120
MAX_ROWS = 25

SYSTEM = """You help an auditor work out which account a deletion worker acted on. A deletion request was \
reported with a status at a time; the worker's log lists several accounts it deleted around then, and \
nothing printed in the log says which one belongs to this request's person.

Use the tools to look for GROUNDED differences between the candidates: an activity row near the event that \
names this person's email or user id, an observation of the account that names a different person, a \
worker result or timing that fits only one candidate. Candidates are referred to by index only.

Rules:
- If the evidence clearly singles out ONE candidate, answer with its index.
- If it does not (candidates look alike, or the only difference is time order), answer null. A wrong \
choice is worse than no choice, so do not guess and do not pick the nearest-in-time candidate by default.
- Spend as few tool calls as needed (at most 6). Finish by calling `decide` exactly once."""

TOOLS = [
    {"name": "list_candidates", "description": "List the candidate worker events: index, event time, seconds from the report time, worker result.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_activity_window", "description": "Activity-log rows within +-minutes of one candidate's event (all systems, newest last, capped). Account ids are replaced by candidate indexes.",
     "input_schema": {"type": "object", "properties": {"candidate_index": {"type": "integer"}, "minutes": {"type": "integer", "description": "1-120"}},
                      "required": ["candidate_index", "minutes"], "additionalProperties": False}},
    {"name": "get_observations", "description": "Evidence observations about one candidate account: source, record type, state, and whether the identifiers on it match this person, another person, or none.",
     "input_schema": {"type": "object", "properties": {"candidate_index": {"type": "integer"}},
                      "required": ["candidate_index"], "additionalProperties": False}},
    {"name": "decide", "description": "Final answer. candidate_index null = no account can be singled out.",
     "input_schema": {"type": "object", "properties": {"candidate_index": {"type": ["integer", "null"]}, "reason": {"type": "string"}},
                      "required": ["candidate_index", "reason"], "additionalProperties": False}},
]


class Decision(BaseModel):
    candidate_index: int | None
    reason: str


def _t(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


class Investigator:
    def __init__(self, index, activity_rows):
        self.index = index
        self.rows = sorted(activity_rows, key=lambda r: r["event_time"])

    def _tool(self, name, args, ctx):
        c = ctx["cands"]
        if name == "list_candidates":
            return [{"index": i, "event_time": t, "seconds_from_reported_at": int((_t(t) - _t(ctx["reported_at"])).total_seconds()),
                     "worker_result": ctx["results"][i]} for i, (_, _, t) in enumerate(c)]
        i = args.get("candidate_index")
        if not isinstance(i, int) or not 0 <= i < len(c):
            return {"error": f"candidate_index must be an integer 0..{len(c) - 1}"}
        if name == "get_activity_window":
            m = args.get("minutes")
            if not isinstance(m, int) or not 1 <= m <= MAX_WINDOW_MIN:
                return {"error": f"minutes must be an integer 1..{MAX_WINDOW_MIN}"}
            centre = _t(c[i][2])
            lo, hi = (centre - timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"), (centre + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
            out = []
            for r in self.rows:
                if r["event_time"] < lo or r["event_time"] > min(hi, ctx["audit_at"]):
                    continue
                text = r["details"]
                for k, (rid, _, _) in enumerate(c):
                    text = text.replace(rid, f"[candidate {k}]")
                text = re.sub(r"\baccount_\d+\b", "[another account]", text)
                rid = r["resource_id"]
                shown = next((f"[candidate {k}]" for k, (x, _, _) in enumerate(c) if x == rid), "[another account]" if rid.startswith("account_") else rid)
                out.append({"time": r["event_time"], "type": r["event_type"], "from": r["source_system"], "to": r["target_system"],
                            "resource": shown, "result": r["reported_result"], "details": text[:200]})
            return {"rows": out[:MAX_ROWS], "truncated": len(out) > MAX_ROWS}
        if name == "get_observations":
            rid = c[i][0]
            keys = ctx["keys"]
            obs = []
            for o in self.index.for_resource(rid):
                if o.is_claim or o.source_kind != "file" or (o.source_time and o.source_time > ctx["audit_at"]):
                    continue
                named = {x for x in o.identifiers() if not x.startswith("name:")}
                rel = "none" if not named else "this person" if named & keys else "ANOTHER person"
                obs.append({"source": o.source_id, "record_type": o.record_type, "state": o.state.value, "identifiers": rel, "time": o.source_time})
            return {"observations": obs[:MAX_ROWS]}
        return {"error": f"unknown tool {name}"}

    def choose(self, req, subject, survivors, results) -> tuple[int | None, str]:
        """survivors: [(resource_id, activity_id, event_time)]; results: worker result per survivor.
        Returns (index or None, reason). Never raises."""
        ctx = {"cands": survivors, "results": results, "reported_at": req.reported_at, "audit_at": req.audit_at,
               "keys": subject.link_keys()}
        ckey = llm.digest(PROMPT_VERSION, req.case_id, req.reported_status, req.reported_at, req.audit_at,
                          json.dumps([[a, t] for _, a, t in survivors]))
        hit = llm.cache_get("investigator", ckey)
        if hit is not None:
            return hit["candidate_index"], hit["reason"] + " [cached]"
        prompt = (f"Request: status reported as {req.reported_status} at {req.reported_at}; request submitted {req.requested_at}; "
                  f"audit time {req.audit_at}. The person's identifiers: emails {sorted(subject.emails)}, user ids {list(subject.user_ids)}. "
                  f"There are {len(survivors)} candidate worker events (indexes 0..{len(survivors) - 1}). Decide.")
        messages = [{"role": "user", "content": prompt}]
        t0, calls, decision, why = time.time(), 0, None, "no decision"
        try:
            for _ in range(MAX_TURNS):
                if time.time() - t0 > DEADLINE_S:
                    why = "deadline"; break
                resp = llm.call_tools(purpose="investigator", case_ids=[req.case_id], system=SYSTEM, messages=messages,
                                      tools=TOOLS, max_tokens=1500)
                uses = [b for b in resp.content if b.type == "tool_use"]
                if not uses:
                    why = "model stopped without deciding"; break
                messages.append({"role": "assistant", "content": resp.content})
                results_blocks = []
                for u in uses:
                    if u.name == "decide":
                        try:
                            decision = Decision.model_validate(u.input)
                        except ValidationError as e:
                            why = f"invalid decision: {str(e)[:120]}"; decision = None
                        else:
                            if decision.candidate_index is not None and not 0 <= decision.candidate_index < len(survivors):
                                why, decision = f"index {decision.candidate_index} out of range", None
                        break
                    calls += 1
                    out = {"error": f"tool budget of {MAX_TOOL_CALLS} calls exhausted; call decide now"} if calls > MAX_TOOL_CALLS \
                        else self._tool(u.name, u.input, ctx)
                    results_blocks.append({"type": "tool_result", "tool_use_id": u.id, "content": json.dumps(out)})
                else:
                    messages.append({"role": "user", "content": results_blocks})
                    continue
                break
        except llm.LLMError as e:
            why = f"llm error: {e}"
        if decision is None:
            log.warning("investigator %s abstains: %s", req.case_id, why)
            return None, f"abstain ({why})"
        llm.cache_put("investigator", ckey, {"candidate_index": decision.candidate_index, "reason": decision.reason})
        return decision.candidate_index, decision.reason
