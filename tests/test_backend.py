from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from drill.backend import Lab, read_result
from drill.experiment import ProbeError


class Signal:
    pass


class Exit:
    def __init__(self, code):
        self.code = code


class Out:
    def __init__(self, b):
        self.bytes = b


class Err(Out):
    pass


class Absent(Exception):
    pass


SDK = NS(Output=Out, Errors=Err, Exited=Exit, Signalled=Signal, NotFound=Absent)
RUN = "ed5b86fe02aebfe1"


def test_typed_guest_stream_is_complete():
    out = read_result(SDK, [Out(b'{"result"'), Out(b": 2}"), Exit(0)])
    assert out == {"result": 2}


@pytest.mark.parametrize(
    "stream",
    [
        [Exit(1)],
        [Out(b"{}")],
        [Signal()],
        [Out(b"{}"), Exit(0), Exit(0)],
        [Err(b"noisy"), Exit(0)],
        [Out(b"a" * 20000), Exit(0)],
        [Out(b"["), Exit(0)],
        [Out(b"[]"), Exit(0)],
    ],
)
def test_failed_guest_exec_is_not_a_valid_probe(stream):
    with pytest.raises(ProbeError):
        read_result(SDK, stream)


def own(ident):
    return NS(
        id=ident,
        labels={"receipt-drill": RUN},
        ready=True,
        failed=None,
        doubtful=None,
        phase="stopped",
        wanted="stopped",
    )


def test_cleanup_does_not_touch_unowned_or_base_disks():
    client = Mock()
    client.disk.get.return_value = NS(id="wrong", labels={})
    lab = Lab(client, SDK, RUN, "base")
    with pytest.raises(ProbeError):
        lab.boot("base", "drive", "writer")
    with pytest.raises(ProbeError):
        lab.stop("user")
    client.machine.create.assert_not_called()
    client.machine.stop.assert_not_called()
    with pytest.raises(ProbeError):
        lab.remember("disk", own("base"))
    item = own("mine")
    lab.remember("disk", item)
    with pytest.raises(ProbeError):
        lab.cleanup()
    client.disk.remove.assert_not_called()
    client.disk.get.return_value = item
    lab.cleanup()
    client.disk.remove.assert_called_once_with("mine")


def test_cleanup_in_reverse_even_if_an_earlier_resource_vanished():
    calls = []
    c = Mock()
    lab = Lab(c, SDK, RUN, "base")
    for kind, key in [
        ("disk", "data"),
        ("machine", "example"),
        ("point", "frozen"),
        ("disk", "next"),
    ]:
        lab.remember(kind, own(key))
        api = getattr(c, kind)
        api.get.side_effect = own
        api.remove.side_effect = lambda k: calls.append(k)
    c.point.get.side_effect = Absent
    lab.cleanup()
    assert calls == ["next", "example", "data"]
    lab.cleanup()
    assert calls == ["next", "example", "data"]


def test_ready_checks_and_wrong_point_owners_are_rejected():
    c = Mock()
    lab = Lab(c, SDK, RUN, "base")
    c.disk.copy.return_value = own("copy")
    failed = own("copy")
    failed.doubtful = "set"
    c.disk.ready.return_value = failed
    with pytest.raises(ProbeError):
        lab.copy("base", "source")
    assert lab.owns("disk", "copy")
    lab.remember("machine", own("m"))
    c.machine.get.return_value = own("m")
    c.machine.capture.return_value = own("p")
    p = own("p")
    p.of = "unrelated-machine"
    p.disks = [NS(name="boot", disk="frozen")]
    c.point.ready.return_value = p
    frozen = own("frozen")
    frozen.frozen = True
    c.disk.get.return_value = frozen
    with pytest.raises(ProbeError, match="connection to the writer"):
        lab.capture("m", "early")
    c.disk.get.assert_not_called()
