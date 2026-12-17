"""Linux hidraw discovery and transport (stdlib only).

Only the Commander PRO (USB 1b1c:0c10) is ever opened.  Other Corsair devices
(AIO, PSU) may be attached to the same machine and must never be touched.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import select
import time
from dataclasses import dataclass
from pathlib import Path

from .protocol import REPORT_LENGTH, RESPONSE_LENGTH

log = logging.getLogger("comcontrol.commander")

VENDOR_ID = 0x1B1C
PRODUCT_ID = 0x0C10
DEFAULT_TIMEOUT = 1.0
# After a missing answer: how long to wait for it behind the next answer.
LATE_ANSWER_WAIT = 0.2

_SYSFS = Path("/sys/class/hidraw")
# Directory holding the hidraw device nodes.  A container may see the host's
# /dev under another path (bind mount), so that reconnects with a new
# hidrawN number stay visible without restarting the container.
_DEV = os.environ.get("COMCONTROL_DEV_DIR", "/dev")
_HID_ID = re.compile(r"^HID_ID=[0-9A-Fa-f]+:([0-9A-Fa-f]+):([0-9A-Fa-f]+)$", re.M)
_USB_PORT = re.compile(r"^\d+-\d+(\.\d+)*$")
_SERIAL = re.compile(r"^[!-~]([ -~]{0,62}[!-~])?$")


class TransportError(Exception):
    """I/O failure or timeout while talking to the device."""


class ResponseTimeout(TransportError):
    """The request was written, but no answer arrived in time."""


@dataclass(frozen=True)
class DeviceEntry:
    node: str       # e.g. /dev/hidraw8 (may change, not an identity)
    usb_path: str   # e.g. 1-2.3 (physical port path, changes when replugged elsewhere)
    serial: str | None = None   # USB serial number (the identity); None = missing or unusable
    product: str | None = None


@dataclass(frozen=True)
class DeviceIdentity:
    """Which controller is assigned; exactly one of `serial` / `usb_path` is set.

    A path assignment is either *restricted* (`path_only`: chosen for a device
    that has no usable serial number; the path is only a hint as long as it is
    the only controller attached) or provisional (from the environment or
    an older version); the latter is replaced by the serial number on the
    first successful connection.
    """

    serial: str | None = None
    usb_path: str | None = None
    path_only: bool = False

    def __post_init__(self) -> None:
        if (self.serial is None) == (self.usb_path is None):
            raise ValueError("exactly one of serial and usb_path is required")

    def __str__(self) -> str:
        return f"serial number {self.serial}" if self.serial else f"USB path {self.usb_path}"


def _attribute(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace").strip() or None
    except OSError:
        return None


def usable_serial(raw: str | None) -> str | None:
    """Printable and not a placeholder consisting only of zeros."""
    if raw is None or not _SERIAL.match(raw) or not raw.strip("0"):
        return None
    return raw


def find_devices(sysfs: Path = _SYSFS) -> list[DeviceEntry]:
    """List Commander PRO hidraw nodes; reads only sysfs, never opens a device."""
    found = []
    for entry in sorted(sysfs.glob("hidraw*")):
        try:
            uevent = (entry / "device" / "uevent").read_text()
            match = _HID_ID.search(uevent)
            if not match or (int(match[1], 16), int(match[2], 16)) != (VENDOR_ID, PRODUCT_ID):
                continue
            device = (entry / "device").resolve()
        except OSError:
            continue
        usb = next((d for d in device.parents if _USB_PORT.match(d.name)), None)
        if usb is not None:
            found.append(DeviceEntry(
                f"{_DEV}/{entry.name}", usb.name,
                serial=usable_serial(_attribute(usb / "serial")), product=_attribute(usb / "product"),
            ))
    return found


def shares_serial(entry: DeviceEntry, devices: list[DeviceEntry]) -> bool:
    """True if another attached device reports the same serial number."""
    return entry.serial is not None and any(
        d.serial == entry.serial and d.usb_path != entry.usb_path for d in devices
    )


def kernel_driver(entry: DeviceEntry, sysfs: Path = _SYSFS) -> str | None:
    """Name of the kernel HID driver bound to the device (sysfs only).

    `hid-generic` is expected.  `corsair-cpro` means the hwmon driver talks to
    the same device and would interleave its own requests with ours.
    """
    link = sysfs / Path(entry.node).name / "device" / "driver"
    try:
        return link.resolve(strict=True).name
    except OSError:
        return None


class DeviceBusyError(TransportError):
    """Another process holds the device lock (e.g. a second backend or the probe tool)."""


class PermissionDeniedError(TransportError):
    """The hidraw node exists but may not be opened by this user."""


class HidrawTransport:
    """One exchange = write one output report, read one input report.

    The open node is locked with flock(LOCK_EX) so that cooperating processes
    (the backend and `commander-probe`) never interleave requests.
    """

    _answer_missing = False  # the previous request was not answered in time

    def __init__(self, entry: DeviceEntry, timeout: float = DEFAULT_TIMEOUT) -> None:
        # Re-verify identity right before opening: the node number can change.
        if entry not in find_devices():
            raise TransportError(f"{entry.node} is not a Commander PRO at {entry.usb_path}")
        self.entry = entry
        self.timeout = timeout
        try:
            self._fd: int | None = os.open(entry.node, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError as exc:
            raise PermissionDeniedError(f"cannot open {entry.node}: {exc.strerror}") from exc
        except OSError as exc:
            raise TransportError(f"cannot open {entry.node}: {exc.strerror}") from exc
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(self._fd)
            self._fd = None
            raise DeviceBusyError(f"{entry.node} is in use by another process") from exc

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "HidrawTransport":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _drain(self, wait: float = 0) -> int:
        """Discard waiting reports; returns how many."""
        discarded = 0
        while self._fd is not None and select.select([self._fd], [], [], wait)[0]:
            try:
                if not os.read(self._fd, 64):
                    raise TransportError("device is gone")
            except BlockingIOError:
                break
            discarded += 1
        return discarded

    def exchange(self, frame: bytes) -> bytes:
        if self._fd is None:
            raise TransportError("device is closed")
        if len(frame) != REPORT_LENGTH:
            raise ValueError(f"frame must be {REPORT_LENGTH} bytes")
        try:
            # Stale reports must not be mistaken for the answer.  This read is
            # also the first call to fail (EIO) after the device was unplugged.
            if self._drain() and self._answer_missing:
                log.warning("a late answer arrived and was discarded")
            os.write(self._fd, b"\x00" + frame)  # leading 0 = "no report id"
            deadline = time.monotonic() + self.timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([self._fd], [], [], remaining)[0]:
                    self._answer_missing = True
                    raise ResponseTimeout("timeout waiting for response")
                try:
                    response = os.read(self._fd, 64)
                except BlockingIOError:
                    continue
                if self._answer_missing:
                    # Answers carry no command.  If the missing one was only
                    # late, another one follows; it must not be taken for the
                    # answer to the next request.
                    if self._drain(LATE_ANSWER_WAIT):
                        log.warning("a late answer arrived and was discarded")
                    self._answer_missing = False
                return response
        except OSError as exc:
            raise TransportError(f"I/O error: {exc.strerror}") from exc
