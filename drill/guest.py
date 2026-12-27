"""Synthetic shop running entirely inside a disposable OCI machine.

The caller observes receipts outside the machine at each barrier. The on-disk
receipt file is the independent replay input, never the only evidence of a promise.
"""

import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

OPENING = 10
GATES = ("early", "settled", "ordered")


def atomic_json(path, value):
    data = json.dumps(value, separators=(",", ":"), sort_keys=True)
    temporary = path.with_suffix(".incoming")
    with temporary.open("x", encoding="utf-8") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def validate_receipts(records):
    receipts = {}
    if type(records) is not list or not records:
        raise ValueError("missing receipt evidence")
    for row in records:
        if not isinstance(row, dict) or set(row) != {"id", "qty"}:
            raise ValueError("invalid receipt")
        key, qty = row["id"], row["qty"]
        if (
            key != "R" + str(len(receipts) + 1)
            or type(qty) is not int
            or not 0 < qty <= OPENING
        ):
            raise ValueError("invalid receipt sequence")
        receipts[key] = qty
    return receipts


def receive(root, key, qty):
    journal = root / "receipts.json"
    entries = json.loads(journal.read_bytes()) if journal.exists() else []
    entries.append({"id": key, "qty": qty})
    validate_receipts(entries)
    atomic_json(journal, entries)


def reserve(db, key, qty):
    db.execute("INSERT INTO reservations VALUES (?,?)", (key, qty))
    if (
        db.execute(
            "UPDATE shop SET available = available-? WHERE available>=?", (qty, qty)
        ).rowcount
        != 1
    ):
        raise ValueError("insufficient stock")


def read_state(root, db, run):
    rows = db.execute("SELECT run, available FROM shop").fetchall()
    if len(rows) != 1 or rows[0][0] != run:
        raise ValueError("identity mismatch")
    state = dict(db.execute("SELECT id,qty FROM reservations ORDER BY id"))
    receipts = validate_receipts(json.loads((root / "receipts.json").read_bytes()))
    return {
        "run": run,
        "available": rows[0][1],
        "reservations": state,
        "receipts": receipts,
        "open": db.in_transaction,
        "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
    }


def write_sequence(root, run, barrier):
    root.mkdir(mode=0o700)
    with closing(sqlite3.connect(root / "store.sqlite", isolation_level=None)) as db:
        mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode != "wal":
            raise RuntimeError("WAL mode unavailable")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute(
            "CREATE TABLE shop(run TEXT PRIMARY KEY, available INTEGER NOT NULL CHECK (available>=0))"
        )
        db.execute("INSERT INTO shop VALUES (?,?)", (run, OPENING))
        db.execute(
            "CREATE TABLE reservations(id TEXT PRIMARY KEY, qty INTEGER NOT NULL CHECK (qty>0))"
        )

        db.execute("BEGIN IMMEDIATE")
        reserve(db, "R1", 2)
        receive(root, "R1", 2)
        barrier("early", read_state(root, db, run))
        db.execute("COMMIT")
        barrier("settled", read_state(root, db, run))

        db.execute("BEGIN IMMEDIATE")
        reserve(db, "R2", 3)
        db.execute("COMMIT")
        receive(root, "R2", 3)
        barrier("ordered", read_state(root, db, run))

        # This witness must never be found in an earlier point.
        db.execute("BEGIN IMMEDIATE")
        reserve(db, "R3", 1)
        db.execute("COMMIT")
        receive(root, "R3", 1)
        return read_state(root, db, run)


def observe(root, run, replay=False):
    path = root / "store.sqlite"
    if not path.is_file():
        raise FileNotFoundError("missing recovery database")
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
    ) as db:
        db.execute("PRAGMA synchronous=FULL")
        inserted = []
        if replay:
            db.execute("BEGIN IMMEDIATE")
            before = read_state(root, db, run)
            known = before["reservations"]
            if (
                before["integrity"] != "ok"
                or before["available"] + sum(known.values()) != OPENING
                or any(before["receipts"].get(k) != v for k, v in known.items())
            ):
                raise ValueError("inconsistent state, refusing replay")
            for key, units in before["receipts"].items():
                if key not in known:
                    reserve(db, key, units)
                    inserted.append(key)
            db.execute("COMMIT")
        return {**read_state(root, db, run), "inserted": inserted}


def identify():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise TimeoutError("barrier was never released")


def agent(role, run, name="", *, store=Path("/var/tmp"), runtime=Path("/run")):
    if not re.fullmatch("[a-f0-9]{16}", run):
        raise ValueError("run must be a 16-character lowercase hex value")
    root = store / ("drill-" + run)
    status = runtime / ("drill-" + run + ".json")
    if role == "drive":

        def gate(stage, facts):
            ack = runtime / ("advance-" + run + "-" + stage)
            atomic_json(status, {"stage": stage, "boot": identify(), "facts": facts})
            wait_for(ack.exists, 300)

        final = write_sequence(root, run, gate)
        atomic_json(status, {"stage": "done", "boot": identify(), "facts": final})
        time.sleep(600)
        return {}
    if role == "read":
        return (
            json.loads(status.read_bytes()) if status.exists() else {"stage": "booting"}
        )
    if role == "next" and name in GATES:
        if json.loads(status.read_bytes())["stage"] != name:
            raise RuntimeError("barrier mismatch")
        (runtime / ("advance-" + run + "-" + name)).touch(exist_ok=False)
        return {"released": name}
    if role in {"audit", "replay"}:
        return {"boot": identify(), "facts": observe(root, run, role == "replay")}
    raise ValueError("unknown guest operation")


if __name__ == "__main__":
    print(json.dumps(agent(*sys.argv[1:]), separators=(",", ":")), flush=True)
