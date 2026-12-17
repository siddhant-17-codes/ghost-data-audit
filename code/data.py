"""Typed loaders for the participant CSVs the core reads (everything except the evidence files,
which `evidence/` owns). Paths resolve from the repo root so the CLI works from any cwd (AGENTS.md 6.7).

Why plain frozen dataclasses and not pydantic here: these are 6 flat, trusted CSVs; the heavy
validation (pydantic) is spent where data is messy, in `evidence/schema.py`.
"""
import csv
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATASET = REPO / "dataset"


@dataclass(frozen=True)
class Request:
    case_id: str
    email: str
    requested_at: str
    reported_status: str
    reported_at: str
    audit_at: str
    request_text: str


@dataclass(frozen=True)
class IdentityRow:
    user_id: str
    name: str
    email: str
    phone: str
    email_hash: str
    updated_at: str


@dataclass(frozen=True)
class AuditEvent:
    audit_id: str
    user_id: str
    event_time: str
    field_name: str
    old_value: str
    new_value: str


@dataclass(frozen=True)
class Rule:
    rule_id: str
    data_category: str
    condition: str
    required_action: str


def _rows(path: Path):
    with open(path, encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f)


def load_requests(path: Path) -> list[Request]:
    return [Request(**{k: r[k] for k in Request.__dataclass_fields__}) for r in _rows(path)]


def load_identities(dataset: Path = DATASET) -> list[IdentityRow]:
    return [IdentityRow(**{k: r[k] for k in IdentityRow.__dataclass_fields__}) for r in _rows(dataset / "user_identities.csv")]


def load_audit_events(dataset: Path = DATASET) -> list[AuditEvent]:
    return [AuditEvent(**{k: r[k] for k in AuditEvent.__dataclass_fields__}) for r in _rows(dataset / "user_audit_log.csv")]


def load_rules(dataset: Path = DATASET) -> dict[str, Rule]:
    """data_category -> Rule (one rule per category in this dataset; checked, not assumed)."""
    out = {}
    for r in _rows(dataset / "deletion_rules.csv"):
        rule = Rule(**{k: r[k] for k in Rule.__dataclass_fields__})
        if rule.data_category in out:
            raise ValueError(f"two rules for {rule.data_category}")
        out[rule.data_category] = rule
    return out
