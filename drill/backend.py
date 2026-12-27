"""Small, run-scoped Virtax backend. No shell, network devices or in-place boots."""

import json
import time
from datetime import timedelta
from pathlib import Path

from . import guest
from .experiment import ProbeError, require

PROGRAM = Path(guest.__file__).read_text(encoding="utf-8")
LABEL = "receipt-drill"


def read_result(sdk, stream):
    output = bytearray()
    complete = False
    for message in stream:
        require(not complete, "output after exit")
        if isinstance(message, sdk.Errors):
            raise ProbeError("guest reported an error on stderr")
        if isinstance(message, sdk.Output):
            output.extend(message.bytes)
            require(len(output) <= 16384, "oversize guest output")
        elif isinstance(message, sdk.Exited):
            require(message.code == 0, "guest exited unsuccessfully")
            complete = True
        else:
            raise ProbeError("unexpected guest stream event")
    require(complete, "guest output ended before exit")
    try:
        value = json.loads(output)
    except (ValueError, UnicodeError) as exc:
        raise ProbeError("guest returned malformed output") from exc
    require(isinstance(value, dict), "expected a guest object")
    return value


class Lab:
    """Records ownership as soon as the cluster returns an ID, before readiness."""

    def __init__(self, client, sdk, run, base):
        self.client = client
        self.sdk = sdk
        self.run = run
        self.base = base
        self.created = []
        self.frozen = set()

    def _describe(self, label):
        return {"labels": {LABEL: self.run}, "name": "rd-" + self.run[:8] + "-" + label}

    def owns(self, kind, ident):
        return (kind, ident) in self.created

    def remember(self, kind, obj):
        require(kind in {"machine", "disk", "point"}, "unrecognised resource")
        require(
            obj.id and obj.id != self.base and obj.id not in self.frozen,
            "alias to preserved disk",
        )
        require(obj.labels.get(LABEL) == self.run, "missing ownership label")
        require(not self.owns(kind, obj.id), "duplicate resource")
        self.created.append((kind, obj.id))
        return obj.id

    def _check_owner(self, kind, ident):
        require(self.owns(kind, ident), "outside this experiment")
        obj = getattr(self.client, kind).get(ident)
        require(
            obj.id == ident and obj.labels.get(LABEL) == self.run, "ownership changed"
        )
        return obj

    def copy(self, base, label):
        require(base == self.base or base in self.frozen, "unexpected parent disk")
        item = self.client.disk.copy(base, **self._describe(label))
        ident = self.remember("disk", item)
        ready = self.client.disk.ready(ident)
        require(
            ready.id == ident
            and ready.ready
            and not ready.failed
            and not ready.doubtful,
            "copy did not become usable",
        )
        return ident

    def _until(self, ident, target, seconds=90):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            machine = self._check_owner("machine", ident)
            if machine.phase == target and machine.wanted == target:
                return
            if machine.wanted != target:
                raise ProbeError(f"machine no longer headed to {target}")
            time.sleep(0.2)
        raise ProbeError(f"machine did not reach {target}")

    def boot(self, disk, role, label):
        require(role in {"drive", "audit"}, "unsupported boot role")
        self._check_owner("disk", disk)
        # Never pass a point as start. Only its copied disk is used in a recovery boot.
        argv = (
            ["python3", "-I", "-u", "-c", PROGRAM, "drive", self.run]
            if role == "drive"
            else ["sleep", "1200"]
        )
        start = self.sdk.FromOci(disk=disk)
        placed = self.client.machine.create(
            start,
            cpus=1,
            memory=384 * 1024**2,
            command=[argv[0]],
            args=argv[1:],
            devices=[],
            **self._describe(label),
        )
        ident = self.remember("machine", placed)
        self._until(ident, "running")
        return ident

    def check(self, machine, operation, step=""):
        require(operation in {"read", "audit", "replay", "next"}, "unknown probe")
        self._check_owner("machine", machine)
        command = ["python3", "-I", "-c", PROGRAM, operation, self.run, step]
        with self.client.inside.exec(
            machine, command, timeout=timedelta(seconds=25)
        ) as stream:
            stream.end()
            return read_result(self.sdk, stream)

    def capture(self, machine, stage):
        self._check_owner("machine", machine)
        point = self.client.machine.capture(machine, **self._describe(stage))
        ident = self.remember("point", point)
        p = self.client.point.ready(ident)
        require(
            p.id == ident
            and p.of == machine
            and p.ready
            and not p.failed
            and not p.doubtful,
            "capture lacks a sound connection to the writer",
        )
        require(
            len(p.disks) == 1 and p.disks[0].name == "boot",
            "expected a single boot disk",
        )
        frozen = p.disks[0].disk
        d = self.client.disk.get(frozen)
        require(
            d.id == frozen and d.frozen and d.ready and not d.doubtful and not d.failed,
            "frozen disk is not usable",
        )
        require(
            frozen != self.base
            and not self.owns("disk", frozen)
            and frozen not in self.frozen,
            "invalid frozen disk identity",
        )
        self.frozen.add(frozen)
        return ident, frozen

    def stop(self, machine):
        obj = self._check_owner("machine", machine)
        if obj.wanted != "stopped" or obj.phase != "stopped":
            self.client.machine.stop(machine, force=True)
            self._until(machine, "stopped")

    def cleanup(self):
        failures = []
        for kind, ident in reversed(self.created.copy()):
            try:
                if kind == "machine":
                    self.stop(ident)
                else:
                    self._check_owner(kind, ident)
                getattr(self.client, kind).remove(ident)
            except self.sdk.NotFound:
                pass
            except Exception as exc:  # noqa: BLE001 - continue with all remaining resources, without logging SDK details
                failures.append(f"{kind} {type(exc).__name__}")
                continue
            self.created.remove((kind, ident))
        if failures:
            raise ProbeError(
                "cleanup incomplete for run "
                + self.run
                + " ("
                + ", ".join(failures)
                + ")"
            )
