"""Hardware adapter: the only code that talks to the controller.

`HardwareAdapter` is synchronous and must only be used from the single
hardware worker thread (see `worker.py`).  It works with any `Connector`:

* `HidrawConnector` – the real Commander PRO at the assigned serial number,
* `SimulatorConnector` – the byte-level simulator, only when explicitly chosen.

There is no fallback from one to the other: a hardware error is reported as
an error, never answered with simulated values.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from ..commander import protocol as p
from ..commander.device import CommanderPro, LoggingTransport
from ..commander.hidraw import (
    DeviceBusyError,
    DeviceEntry,
    DeviceIdentity,
    HidrawTransport,
    PermissionDeniedError,
    TransportError,
    find_devices,
    kernel_driver,
    shares_serial,
)
from ..commander.protocol import DeviceStatusError, FanMode, ProtocolError
from .simulator import SimulatedCommander

log = logging.getLogger("comcontrol.hardware")

RAILS = ("12v", "5v", "3v3")


class ConnectError(Exception):
    """The controller could not be opened; `code` is a stable API error code."""

    def __init__(self, code: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class ConnectionLost(Exception):
    """Transport failed during an operation; the adapter is now disconnected."""


class ClosableTransport(Protocol):
    def exchange(self, frame: bytes) -> bytes: ...
    def close(self) -> None: ...


class Connector(Protocol):
    simulated: bool

    @property
    def usb_path(self) -> str | None: ...   # of the device opened last
    @property
    def serial(self) -> str | None: ...
    def open(self) -> ClosableTransport: ...


class HidrawConnector:
    """Opens only the assigned `1b1c:0c10`, found by its USB serial number.

    The USB port and the hidraw number may change.  Another Commander PRO is
    never used instead, it is only reported as a candidate.  Exception: after
    an assignment by port, the only attached controller is used at any port
    if it has no serial number (it cannot be told apart from another one).
    """

    simulated = False

    def __init__(self, identity: DeviceIdentity | None, timeout: float = 1.0) -> None:
        self.identity = identity
        self.timeout = timeout
        self._entry: DeviceEntry | None = None
        self.opened_as: DeviceIdentity | None = None  # assignment used by the last open()

    @property
    def usb_path(self) -> str | None:
        return self._entry.usb_path if self._entry else None

    @property
    def serial(self) -> str | None:
        return self._entry.serial if self._entry else None

    def _select(self, identity: DeviceIdentity | None) -> DeviceEntry:
        found = find_devices()
        candidates = [{"usb_path": d.usb_path, "serial": d.serial} for d in found]
        if identity is None:
            raise ConnectError("device_not_assigned", "no controller assigned", candidates=candidates)
        if identity.serial is not None:
            matches = [d for d in found if d.serial == identity.serial]
        else:
            matches = [d for d in found if d.usb_path == identity.usb_path]
            if identity.path_only:
                # Assigned as a device without serial number: one that has a
                # serial number is a different device.
                matches = [d for d in matches if d.serial is None]
            if not matches and len({d.usb_path for d in found}) == 1 and found[0].serial is None:
                matches = found
        if not matches:
            raise ConnectError(
                "device_not_found",
                f"no Commander PRO with {identity}",
                serial=identity.serial, usb_path=identity.usb_path, candidates=candidates,
            )
        if shares_serial(matches[0], found):
            raise ConnectError(
                "device_serial_duplicate",
                f"several Commander PRO report serial number {matches[0].serial}",
                serial=matches[0].serial, candidates=candidates,
            )
        return matches[0]

    def open(self) -> ClosableTransport:
        self._entry = None
        self.opened_as = self.identity
        entry = self._select(self.opened_as)
        driver = kernel_driver(entry)
        if driver == "corsair-cpro":
            raise ConnectError(
                "kernel_driver_conflict",
                "kernel module corsair-cpro is bound to the device",
                driver=driver,
            )
        try:
            transport = HidrawTransport(entry, timeout=self.timeout)
        except PermissionDeniedError as exc:
            raise ConnectError("permission_denied", str(exc), node=entry.node) from exc
        except DeviceBusyError as exc:
            raise ConnectError("device_busy", str(exc), node=entry.node) from exc
        except TransportError as exc:
            raise ConnectError("device_open_failed", str(exc), node=entry.node) from exc
        self._entry = entry
        return transport


class SimulatorConnector:
    simulated = True

    def __init__(self, sim: SimulatedCommander) -> None:
        self.sim = sim

    @property
    def usb_path(self) -> str | None:
        return "simulated"

    @property
    def serial(self) -> str | None:
        return "simulated"

    def open(self) -> ClosableTransport:
        if self.sim.faults.unplugged:
            raise ConnectError("device_not_found", "simulated controller unplugged")
        return self.sim


# Read-back of 0x20 while the controller detects a connector (docs/protocol.md).
MODE_DETECTING = 3


# --- results -------------------------------------------------------------

@dataclass(frozen=True)
class DeviceInfo:
    firmware: str
    bootloader: str
    usb_path: str | None
    serial: str | None


@dataclass
class ValueRead:
    """One value of one poll: either a value or an error code, never both."""

    value: float | int | None = None
    error: str | None = None


@dataclass
class PollResult:
    sensors_connected: list[bool]
    fan_modes: list[str]          # disconnected | dc | pwm | detecting | unknown
    fan_modes_raw: list[int]
    temperatures: list[ValueRead | None]  # None = sensor not connected, not read
    rpms: list[ValueRead | None]          # None = no fan detected, not read
    rails: list[ValueRead]


@dataclass
class CommandOutcome:
    """Result of a sequence of write commands to one fan."""

    steps: list[dict] = field(default_factory=list)  # {"command", "ok", "error"}
    ok: bool = True
    # True when at least one command may have changed the hardware although
    # the sequence as a whole failed (partially applied, or a write timed out).
    uncertain: bool = False
    error: str | None = None


def _mode_name(raw: int) -> str:
    if raw == MODE_DETECTING:
        return "detecting"
    try:
        return {FanMode.DISCONNECTED: "disconnected", FanMode.DC: "dc", FanMode.PWM: "pwm"}[
            FanMode(raw)
        ]
    except ValueError:
        return "unknown"


def _error_code(exc: Exception) -> str:
    if isinstance(exc, DeviceStatusError):
        return f"device_status_{exc.status:02x}"
    if isinstance(exc, ProtocolError):
        return "invalid_response"
    return "error"


class HardwareAdapter:
    """Owns the controller connection.  Not thread-safe by design."""

    def __init__(self, connector: Connector, *, raw_log: bool = False) -> None:
        self.connector = connector
        self.raw_log = raw_log
        self._transport: ClosableTransport | None = None
        self._dev: CommanderPro | None = None
        self.info: DeviceInfo | None = None

    @property
    def simulated(self) -> bool:
        return self.connector.simulated

    @property
    def connected(self) -> bool:
        return self._dev is not None

    def connect(self) -> DeviceInfo:
        """Open and initialise; reads firmware and current population."""
        self.disconnect()
        transport = self.connector.open()
        self._transport = transport
        self._dev = CommanderPro(LoggingTransport(transport) if self.raw_log else transport)
        try:
            fw = self._dev.firmware()
            bl = self._dev.bootloader()
        except TransportError as exc:
            self.disconnect()
            raise ConnectError("device_io_error", str(exc)) from exc
        except ProtocolError as exc:
            self.disconnect()
            raise ConnectError("invalid_response", str(exc)) from exc
        except Exception:
            self.disconnect()
            raise
        self.info = DeviceInfo(
            ".".join(map(str, fw)), ".".join(map(str, bl)), self.connector.usb_path, self.connector.serial
        )
        log.info("controller %s initialised at %s, firmware %s",
                 self.info.serial or "without serial number", self.info.usb_path, self.info.firmware)
        return self.info

    def disconnect(self) -> None:
        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:  # pragma: no cover - best effort
                log.exception("closing transport failed")
        self._transport = None
        self._dev = None

    def _require(self) -> CommanderPro:
        if self._dev is None:
            raise ConnectionLost("not connected")
        return self._dev

    def _lost(self, exc: Exception) -> ConnectionLost:
        log.warning("connection lost: %s", exc)
        self.disconnect()
        return ConnectionLost(str(exc))

    def poll(self) -> PollResult:
        """Read population, temperatures, fan speeds and rails.

        Per-value device/protocol errors are reported per value.  A failing
        population read or any transport error aborts the poll.  Up to two
        missing answers per poll are tolerated, also for the same request: it
        is sent again.  This keeps the poll within the hardware time limit.
        """
        dev = self._require()
        dev.read_retries = 2
        try:
            connected = dev.temp_connected()
            modes = dev.fan_modes()
        except TransportError as exc:
            raise self._lost(exc) from exc
        raw_modes = [int(m) for m in modes]
        names = [_mode_name(m) for m in raw_modes]

        def read(fn, *args) -> ValueRead:
            try:
                return ValueRead(value=fn(*args))
            except TransportError as exc:
                raise self._lost(exc) from exc
            except (ProtocolError, ValueError) as exc:
                return ValueRead(error=_error_code(exc))

        temps = [read(dev.temperature, i) if ok else None for i, ok in enumerate(connected)]
        rpms = [read(dev.fan_rpm, i) if n in ("dc", "pwm") else None for i, n in enumerate(names)]
        rails = [read(dev.voltage, i) for i in range(len(RAILS))]
        return PollResult(connected, names, raw_modes, temps, rpms, rails)

    # --- writes -----------------------------------------------------------
    def apply_fan(
        self,
        fan: int,
        *,
        mode: str | None,
        percent: int | None = None,
        curve: tuple[int, Sequence[tuple[float, int]]] | None = None,
    ) -> CommandOutcome:
        """Optionally set the connector mode, then fixed power or a curve.

        Returns what was sent.  The controller confirms only receipt; a
        successful outcome is "transmitted", not "verified".
        """
        dev = self._require()
        if (percent is None) == (curve is None):
            raise ValueError("exactly one of percent or curve is required")
        plan: list[tuple[str, object]] = []
        if mode is not None:
            plan.append(("set_mode", lambda: dev.set_fan_mode(fan, FanMode[mode.upper()])))
        if percent is not None:
            plan.append(("set_percent", lambda: dev.set_fixed_percent(fan, percent)))
        else:
            sensor, points = curve  # type: ignore[misc]
            plan.append(("set_curve", lambda: dev.set_curve(fan, sensor, points)))
        return self._run(plan)

    def detect_fan(self, fan: int) -> CommandOutcome:
        """Set the connector to mode 0 (auto): the controller detects it again.

        This drops a DC/PWM mode stored in the controller, which otherwise is
        reported even without a fan.
        """
        dev = self._require()
        return self._run([("set_mode", lambda: dev.set_fan_mode(fan, FanMode.DISCONNECTED))])

    def _run(self, plan: list[tuple[str, object]]) -> CommandOutcome:
        """Send the commands in order; stop at the first failure."""
        outcome = CommandOutcome()
        for name, call in plan:
            try:
                call()  # type: ignore[operator]
                outcome.steps.append({"command": name, "ok": True, "error": None})
            except TransportError as exc:
                # A write may or may not have reached the controller.
                outcome.steps.append({"command": name, "ok": False, "error": "device_io_error"})
                outcome.ok, outcome.uncertain, outcome.error = False, True, "device_io_error"
                self._lost(exc)
                return outcome
            except (ProtocolError, ValueError) as exc:
                code = _error_code(exc)
                outcome.steps.append({"command": name, "ok": False, "error": code})
                outcome.ok, outcome.error = False, code
                # an earlier step succeeded, or the answer was unreadable
                outcome.uncertain = any(s["ok"] for s in outcome.steps) or code == "invalid_response"
                return outcome
        return outcome
