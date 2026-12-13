"""CPU/system temperature of the host, read from a fake sysfs tree."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from comcontrol import host_temperature, runtime
from comcontrol.host_temperature import HostTemperature, read_host_temperature
from comcontrol.settings import Settings


def hwmon(sysfs: Path, index: int, name: str, *temps: tuple[str | None, int | str]) -> Path:
    chip = sysfs / f"class/hwmon/hwmon{index}"
    chip.mkdir(parents=True)
    (chip / "name").write_text(name + "\n")
    for i, (label, value) in enumerate(temps, 1):
        (chip / f"temp{i}_input").write_text(f"{value}\n")
        if label is not None:
            (chip / f"temp{i}_label").write_text(label + "\n")
    return chip


def zone(sysfs: Path, index: int, kind: str, value: int | str) -> None:
    d = sysfs / f"class/thermal/thermal_zone{index}"
    d.mkdir(parents=True)
    (d / "type").write_text(kind + "\n")
    (d / "temp").write_text(f"{value}\n")


def test_no_sensor(tmp_path):
    assert read_host_temperature(tmp_path) is None
    hwmon(tmp_path, 0, "cpu_thermal")  # chip without any value
    assert read_host_temperature(tmp_path) is None


def test_raspberry_pi(tmp_path):
    hwmon(tmp_path, 0, "cpu_thermal", (None, 48312))
    zone(tmp_path, 0, "cpu-thermal", 48312)
    assert read_host_temperature(tmp_path) == HostTemperature("cpu", "cpu_thermal", 48.312)


@pytest.mark.parametrize("kind", ["cpu-thermal", "x86_pkg_temp"])
def test_cpu_thermal_zone_without_hwmon(tmp_path, kind):
    zone(tmp_path, 0, "acpitz", 70000)
    zone(tmp_path, 1, kind, 51000)
    assert read_host_temperature(tmp_path) == HostTemperature("cpu", kind, 51.0)


def test_intel_uses_hottest_package_not_cores(tmp_path):
    hwmon(tmp_path, 0, "coretemp", ("Package id 0", 50000), ("Core 0", 58000))
    hwmon(tmp_path, 1, "coretemp", ("Package id 1", 55000), ("Core 0", 54000))
    assert read_host_temperature(tmp_path) == HostTemperature("cpu", "coretemp", 55.0)


def test_amd_prefers_tdie(tmp_path):
    hwmon(tmp_path, 0, "k10temp", ("Tctl", 70000), ("Tdie", 60000), ("Tccd1", 65000))
    assert read_host_temperature(tmp_path) == HostTemperature("cpu", "k10temp", 60.0)


def test_unlabelled_uses_hottest(tmp_path):
    hwmon(tmp_path, 0, "coretemp", ("Core 0", 41000), ("Core 1", 43000))
    assert read_host_temperature(tmp_path) == HostTemperature("cpu", "coretemp", 43.0)


def test_system_temperature_is_the_fallback(tmp_path):
    zone(tmp_path, 0, "iwlwifi_1", 60000)
    zone(tmp_path, 1, "acpitz", 27800)
    assert read_host_temperature(tmp_path) == HostTemperature("system", "acpitz", 27.8)


@pytest.mark.parametrize("value", [0, -5000, 151000, "", "nonsense"])
def test_implausible_values_are_ignored(tmp_path, value):
    hwmon(tmp_path, 0, "k10temp", ("Tctl", value))
    zone(tmp_path, 0, "acpitz", value)
    assert read_host_temperature(tmp_path) is None


def test_read_error_falls_back(tmp_path):
    chip = hwmon(tmp_path, 0, "k10temp")
    (chip / "temp1_input").mkdir()  # reading raises OSError
    zone(tmp_path, 0, "acpitz", 30000)
    assert read_host_temperature(tmp_path) == HostTemperature("system", "acpitz", 30.0)


def test_other_devices_are_never_read(tmp_path, monkeypatch):
    """Reading e.g. `corsairpsu` values would send USB commands to the device."""
    for i, name in enumerate(("corsairpsu", "corsaircpro", "nvme", "amdgpu")):
        hwmon(tmp_path, i, name, ("vrm temp", 45000))
    zone(tmp_path, 0, "iwlwifi_1", 60000)
    read: list[str] = []
    original = host_temperature._text
    monkeypatch.setattr(host_temperature, "_text", lambda p: read.append(p.name) or original(p))
    assert read_host_temperature(tmp_path) is None
    assert set(read) == {"name", "type"}


def test_setting_from_env():
    assert Settings.from_env({}).sysfs_dir == Path("/sys")
    assert Settings.from_env({"COMCONTROL_SYSFS_DIR": "/x"}).sysfs_dir == Path("/x")


# --- API -----------------------------------------------------------------------
def update(env) -> None:
    env.client.portal.call(env.rt.update_host_temperature)


def test_state_without_sensor(env):
    env.login()
    update(env)
    assert env.state()["host_temperature"] is None


def test_state_with_sensor_until_stale(env):
    hwmon(env.rt.settings.sysfs_dir, 0, "cpu_thermal", (None, 48312))
    env.login()
    assert env.state()["host_temperature"] is None  # a request never reads the sensor
    update(env)
    host = env.state()["host_temperature"]
    assert host.pop("measured_at").endswith("Z")
    assert host == {"kind": "cpu", "source": "cpu_thermal", "value_c": 48.312}
    env.clock.advance(16)
    assert env.state()["host_temperature"] is None


def test_sensor_disappears(env):
    chip = hwmon(env.rt.settings.sysfs_dir, 0, "cpu_thermal", (None, 48312))
    env.login()
    update(env)
    (chip / "temp1_input").unlink()
    update(env)
    assert env.state()["host_temperature"] is None


def test_available_without_controller(env):
    hwmon(env.rt.settings.sysfs_dir, 0, "cpu_thermal", (None, 48312))
    env.sim.faults.unplugged = True
    env.login()
    env.tick()
    update(env)
    state = env.state()
    assert state["connection"] == "disconnected"
    assert state["host_temperature"]["value_c"] == 48.312


def test_hanging_sensor_does_not_block_polling(env, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def hang(_):
        started.set()
        release.wait(10)

    monkeypatch.setattr(runtime, "read_host_temperature", hang)
    env.login()
    pending = env.client.portal.start_task_soon(env.rt.update_host_temperature)
    try:
        assert started.wait(5)
        env.tick()
        assert not pending.done()
        assert env.state()["connection"] == "connected"
    finally:
        release.set()
        pending.result(5)
