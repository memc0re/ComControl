"""deploy/comcontrol-compose with a fake `docker` (nothing is started)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "comcontrol-compose"

DEVICES = "Character devices:\n  1 mem\n{line}\n254 rtc\n\nBlock devices:\n  8 sd\n999 hidraw\n"


@pytest.fixture
def run(tmp_path):
    docker = tmp_path / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text('#!/bin/sh\necho "$HIDRAW_MAJOR $*" >> "$CALLS"\n[ "$2" != ps ] || echo cafe01\n')
    docker.chmod(0o755)
    calls = tmp_path / "calls"

    def _run(line: str, *args: str):
        calls.write_text("")
        (tmp_path / "devices").write_text(DEVICES.format(line=line))
        env = {
            "PATH": f"{docker.parent}:{os.environ['PATH']}", "CALLS": str(calls),
            "COMCONTROL_PROC_DEVICES": str(tmp_path / "devices"), "HIDRAW_MAJOR": "1",  # outdated value
        }
        result = subprocess.run([SCRIPT, *args], env=env, capture_output=True, text=True, timeout=10)
        return result, calls.read_text().splitlines()

    return _run


@pytest.mark.parametrize("major", ["238", "242"])
def test_current_major_is_used(run, major):
    result, calls = run(f"{major} hidraw", "up", "-d")
    assert result.returncode == 0 and calls == [f"{major} compose up -d"]


def test_supervise_starts_without_building_and_waits(run):
    result, calls = run("238 hidraw", "supervise")
    assert result.returncode == 0
    assert calls == ["238 compose up -d --no-build", "238 compose ps -aq comcontrol", "238 wait cafe01"]


def test_missing_hidraw_is_an_error(run):
    result, calls = run("240 other", "up", "-d")
    assert result.returncode == 1 and "hidraw" in result.stderr and calls == []


def test_docker_never_restarts_the_container_itself():
    assert '    restart: "no"\n' in (ROOT / "compose.yaml").read_text()
