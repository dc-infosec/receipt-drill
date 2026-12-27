"""Inject one fault at a time, exclusively in disposable copies of the source."""

import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

TOP = Path(__file__).resolve().parents[1]
CASES = [
    ("skip the integrity check", "experiment", 'facts["integrity"] == "ok"', "True"),
    ("lose inventory", "experiment", "count + sum(stored.values()) == OPENING", "True"),
    ("drop parent identity", "experiment", 'b["parent"] == parents[stage]', "True"),
    ("share a boot", "experiment", "len(ids) == len(set(ids))", "True"),
    (
        "skip the second replay",
        "experiment",
        '["audit", "replay", "replay", "audit"]',
        '["audit", "replay", "audit"]',
    ),
    (
        "report repeated insert",
        "experiment",
        'facts["inserted"] == (["R1"] if i == 1 else [])',
        "True",
    ),
    (
        "ignore labels on cleanup",
        "backend",
        "obj.id == ident and obj.labels.get(LABEL) == self.run",
        "obj.id == ident",
    ),
    ("ignore caller identity", "backend", "p.of == machine", "True"),
    (
        "accept incomplete probes",
        "backend",
        'require(complete, "guest output ended before exit")',
        "pass",
    ),
    ("reuse live disk", "backend", "base == self.base or base in self.frozen", "True"),
    ("unconditional replay", "guest", "if key not in known:", "if True:"),
    (
        "allow duplicate journal IDs",
        "guest",
        'key != "R" + str(len(receipts) + 1)',
        "False",
    ),
    ("wrong initial quantity", "guest", 'reserve(db, "R1", 2)', 'reserve(db, "R1", 1)'),
    (
        "ignore disagreement",
        "cli",
        'canonical(row) == canonical({"t": t, **expected})',
        "True",
    ),
    ("accept clock reversal", "cli", 'last <= t <= doc["seconds"]', "True"),
]


def check():
    for name, module, before, after in [("original", "", "", ""), *CASES]:
        with TemporaryDirectory() as here:
            work = Path(here)
            for part in ("drill", "tests"):
                shutil.copytree(
                    TOP / part,
                    work / part,
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
            if module:
                path = work / "drill" / (module + ".py")
                code = path.read_text(encoding="utf-8")
                if code.count(before) != 1:
                    raise RuntimeError(f"stale injection: {name}")
                path.write_text(code.replace(before, after), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-B",
                    "-m",
                    "pytest",
                    "-q",
                    "--tb=short",
                    "-p",
                    "no:cacheprovider",
                ],
                check=False,
                cwd=work,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if not module and proc.returncode == 0 and " passed" in proc.stdout:
                print("original:", proc.stdout.rstrip().splitlines()[-1], flush=True)
            elif (
                module
                and proc.returncode == 1
                and "FAILED " in proc.stdout
                and "ERROR " not in proc.stdout
            ):
                print(
                    name,
                    "->",
                    next(
                        s for s in proc.stdout.splitlines() if s.startswith("FAILED ")
                    ).split(" - ")[0],
                    flush=True,
                )
            else:
                print(proc.stdout[-1600:], proc.stderr[-400:])
                raise RuntimeError(f"unexpected result: {name}")
    print(f"{len(CASES)}/{len(CASES)} mutations rejected")


if __name__ == "__main__":
    check()
