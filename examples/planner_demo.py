"""Show the real planner on fictional resource states; no dataset or model required.

This demonstrates the policy/planning stage, not the full evidence and identity pipeline.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from data import Rule
from evidence.schema import ObservedState as State
from planner import plan_case
from policy import Policy
from state import ResourceState

rules = {
    "USER_PROFILE": Rule("demo_1", "USER_PROFILE", "", "DELETE"),
    "SEARCH_INDEX_ENTRY": Rule("demo_2", "SEARCH_INDEX_ENTRY", "", "DELETE"),
    "SECURITY_AUDIT_LOG": Rule("demo_3", "SECURITY_AUDIT_LOG", "", "RETAIN"),
}
resources = [
    ResourceState("account_service", "account_1", "USER_PROFILE", State.ABSENT, cite="evidence_account"),
    ResourceState("search_service", "search_1", "SEARCH_INDEX_ENTRY", State.PRESENT, cite="evidence_search"),
    ResourceState("integration_service", "data_flow_1", "DATA_FLOW", State.ENABLED, cite="evidence_flow"),
    ResourceState("security_service", "audit_record_1", "SECURITY_AUDIT_LOG", State.PRESENT, cite="evidence_security"),
]
plan = plan_case(resources, Policy(rules))
print(json.dumps({"deletion_status": plan.status, "steps": plan.steps, "diagnostics": plan.diagnostics}, indent=2))
