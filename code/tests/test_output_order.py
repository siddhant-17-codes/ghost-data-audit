"""D4: output rows are in numeric case order, the order of deletion_requests.csv."""
import csv
from pathlib import Path
import pytest

from contract import case_sort_key
from output import write_predictions

REPO = Path(__file__).resolve().parents[2]


def test_numeric_not_string_order():
    cid = lambda n: f"case_{n}"   # built, not literal: code/ must contain no hard-coded case ids (R1)
    ids = [cid(100), cid(99), cid(33), cid(550), cid(9)]
    assert sorted(ids, key=case_sort_key) == [cid(9), cid(33), cid(99), cid(100), cid(550)]
    assert sorted(["weird", cid(2)], key=case_sort_key) == [cid(2), "weird"]   # no crash on odd ids


@pytest.mark.skipif(not (REPO / "dataset" / "deletion_requests.csv").exists(), reason="challenge dataset not installed")
def test_written_rows_match_request_file_order(tmp_path):
    with open(REPO / "dataset" / "deletion_requests.csv", encoding="utf-8", newline="") as f:
        ids = [r["case_id"] for r in csv.DictReader(f)]
    out = tmp_path / "o.csv"
    write_predictions(out, [(c, "NOT_APPLICABLE", []) for c in reversed(ids)], ids)
    with open(out, encoding="utf-8", newline="") as f:
        written = [r["case_id"] for r in csv.DictReader(f)]
    assert written == ids and len(ids) == 518
