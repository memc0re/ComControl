"""CPU or system temperature of the machine running the backend (display only).

Read from sysfs, which a container sees read-only without extra privileges.
A machine without a suitable sensor (e.g. most virtual machines) has none.

Only known CPU and system sensors are read.  Of every other hwmon device just
the `name` file is read: reading its values can send commands to the device
(e.g. `corsairpsu` talks to a power supply over USB).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CPU_HWMON = {"coretemp", "k10temp", "zenpower", "cpu_thermal"}
CPU_ZONES = {"cpu-thermal", "cpu_thermal", "x86_pkg_temp"}
SYSTEM_ZONES = {"acpitz"}
# Labels of whole-CPU values, best first (Tctl can contain an offset).
PREFERRED_LABELS = ("Tdie", "Tctl", "Package id")


@dataclass(frozen=True)
class HostTemperature:
    kind: Literal["cpu", "system"]
    source: str  # kernel name of the sensor
    value_c: float


def _text(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def _celsius(path: Path) -> float | None:
    """Value of a millidegree file; None if unreadable or implausible.

    0 is what firmware without a working sensor typically reports.
    """
    try:
        value = int(_text(path) or "") / 1000
    except ValueError:
        return None
    return value if 0 < value <= 150 else None


def _chip_temperature(chip: Path) -> float | None:
    values: list[tuple[str, float]] = []
    for path in chip.glob("temp*_input"):
        value = _celsius(path)
        if value is not None:
            label = _text(path.with_name(path.name.replace("_input", "_label"))) or ""
            values.append((label, value))
    for prefix in PREFERRED_LABELS:
        preferred = [v for label, v in values if label.startswith(prefix)]
        if preferred:
            return max(preferred)
    return max((v for _, v in values), default=None)


def _hottest(found: list[tuple[str, float | None]], kind: Literal["cpu", "system"]) -> HostTemperature | None:
    valid = [(value, name) for name, value in found if value is not None]
    if not valid:
        return None
    value, name = max(valid)
    return HostTemperature(kind, name, value)


def read_host_temperature(sysfs: Path = Path("/sys")) -> HostTemperature | None:
    """The CPU temperature (hottest CPU), else the system temperature, else None."""
    chips = [(_text(d / "name") or "", d) for d in sysfs.glob("class/hwmon/hwmon*")]
    result = _hottest([(n, _chip_temperature(d)) for n, d in chips if n in CPU_HWMON], "cpu")
    if result is not None:
        return result
    zones = [(_text(d / "type") or "", d) for d in sysfs.glob("class/thermal/thermal_zone*")]
    return (
        _hottest([(n, _celsius(d / "temp")) for n, d in zones if n in CPU_ZONES], "cpu")
        or _hottest([(n, _celsius(d / "temp")) for n, d in zones if n in SYSTEM_ZONES], "system")
    )
