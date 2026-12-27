import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest
from test_drill import Simulator

from drill import cli
from drill.experiment import ProbeError, run_trial


@pytest.fixture
def lab(monkeypatch):
    client = Mock()
    client.disk.get.return_value = Box(
        id="base", ready=True, frozen=False, failed=None, doubtful=None
    )
    sdk = Box(Client=lambda: nullcontext(client))
    simulated = Simulator()
    simulated.cleanup = Mock()
    monkeypatch.setitem(sys.modules, "virtax", sdk)
    monkeypatch.setattr(cli.secrets, "token_hex", lambda _: "1" * 16)
    monkeypatch.setattr(cli, "Lab", lambda *a: simulated)
    return simulated


def invoke(tmp_path):
    return cli.main(["run", "--base-disk", "base", "--out", str(tmp_path / "attempt")])


def test_witness_precedes_capture_and_release(lab):
    seen = []

    def log(event):
        seen.append(event["action"])
        if event["action"] == "witness":
            assert ("snap", event["name"]) not in lab.calls
        elif event["action"] == "capture":
            assert ("snap", event["name"]) in lab.calls
            assert lab.pos == seen.count("capture") - 1

    run_trial(lab, "base", "1" * 16, log)
    assert seen == ["witness", "capture"] * 3 + ["complete"] + ["cold"] * 5


def test_save_verify_without_sdk(lab, monkeypatch, tmp_path, capsys):
    assert invoke(tmp_path) == 0
    lab.cleanup.assert_called_once()
    report = tmp_path / "attempt" / "report.json"
    assert json.loads(report.read_text())["run"] == "1" * 16
    monkeypatch.setitem(sys.modules, "virtax", None)
    assert cli.main(["verify", str(report.parent)]) == 0
    assert cli.main(["verify", str(report)]) == 0
    out = capsys.readouterr().out
    assert "early-repeat" in out and "R1" in out and "ordered-check" in out
    assert invoke(tmp_path) != 0
    assert cli.main(["verify", str(report.parent)]) == 0


def test_failed_check_cleans_up_and_keeps_unfinished_evidence(lab, tmp_path, capsys):
    lab.capture = Mock(side_effect=RuntimeError("redacted_value"))
    assert invoke(tmp_path) != 0
    lab.cleanup.assert_called_once()
    path = tmp_path / "attempt"
    assert not (path / "report.json").exists()
    assert "witness" in (path / "events.jsonl").read_text()
    assert cli.main(["verify", str(path)]) != 0
    out = capsys.readouterr()
    assert (
        "redacted_value" not in out.out + out.err + (path / "events.jsonl").read_text()
    )


def test_cleanup_failure_is_a_failed_run(lab, tmp_path):
    lab.cleanup.side_effect = ProbeError("cleanup incomplete")
    assert invoke(tmp_path) != 0
    assert not (tmp_path / "attempt" / "report.json").exists()


@pytest.mark.parametrize(
    "mutant",
    ["remove", "time", "witness", "duplicated", "parent", "invalid-json", "bool"],
)
def test_incomplete_or_contradictory_timeline(lab, tmp_path, mutant):
    assert invoke(tmp_path) == 0
    path = tmp_path / "attempt" / "events.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if mutant == "remove":
        rows.pop()
    if mutant == "time":
        rows[-1]["t"] = -1
    if mutant == "witness":
        rows[0]["live"]["receipts"] = {}
    if mutant == "duplicated":
        rows.insert(2, rows[2])
    if mutant == "parent":
        rows[7]["parent"] = "bogus"
    if mutant == "bool":
        rows[-1]["checks"][0]["available"] = True
    path.write_text(
        "{" if mutant == "invalid-json" else "".join(json.dumps(r) + "\n" for r in rows)
    )
    assert cli.main(["verify", str(path.parent)]) != 0


@pytest.mark.parametrize(
    "payload", ["{}", "null", "{", "[]", '{"bad":0,"bad":1}', "1e500"]
)
def test_invalid_document(tmp_path, payload):
    path = tmp_path / "invalid.json"
    path.write_text(payload)
    assert cli.main(["verify", str(path)]) != 0


def test_boolean_numeric_equivalence_rejected(lab, tmp_path):
    assert invoke(tmp_path) == 0
    path = tmp_path / "attempt" / "events.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[6]["live"]["receipts"]["R3"] = True
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert cli.main(["verify", str(path.parent)]) != 0
