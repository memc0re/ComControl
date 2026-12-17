"""Controller assignment by USB serial number (fake sysfs, simulated transport)."""

import errno
import os
import socket
import threading
import time

import pytest
from fastapi.testclient import TestClient

from comcontrol.commander import cli, hidraw
from comcontrol.commander.hidraw import DeviceEntry, DeviceIdentity
from comcontrol.config_store import ConfigStore
from comcontrol.db import Database
from comcontrol.hardware import adapter as adapter_mod
from comcontrol.hardware.adapter import ConnectError, HidrawConnector
from comcontrol.hardware.simulator import make_preset
from comcontrol.main import build

from .conftest import Env, FakeClock, _no_loop, test_settings
from .test_hardware import sysfs  # noqa: F401  (fixture)

PRO = "1b1c:0c10"
A, B = "AAAA1111", "BBBB2222"


def dev(node: str, port: str, serial: str | None = None) -> tuple:
    return (node, PRO, port, "hid-generic", serial)


@pytest.fixture
def opened(monkeypatch):
    """Replace the hidraw transport by the simulator; records what was opened."""
    entries = []

    def fake_open(entry, timeout):
        entries.append(entry)
        return make_preset("minimal")

    monkeypatch.setattr(adapter_mod, "HidrawTransport", fake_open)
    return entries


@pytest.fixture
def hw(tmp_path, opened):
    """Backend in hardware mode on a persistent data directory."""
    running = []

    def stop():
        while running:
            client, db = running.pop()
            client.__exit__(None, None, None)
            db.close()

    def start(**settings) -> Env:
        stop()
        app, rt, db = build(test_settings(tmp_path / "data", simulate=None, **settings))
        rt.mono = FakeClock()
        rt._loop = _no_loop
        client = TestClient(app, base_url="http://testserver")
        client.__enter__()
        running.append((client, db))
        env = Env(client, rt, None, rt.mono)
        env.login()
        return env

    yield start
    stop()


def device(env: Env) -> dict:
    return env.client.get("/api/v1/device").json()


def assign(env: Env, usb_path: str, serial: str | None):
    return env.client.post("/api/v1/device/assign", headers=env.h,
                           json={"revision": env.revision(), "usb_path": usb_path, "serial": serial})


# --- discovery ----------------------------------------------------------------

def test_serial_is_read_from_sysfs(sysfs):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2", A), dev("hidraw4", "1-5", None)])
    assert hidraw.find_devices() == [DeviceEntry("/dev/hidraw3", "1-4.2", A), DeviceEntry("/dev/hidraw4", "1-5")]


@pytest.mark.parametrize("raw", [None, "", "000000", "AB\x01CD", "��", "x" * 65])
def test_unusable_serials(raw):
    assert hidraw.usable_serial(raw) is None


def test_cli_lists_serial(sysfs, capsys):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2", A)])
    assert cli.main(["list"]) == 0
    assert A in capsys.readouterr().out


# --- connector ----------------------------------------------------------------

@pytest.mark.parametrize(("node", "port"), [("hidraw3", "1-4.2"), ("hidraw0", "3-1.1.3")])
def test_found_by_serial_at_any_port(sysfs, opened, node, port):  # noqa: F811
    sysfs([dev("hidraw7", "1-9", B), dev(node, port, A)])
    c = HidrawConnector(DeviceIdentity(serial=A))
    c.open()
    assert [e.serial for e in opened] == [A] and (c.usb_path, c.serial) == (port, A)


@pytest.mark.parametrize(
    ("identity", "attached", "code"),
    [
        # another controller, even at the port used before, is never taken over
        (DeviceIdentity(serial=A), [dev("hidraw3", "1-4.2", B)], "device_not_found"),
        (DeviceIdentity(serial=A), [dev("hidraw3", "1-4.2", None)], "device_not_found"),
        (DeviceIdentity(serial=A), [dev("hidraw3", "1-4.2", A), dev("hidraw4", "1-5", A)], "device_serial_duplicate"),
        (DeviceIdentity(usb_path="1-5"), [dev("hidraw3", "1-4.2", A), dev("hidraw4", "1-5", A)],
         "device_serial_duplicate"),
        # no serial number at another port, but not the only controller
        (DeviceIdentity(usb_path="1-4.2", path_only=True), [dev("hidraw3", "1-5"), dev("hidraw4", "1-6")],
         "device_not_found"),
        (DeviceIdentity(usb_path="1-4.2", path_only=True), [dev("hidraw3", "1-5"), dev("hidraw4", "1-6", B)],
         "device_not_found"),
        # the only controller, but it has a serial number: never taken over
        (DeviceIdentity(usb_path="1-4.2", path_only=True), [dev("hidraw3", "1-5", B)], "device_not_found"),
        # never assigned: the administrator has to choose, even with one device
        (None, [dev("hidraw3", "1-5")], "device_not_assigned"),
        # assigned as "no serial number": a device that has one is a different device
        (DeviceIdentity(usb_path="1-4.2", path_only=True), [dev("hidraw3", "1-4.2", B)], "device_not_found"),
    ],
)
def test_wrong_or_ambiguous_device_is_never_opened(sysfs, opened, identity, attached, code):  # noqa: F811
    sysfs(attached)
    with pytest.raises(ConnectError) as exc:
        HidrawConnector(identity).open()
    assert exc.value.code == code and opened == []


# --- backend --------------------------------------------------------------------

def test_existing_path_assignment_becomes_serial_and_survives_port_change(sysfs, hw, tmp_path):  # noqa: F811
    (tmp_path / "data").mkdir()
    db = Database(tmp_path / "data" / "comcontrol.sqlite3")  # as written by older versions
    db.migrate()
    db.query("INSERT INTO meta (key, value) VALUES ('device_usb_path', '1-4.2')")
    db.close()
    sysfs([dev("hidraw3", "1-4.2", A)])
    env = hw()
    rev = env.revision()
    env.tick()
    d = device(env)
    assert d["connection"] == "connected" and d["assigned_serial"] == A and d["assigned_usb_path"] is None
    assert env.revision() == rev

    # "reboot": other port, other hidraw number; the old port holds another controller
    sysfs([dev("hidraw0", "1-4.2", B), dev("hidraw9", "2-1", A)])
    env = hw(usb_path="1-4.2")  # a left-over environment value is ignored
    env.tick()
    d = device(env)
    assert d["connection"] == "connected" and (d["serial"], d["usb_path"]) == (A, "2-1")


def test_path_assignment_is_kept_while_the_device_is_absent(sysfs, hw):  # noqa: F811
    sysfs([dev("hidraw3", "1-5", B)])
    env = hw(usb_path="1-4.2")
    env.tick()
    d = device(env)
    assert d["error_code"] == "device_not_found" and d["assigned_usb_path"] == "1-4.2" and d["assigned_serial"] is None
    assert d["usb_path"] is None


def test_first_assignment_through_the_api(sysfs, hw, opened):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2", A), dev("hidraw4", "1-5", B)])
    env = hw()
    env.tick()
    assert device(env)["error_code"] == "device_not_assigned" and opened == []
    devices = env.client.get("/api/v1/device/candidates").json()["devices"]
    assert devices[0] == {"usb_path": "1-4.2", "serial": A, "product": None, "duplicate_serial": False}
    assert assign(env, "1-5", B).status_code == 200
    env.tick()
    assert device(env)["assigned_serial"] == B and [e.serial for e in opened] == [B]


def test_assignment_rejects_changed_and_duplicate_devices(sysfs, hw):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2", A), dev("hidraw4", "1-5", A), dev("hidraw5", "1-6", B)])
    env = hw()
    for port, serial, code in [("1-6", A, "device_changed"), ("1-6", None, "device_changed"),
                               ("1-7", B, "device_changed"), ("1-5", A, "device_serial_duplicate")]:
        r = assign(env, port, serial)
        assert r.status_code == 409 and r.json()["error"]["code"] == code
    flags = [d["duplicate_serial"] for d in env.client.get("/api/v1/device/candidates").json()["devices"]]
    assert flags == [True, True, False]
    assert device(env)["assigned_serial"] is None


def test_device_without_serial_stays_assigned_by_port(sysfs, hw):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2")])
    env = hw()
    assert assign(env, "1-4.2", None).status_code == 200
    env.tick()
    d = device(env)
    assert d["connection"] == "connected" and d["assigned_usb_path"] == "1-4.2" and d["assigned_serial"] is None

    sysfs([dev("hidraw3", "1-4.2", B)])  # replaced by a controller with serial number
    env = hw()
    env.tick()
    assert device(env)["error_code"] == "device_not_found" and device(env)["assigned_serial"] is None


@pytest.mark.parametrize("assigned_by", ["api", "environment"])
def test_only_device_without_serial_is_found_at_any_port(sysfs, hw, assigned_by):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2")])
    if assigned_by == "api":
        env = hw()
        assert assign(env, "1-4.2", None).status_code == 200
        env.tick()
        assert device(env)["connection"] == "connected"
    else:  # moved before the first connection of this version
        env = hw(usb_path="1-4.2")
    rev = env.revision()

    sysfs([dev("hidraw9", "2-1")])
    env = hw()
    env.tick()
    d = device(env)
    assert d["connection"] == "connected" and (d["usb_path"], d["assigned_usb_path"]) == ("2-1", "2-1")
    assert env.revision() == rev

    # the new port is the one that counts once a second controller is attached
    sysfs([dev("hidraw3", "1-4.2"), dev("hidraw9", "2-1")])
    env = hw()
    env.tick()
    assert device(env)["usb_path"] == "2-1"


def test_stale_revision_does_not_assign(sysfs, hw):  # noqa: F811
    sysfs([dev("hidraw3", "1-4.2", A)])
    env = hw()
    r = env.client.post("/api/v1/device/assign", headers=env.h,
                        json={"revision": env.revision() + 5, "usb_path": "1-4.2", "serial": A})
    assert r.status_code == 409 and r.json()["error"]["code"] == "revision_conflict"
    assert ConfigStore(env.rt.db).device_identity() is None and env.rt.adapter.connector.identity is None


# --- unplugging -----------------------------------------------------------------

def transport_on(fd: int) -> hidraw.HidrawTransport:
    t = object.__new__(hidraw.HidrawTransport)
    t._fd, t.timeout = fd, 0.1
    return t


def test_unplugged_hidraw_device_is_a_transport_error(monkeypatch):
    """An unplugged hidraw node is readable and answers with EIO (seen on real hardware)."""
    reader, writer = os.pipe()
    os.close(writer)

    def eio(fd, n):
        raise OSError(errno.EIO, "Input/output error")

    t = transport_on(reader)
    with monkeypatch.context() as m:
        m.setattr(hidraw.os, "read", eio)
        with pytest.raises(hidraw.TransportError):
            t.exchange(bytes(64))
    with pytest.raises(hidraw.TransportError):  # end of file must not loop forever
        t.exchange(bytes(64))
    t.close()


def test_late_answer_is_not_taken_for_the_next_one(caplog):
    """Answers carry no command: a late one would shift all following values."""
    ours, device_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    ours.setblocking(False)
    t = transport_on(ours.detach())

    def answer(*payloads: bytes) -> None:
        for payload in payloads:
            device_end.recv(65)
            device_end.send(payload)

    def serve() -> None:
        device_end.recv(65)  # first request: not answered in time
        device_end.recv(65)  # the repeated request: now both answers arrive
        device_end.send(b"first")
        time.sleep(0.05)
        device_end.send(b"second")
        answer(b"next", b"after")

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    with pytest.raises(hidraw.ResponseTimeout):
        t.exchange(bytes(64))
    with caplog.at_level("WARNING", logger="comcontrol.commander"):
        assert t.exchange(bytes(64)) == b"first"
    assert "late answer" in caplog.text
    assert t.exchange(bytes(64)) == b"next"
    started = time.monotonic()
    assert t.exchange(bytes(64)) == b"after"
    assert time.monotonic() - started < hidraw.LATE_ANSWER_WAIT  # no permanent delay
    server.join(5)
    device_end.close()
    t.close()


@pytest.mark.parametrize("error", [hidraw.TransportError("I/O error"), OSError(errno.EIO, "unexpected")])
def test_moved_to_another_port_while_running(sysfs, hw, monkeypatch, error):  # noqa: F811
    sims = []

    def fake_open(entry, timeout):
        sims.append(make_preset("minimal"))
        return sims[-1]

    monkeypatch.setattr(adapter_mod, "HidrawTransport", fake_open)
    sysfs([dev("hidraw8", "1-4.2", A)])
    env = hw()
    assert assign(env, "1-4.2", A).status_code == 200
    env.tick()
    assert device(env)["usb_path"] == "1-4.2"

    def gone(frame):
        raise error

    sims[0].exchange = gone
    sysfs([])
    env.tick()
    assert device(env)["error_code"] == "device_io_error"
    assert env.client.get("/api/v1/health").json()["hardware"] == "unavailable"
    env.tick()
    assert device(env)["error_code"] == "device_not_found"

    sysfs([dev("hidraw9", "3-1", A)])
    env.tick()
    d = device(env)
    assert d["connection"] == "connected" and d["usb_path"] == "3-1" and len(sims) == 2
