"""Record category -> deletion rule -> required end state and the operations that express it.

WHY a table and not logic scattered through the planner (Q8, AGENTS.md 6.5): the mapping from what a
record *is* to what the policy demands is the part a reviewer must be able to read in one screen,
and the part most likely to need a one-line fix. `deletion_rules.csv` is loaded and used for the
action; this module owns only (a) which rule a record category falls under and (b) what each action
means in the output vocabulary.

Category -> rule (the non-obvious rows, each with its evidence):
  SUPPORT_CONTACT   -> rule_02 SECONDARY_IDENTIFIER (DELETE). Support-replica rows (a contact held in
                       a legacy contact index) are not conversations. The one sample resource of this
                       kind expects REPORT_REMAINING_RECORD + DELETE_RECORD + VERIFY_RECORD_ABSENT, i.e.
                       DELETE, not REDACT (sample_output.csv, support_002 in the nadia.ionescu case).
  MARKETING_PROFILE -> rule_10 (DELETE), decided by Siddhant: a contact lookup carrying email_opt_in is a
                       marketing contact (T12).
  DATA_FLOW         -> no rule row. AGENTS.md 6.5: COMPLETE needs "no active sync, import, or restore path
                       can recreate prohibited data", so the required state is DISABLED.
  BACKUP_ARCHIVE    -> rule_14 RETAIN "if restore access can be blocked": the archive stays, restore must
                       be BLOCKED. An archive that can still be restored is a REPORT_RESTORE_RISK.

Compliance is judged on the least-treated copy (state.py), so a replica that still holds a deleted
profile makes the resource non-compliant even when the primary is clean.
"""
from dataclasses import dataclass
from typing import Optional

from evidence.schema import ObservedState

S = ObservedState

CATEGORY_RULE = {  # observation record_type -> deletion_rules.csv data_category (None = no rule row)
    "USER_PROFILE": "USER_PROFILE",
    "SEARCH_INDEX_ENTRY": "SEARCH_INDEX_ENTRY",
    "SUPPORT_MESSAGE": "SUPPORT_MESSAGE",
    "SUPPORT_ATTACHMENT": "SUPPORT_ATTACHMENT",
    "SUPPORT_CONTACT": "SECONDARY_IDENTIFIER",
    "ANALYTICS_PROFILE": "ANALYTICS_PROFILE",
    "USER_EXPORT": "USER_EXPORT",
    "MARKETING_PROFILE": "MARKETING_PROFILE",
    "SECURITY_AUDIT_LOG": "SECURITY_AUDIT_LOG",
    "LEGAL_HOLD_RECORD": "LEGAL_HOLD_RECORD",
    "BACKUP_ARCHIVE": "BACKUP_ARCHIVE",
    "ACCOUNT_TOMBSTONE": "ACCOUNT_TOMBSTONE",
    "DATA_FLOW": None,
}


@dataclass(frozen=True)
class Treatment:
    """What the policy demands of one category, in output vocabulary."""
    required: ObservedState           # end state
    verify_op: str
    remediate_op: Optional[str]       # None = nothing to do to a compliant-by-definition record
    finding_op: Optional[str]         # reported when the record is in a non-compliant state
    violating: tuple                  # observed states that violate the rule
    rule_id: Optional[str]


DELETE = dict(required=S.ABSENT, verify_op="VERIFY_RECORD_ABSENT", remediate_op="DELETE_RECORD",
              finding_op="REPORT_REMAINING_RECORD", violating=(S.PRESENT,))
REDACT = dict(required=S.REDACTED, verify_op="VERIFY_RECORD_REDACTED", remediate_op="REDACT_RECORD",
              finding_op="REPORT_EXPOSED_PII", violating=(S.PRESENT,))
ANONYMIZE = dict(required=S.ANONYMIZED, verify_op="VERIFY_RECORD_ANONYMIZED", remediate_op="ANONYMIZE_RECORD",
                 finding_op="REPORT_EXPOSED_PII", violating=(S.PRESENT,))
# RETAIN: the record must stay. There is no finding operation for a *missing* retained record in the
# output vocabulary, so a violation is surfaced as a diagnostic by the planner, not as a step.
RETAIN = dict(required=S.PRESENT, verify_op="VERIFY_RECORD_PRESENT", remediate_op=None, finding_op=None, violating=())
BACKUP = dict(required=S.RESTORE_BLOCKED, verify_op="VERIFY_RESTORE_BLOCKED", remediate_op="BLOCK_RESTORE",
              finding_op="REPORT_RESTORE_RISK", violating=(S.RESTORE_ALLOWED,))
FLOW = dict(required=S.DISABLED, verify_op="VERIFY_DATA_FLOW_DISABLED", remediate_op="DISABLE_DATA_FLOW",
            finding_op="REPORT_ACTIVE_DATA_FLOW", violating=(S.ENABLED,))
ACTIONS = {"DELETE": DELETE, "REDACT": REDACT, "ANONYMIZE": ANONYMIZE, "RETAIN": RETAIN}


class Policy:
    def __init__(self, rules: dict):
        """rules: data_category -> data.Rule, from deletion_rules.csv."""
        self.rules = rules

    def treatment(self, record_type: Optional[str]) -> Optional[Treatment]:
        """None when the category is unknown: the planner then reports it instead of guessing."""
        if record_type == "DATA_FLOW":
            return Treatment(**FLOW, rule_id=None)
        if record_type not in CATEGORY_RULE:
            return None
        rule = self.rules[CATEGORY_RULE[record_type]]
        if rule.required_action == "RETAIN" and record_type == "BACKUP_ARCHIVE":
            return Treatment(**BACKUP, rule_id=rule.rule_id)
        return Treatment(**ACTIONS[rule.required_action], rule_id=rule.rule_id)

    @staticmethod
    def compliant(t: Treatment, state: ObservedState) -> Optional[bool]:
        """True/False, or None when the state is unknown (no observation and no absence proof)."""
        if state is S.UNKNOWN:
            return None
        return state not in t.violating
