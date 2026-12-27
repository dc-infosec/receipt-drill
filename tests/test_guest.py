import json
import shutil
import sqlite3

import pytest

from drill.guest import observe, receive, validate_receipts, write_sequence


def test_same_receipt_lost_only_before_commit(tmp_path):
    """File copies are unit fixtures only, never presented as Virtax measurements."""
    cuts = {}

    def gate(name, facts):
        cuts[name] = facts
        shutil.copytree(tmp_path / "live", tmp_path / name)

    out = write_sequence(tmp_path / "live", "batch", gate)
    assert list(cuts) == ["early", "settled", "ordered"]
    assert [row["open"] for row in cuts.values()] == [True, False, False]
    assert [row["available"] for row in cuts.values()] == [8, 8, 5]
    assert out["available"] == 4
    assert set(out["receipts"]) == {"R1", "R2", "R3"}
    cold = [observe(tmp_path / t, "batch") for t in cuts]
    assert [k["available"] for k in cold] == [10, 8, 5]
    assert [k["reservations"] for k in cold] == [{}, {"R1": 2}, {"R1": 2, "R2": 3}]
    assert all(k["integrity"] == "ok" for k in cold)
    assert all(
        k["receipts"] == c["receipts"] for k, c in zip(cold, cuts.values(), strict=True)
    )
    assert observe(tmp_path / "early", "batch", True)["inserted"] == ["R1"]
    assert observe(tmp_path / "early", "batch", True)["inserted"] == []
    assert observe(tmp_path / "early", "batch")["available"] == 8
    assert observe(tmp_path / "live", "batch")["available"] == 4


def test_refuse_empty_or_conflicting_evidence(tmp_path):
    with pytest.raises(FileNotFoundError):
        observe(tmp_path, "missing")
    write_sequence(tmp_path / "live", "run1", lambda *_: None)
    with pytest.raises(ValueError, match="identity"):
        observe(tmp_path / "live", "run2")
    with pytest.raises(FileExistsError):
        write_sequence(tmp_path / "live", "run1", lambda *_: None)
    with sqlite3.connect(tmp_path / "live" / "store.sqlite") as db:
        db.execute("UPDATE reservations SET qty=qty+1 WHERE id='R1'")
    with pytest.raises(ValueError, match="inconsistent"):
        observe(tmp_path / "live", "run1", True)


@pytest.mark.parametrize(
    "records",
    [
        [],
        [{"id": "R1", "qty": -1}],
        [{"id": "R1", "qty": True}],
        [{"id": "R1", "qty": 1}, {"id": "R1", "qty": 2}],
        [{"id": "R0", "qty": 5}],
        [{"id": "R1", "qty": 11}],
        [{"id": "R1", "qty": 2, "unexpected": 0}],
    ],
)
def test_validate_records(records):
    with pytest.raises(ValueError):
        validate_receipts(records)


def test_ledger_is_monotonic_and_durable(tmp_path):
    receive(tmp_path, "R1", 2)
    with pytest.raises(ValueError):
        receive(tmp_path, "R1", 2)
    assert json.loads((tmp_path / "receipts.json").read_text()) == [
        {"id": "R1", "qty": 2}
    ]
