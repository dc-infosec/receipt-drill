"""Run a disposable drill or verify a shared capture without a cluster."""

import argparse
import json
import math
import os
import secrets
import sys
import time
from pathlib import Path

from .backend import Lab
from .experiment import ProbeError, certify, require, run_trial


def canonical(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))


def unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "repeated JSON key")
        out[key] = value
    return out


def load(text):
    return json.loads(text, object_pairs_hook=unique_pairs)


def expected_events(doc):
    for cut in doc["cuts"]:
        name = cut["stage"]
        yield {
            "action": "witness",
            "name": name,
            "live": cut["live"],
            "boot": doc["source_boot"],
        }
        yield {"action": "capture", "name": name, **cut}
    yield {"action": "complete", "live": doc["after"], "boot": doc["source_boot"]}
    for branch in doc["branches"]:
        yield {"action": "cold", **branch}


def check_events(doc, events):
    last = 0
    for expected, row in zip(expected_events(doc), events, strict=True):
        t = row["t"]
        require(
            type(t) in (int, float)
            and math.isfinite(t)
            and last <= t <= doc["seconds"],
            "invalid timeline",
        )
        require(
            canonical(row) == canonical({"t": t, **expected}),
            "timeline disagrees with report",
        )
        last = t


def small(path):
    with path.open("rb") as file:
        data = file.read(262145)
    require(len(data) <= 262144, "file larger than a drill record")
    return data


def verify(path):
    folder = path.is_dir()
    report = path / "report.json" if folder else path
    doc = load(small(report))
    result = certify(doc)
    if folder:
        check_events(
            doc, [load(line) for line in small(path / "events.jsonl").splitlines()]
        )
    return doc, result


def durable(file, line):
    file.write(line + "\n")
    file.flush()
    os.fsync(file.fileno())


def execute(base, out):
    """The host persists each witness before asking Virtax for its point."""
    import virtax

    out.mkdir(mode=0o700)
    run = secrets.token_hex(8)
    print(f"Run {run}  |  scope: receipt-drill={run}", flush=True)
    with (
        virtax.Client() as client,
        (out / "events.jsonl").open("x", encoding="utf8") as trace,
    ):
        disk = client.disk.get(base)
        require(
            disk.id == base
            and disk.ready
            and not disk.failed
            and not disk.doubtful
            and not disk.frozen,
            "use the full ID of a ready, trusted, unfrozen OCI disk",
        )
        lab = Lab(client, virtax, run, base)
        start = time.monotonic()

        def emit(event):
            t = round(time.monotonic() - start, 4)
            durable(trace, canonical({"t": t, **event}))
            print(
                f"{t:8.3f}  {event['action']:<10} {event.get('name', '')}", flush=True
            )

        try:
            doc = run_trial(lab, base, run, emit)
            doc["seconds"] = round(time.monotonic() - start, 4)
            certify(doc)
        finally:
            lab.cleanup()
    check_events(doc, [load(line) for line in small(out / "events.jsonl").splitlines()])
    with (out / "report.json").open("x", encoding="utf8") as report:
        durable(report, json.dumps(doc, sort_keys=True, indent=2))
    return verify(out)


def summary(doc, result):
    print("Run", doc["run"], " |  Evidence checks passed  | ", doc["seconds"], "s")
    print("Branch          SQLite   available   missing (last check)")
    for name, row in result.items():
        missing = ", ".join(row["missing"]) or "-"
        print(f"{name:16}ok       {row['available']:>2}          {missing}")
    print(
        "early-heal    R1 inserted once in two replays. Untouched sibling still lacks R1."
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    run = commands.add_parser("run", help="run in a disposable Virtax cluster")
    run.add_argument(
        "--base-disk", required=True, help="ID of trusted Python 3.12 slim OCI disk"
    )
    run.add_argument(
        "--out", type=Path, required=True, help="new local folder, never overwritten"
    )
    check = commands.add_parser(
        "verify", help="check a directory with events, or just one report"
    )
    check.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    try:
        summary(
            *(
                verify(args.path)
                if args.cmd == "verify"
                else execute(args.base_disk, args.out)
            )
        )
        return 0
    except ProbeError as exc:
        print(f"Drill failed: {exc}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - redact arbitrary SDK or transport errors
        # SDK messages can contain sensitive connection details.
        print(
            f"Drill failed ({type(exc).__name__}). Check inputs and local cluster state.",
            file=sys.stderr,
        )
    return 1
