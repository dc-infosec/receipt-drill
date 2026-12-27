"""Protocol and independent checks for the deliberately faulty receipt example."""

import hashlib
import math
import re
import time
from typing import Protocol

from .guest import GATES, OPENING

PLAN = ("early-check", "early-heal", "early-repeat", "settled-check", "ordered-check")
ACKS = {
    "early": {"R1": 2},
    "settled": {"R1": 2},
    "ordered": {"R1": 2, "R2": 3},
    "done": {"R1": 2, "R2": 3, "R3": 1},
}
SCHEMA = "receipt-drill-1"


class ProbeError(RuntimeError):
    """Missing or contradictory evidence invalidates a run."""


class Lab(Protocol):
    def copy(self, base, label): ...
    def boot(self, disk, role, label): ...
    def check(self, machine, operation, step=""): ...
    def capture(self, machine, stage): ...
    def stop(self, machine): ...


def require(condition, reason):
    if not condition:
        raise ProbeError(reason)


def short(value):
    require(isinstance(value, str) and value, "missing resource identity")
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def read_at(lab, machine, name, limit=60):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        row = lab.check(machine, "read")
        if row.get("stage") == name:
            return row
        time.sleep(0.12)
    raise ProbeError(f"writer did not reach {name}")


def elapsed(start):
    return round(time.monotonic() - start, 4)


def run_trial(lab: Lab, base, run, emit=lambda _: None):
    """Never boot the base. A missing receipt is an expected positive control."""
    t0 = time.monotonic()
    source_disk = lab.copy(base, "source")
    require(source_disk != base, "writer copy aliases the base")
    machine = lab.boot(source_disk, "drive", "source")
    doc = {
        "schema": SCHEMA,
        "run": run,
        "base": short(base),
        "source_disk": short(source_disk),
        "cuts": [],
        "branches": [],
    }
    frozen = {}
    for name in GATES:
        event = read_at(lab, machine, name)
        boot = short(event["boot"])
        require(
            doc.setdefault("source_boot", boot) == boot,
            "source rebooted during capture",
        )
        emit({"action": "witness", "name": name, "live": event["facts"], "boot": boot})
        start = time.monotonic()
        point, parent = lab.capture(machine, name)
        frozen[name] = parent
        doc["cuts"].append(
            {
                "stage": name,
                "point": short(point),
                "frozen": short(parent),
                "live": event["facts"],
                "ready_s": elapsed(start),
            }
        )
        emit({"action": "capture", "name": name, **doc["cuts"][-1]})
        require(
            lab.check(machine, "next", name) == {"released": name},
            "writer rejected advance",
        )
    last = read_at(lab, machine, "done")
    require(
        short(last["boot"]) == doc["source_boot"], "source restarted before completion"
    )
    doc["after"] = last["facts"]
    emit({"action": "complete", "live": doc["after"], "boot": doc["source_boot"]})
    lab.stop(machine)
    for tag in PLAN:
        stage, mode = tag.split("-")
        start = time.monotonic()
        parent = frozen[stage]
        disk = lab.copy(parent, tag)
        require(
            disk not in (parent, base, source_disk),
            "cold boot did not get a fresh copy",
        )
        child = lab.boot(disk, "audit", tag)
        commands = (
            ["audit"] if mode != "heal" else ["audit", "replay", "replay", "audit"]
        )
        branch = {
            "name": tag,
            "disk": short(disk),
            "parent": short(parent),
            "checks": [],
        }
        for operation in commands:
            event = lab.check(child, operation)
            boot = short(event["boot"])
            require(
                branch.setdefault("boot", boot) == boot,
                "branch rebooted between checks",
            )
            branch["checks"].append(event["facts"])
            branch.setdefault("probe_s", elapsed(start))
        lab.stop(child)
        doc["branches"].append(branch)
        emit({"action": "cold", **branch})
    doc["seconds"] = elapsed(t0)
    return doc


def quantities(obj):
    return type(obj) is dict and all(
        isinstance(k, str) and type(v) is int and 0 < v <= OPENING
        for k, v in obj.items()
    )


def evaluate(facts, promises, run):
    """Check external obligations independently of SQLite's own integrity test."""
    require(facts["run"] == run, "different experiment")
    require(facts["integrity"] == "ok", "database integrity failure")
    require(
        quantities(promises)
        and quantities(facts["receipts"])
        and facts["receipts"] == promises,
        "receipt journal differs from the host witness",
    )
    stored = facts["reservations"]
    require(
        quantities(stored) and all(promises.get(k) == v for k, v in stored.items()),
        "reservation changed or came from the future",
    )
    count = facts["available"]
    require(
        type(count) is int
        and 0 <= count <= OPENING
        and count + sum(stored.values()) == OPENING,
        "stock and reservations disagree",
    )
    missing = sorted(promises.keys() - stored.keys())
    return {
        "missing": missing,
        "gap": sum(promises[k] for k in missing),
        "available": count,
    }


def _certify(doc):
    run = doc["run"]
    require(
        doc["schema"] == SCHEMA and re.fullmatch("[0-9a-f]{16}", run), "invalid run"
    )
    cuts = doc["cuts"]
    branches = doc["branches"]
    require([s["stage"] for s in cuts] == list(GATES), "wrong capture sequence")
    require([s["name"] for s in branches] == list(PLAN), "incomplete restore matrix")
    ids = [doc["base"], doc["source_disk"], doc["source_boot"]]
    parents = {}
    for c in cuts:
        ids.extend((c["point"], c["frozen"]))
        name = c["stage"]
        parents[name] = c["frozen"]
        require(c["live"]["open"] is (name == "early"), "wrong transaction boundary")
        require(
            not evaluate(c["live"], ACKS[name], run)["missing"],
            "missing writer reservation",
        )
    require(
        doc["after"]["open"] is False
        and not evaluate(doc["after"], ACKS["done"], run)["missing"],
        "completion witness missing",
    )
    results = {}
    for b in branches:
        ids.extend((b["disk"], b["boot"]))
        stage, mode = b["name"].split("-")
        require(b["parent"] == parents[stage], "wrong frozen parent")
        checks = b["checks"]
        require(len(checks) == (4 if mode == "heal" else 1), "wrong probe count")
        for i, facts in enumerate(checks):
            require(facts["open"] is False, "cold probe left a transaction open")
            require(
                facts["inserted"] == (["R1"] if i == 1 else []),
                "replay repeated a write",
            )
            result = evaluate(facts, ACKS[stage], run)
            expect = ["R1"] if stage == "early" and i == 0 else []
            require(
                result["missing"] == expect,
                "observed result does not reproduce the control",
            )
            results[b["name"]] = result
    require(
        all(re.fullmatch("[0-9a-f]{16}", k) for k in ids) and len(ids) == len(set(ids)),
        "resource or boot identity reused",
    )
    times = [
        doc["seconds"],
        *(c["ready_s"] for c in cuts),
        *(b["probe_s"] for b in branches),
    ]
    require(
        all(
            type(t) in (int, float) and math.isfinite(t) and 0 <= t <= doc["seconds"]
            for t in times
        ),
        "invalid timing",
    )
    return results


def certify(doc):
    """Test internal consistency of a report. This cannot authenticate its author."""
    try:
        return _certify(doc)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise ProbeError("invalid evidence format") from exc
