import copy

import pytest

from drill.experiment import ProbeError, certify, evaluate, run_trial


class Simulator:
    """A strict, independent test double. The release example uses the real client."""

    def __init__(self):
        self.calls = []
        self.fork = 0
        self.pos = 0
        self.repaired = False

    def copy(self, base, label):
        self.calls.append(("copy", base, label))
        return "disk-" + label

    def boot(self, disk, role, label):
        self.calls.append(("boot", disk, role))
        self.fork += 1
        self.repaired = False
        return label

    def check(self, tag, job, step=""):
        if job == "next":
            assert ("snap", step) in self.calls
            self.pos += 1
            return {"released": step}
        stage = (
            ["early", "settled", "ordered", "done"][self.pos]
            if job == "read"
            else tag.split("-")[0]
        )
        n = {"early": 1, "settled": 1, "ordered": 2, "done": 3}[stage]
        expected = dict(list({"R1": 2, "R2": 3, "R3": 1}.items())[:n])
        visible = dict(expected)
        inserted = []
        if job == "replay" and not self.repaired:
            inserted = ["R1"]
            self.repaired = True
        if job != "read" and stage == "early" and not self.repaired:
            visible = {}
        facts = {
            "run": "1" * 16,
            "available": 10 - sum(visible.values()),
            "integrity": "ok",
            "reservations": visible,
            "receipts": expected,
            "open": job == "read" and stage == "early",
        }
        if job != "read":
            facts["inserted"] = inserted
        return {"stage": stage, "facts": facts, "boot": str(self.fork)}

    def capture(self, tag, stage):
        self.calls.append(("snap", stage))
        return ("p-" + stage, "frozen-" + stage)

    def stop(self, tag):
        self.calls.append(("stop", tag))


def valid():
    app = Simulator()
    doc = run_trial(app, "source", "1" * 16)
    return doc, app.calls


def test_one_point_three_independent_cold_copies():
    doc, calls = valid()
    result = certify(doc)
    assert len(result) == 5
    assert result["early-check"]["missing"] == ["R1"]
    assert result["early-repeat"]["missing"] == ["R1"]
    assert result["early-heal"]["missing"] == []
    assert sum(c[:2] == ("copy", "frozen-early") for c in calls) == 3
    assert sum(c[0] == "stop" for c in calls) == 6
    assert sum(c[0] == "snap" for c in calls) == 3
    assert not any(c[:2] == ("boot", "source") for c in calls)


@pytest.mark.parametrize(
    "bad",
    [
        lambda r: r["branches"].pop(),
        lambda r: r["branches"][4].update(boot=r["branches"][0]["boot"]),
        lambda r: r["branches"][2].update(parent="stale-disk"),
        lambda r: r["branches"][1]["checks"][-1].update(inserted=["R1"]),
        lambda r: r["branches"][1]["checks"][0].update(receipts={}),
        lambda r: r["branches"][0]["checks"][0].update(available=9),
        lambda r: r["branches"][0]["checks"][0].update(integrity="bad"),
        lambda r: r["cuts"][1].update(point=r["cuts"][0]["point"]),
        lambda r: r["cuts"][1]["live"].update(open=True),
        lambda r: r["after"].update(receipts={"R1": 2}),
        lambda r: r["branches"][4]["checks"][0].update(run="wrong"),
        lambda r: r["branches"][1].update(boot=r["source_boot"]),
        lambda r: r["branches"][0].update(disk=r["base"]),
        lambda r: r["branches"][4]["checks"][0].update(
            reservations={"R1": 2, "R2": 3, "R3": 1}
        ),
    ],
)
def test_tampering_is_detected(bad):
    report, _ = valid()
    bad(report)
    with pytest.raises(ProbeError):
        certify(report)


def test_fault_oracle_distinguishes_business_and_integrity_loss():
    report, _ = valid()
    row = report["branches"][0]["checks"][0]
    bad = copy.deepcopy(row)
    bad["integrity"] = "bad"
    with pytest.raises(ProbeError):
        evaluate(bad, row["receipts"], "1" * 16)
    assert evaluate(row, {"R1": 2}, "1" * 16) == {
        "missing": ["R1"],
        "gap": 2,
        "available": 10,
    }
