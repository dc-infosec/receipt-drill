from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest
from test_backend import RUN, SDK, Exit, Out, own

from drill import backend, guest
from drill.experiment import ProbeError, read_at


def test_inside_barriers_and_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(guest, "identify", lambda: "boot")
    call = lambda *args: guest.agent(*args, store=tmp_path, runtime=tmp_path)
    monkeypatch.setattr(guest.time, "sleep", lambda _: None)
    names = iter(guest.GATES)
    caught = []

    def advance(check, seconds):
        stage = next(names)
        assert seconds > 0 and not check()
        row = call("read", RUN)
        assert row["stage"] == stage
        assert row["boot"] == "boot"
        caught.append(row["facts"]["open"])
        with pytest.raises(RuntimeError):
            call("next", RUN, "settled" if stage == "early" else "early")
        assert call("next", RUN, stage) == {"released": stage}
        assert check()

    monkeypatch.setattr(guest, "wait_for", advance)
    assert call("read", RUN) == {"stage": "booting"}
    assert call("drive", RUN) == {}
    assert caught == [True, False, False]
    assert call("read", RUN)["stage"] == "done"
    assert call("audit", RUN)["facts"]["available"] == 4
    assert call("replay", RUN)["facts"]["inserted"] == []
    with pytest.raises(ValueError):
        call("audit", "../")
    with pytest.raises(ValueError):
        call("untrusted", RUN)


def test_withheld_advance_times_out():
    guest.wait_for(lambda: True, 10)
    with pytest.raises(TimeoutError):
        guest.wait_for(lambda: False, 0)
    with pytest.raises(ProbeError):
        read_at(Mock(), "m", "later", 0)


def test_no_partial_replay_when_journal_would_overdraw(tmp_path):
    root = tmp_path / "example"
    guest.write_sequence(root, RUN, lambda *_: None)
    guest.receive(root, "R4", 2)
    guest.receive(root, "R5", 4)
    with pytest.raises(ValueError, match="insufficient"):
        guest.observe(root, RUN, replay=True)
    doc = guest.observe(root, RUN)
    assert doc["available"] == 4 and "R4" not in doc["reservations"]


class Transcript:
    def __init__(self):
        self.done = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def __iter__(self):
        assert self.done
        return iter([Out(b'{"stage":"early"}'), Exit(0)])

    def end(self):
        self.done = True


def test_sdk_lifecycle_and_frozen_ancestry(monkeypatch):
    client = Mock()
    sdk = Box(**vars(SDK), FromOci=Mock(side_effect=lambda **kw: kw))
    disk = own("mine")
    frozen = own("ice")
    frozen.frozen = True
    client.disk.get.side_effect = {"mine": disk, "ice": frozen}.__getitem__
    client.disk.copy.return_value = disk
    client.disk.ready.return_value = disk
    app = backend.Lab(client, sdk, RUN, "base")
    assert app.copy("base", "source") == "mine"
    machine = own("A")
    machine.phase = machine.wanted = "running"
    client.machine.get.return_value = client.machine.create.return_value = machine
    assert app.boot("mine", "drive", "source") == "A"
    a = client.machine.create.call_args
    assert a.args == ({"disk": "mine"},)
    assert a.kwargs["devices"] == [] and a.kwargs["command"] == ["python3"]
    assert a.kwargs["args"][-2:] == ["drive", RUN]
    client.inside.exec.return_value = Transcript()
    assert app.check("A", "read") == {"stage": "early"}
    p = own("P")
    p.of = "A"
    p.disks = [Box(name="boot", disk="ice")]
    client.machine.capture.return_value = client.point.ready.return_value = p
    assert app.capture("A", "early") == ("P", "ice")
    with pytest.raises(ProbeError):
        app.boot("ice", "audit", "no")
    with pytest.raises(ProbeError, match="unexpected parent disk"):
        app.copy("mine", "no")
    assert client.disk.copy.call_count == 1
    with pytest.raises(ProbeError):
        app.check("A", "bad-command")
    with pytest.raises(ProbeError):
        app._until("A", "stopped")
    with pytest.raises(ProbeError):
        app._until("A", "running", 0)
    client.machine.stop.side_effect = lambda *a, **kw: setattr(
        client.machine.get, "return_value", own("A")
    )
    app.stop("A")
    client.machine.stop.assert_called_once_with("A", force=True)


def test_no_capture_after_label_changed():
    client = Mock()
    app = backend.Lab(client, SDK, RUN, "base")
    app.remember("machine", own("x"))
    other = own("x")
    other.labels = {}
    client.machine.get.return_value = other
    with pytest.raises(ProbeError):
        app.capture("x", "early")
    client.machine.capture.assert_not_called()


def test_duplicate_json_keys_are_rejected():
    from drill.cli import load

    with pytest.raises(ProbeError):
        load('{"name":"a","name":"b"}')
