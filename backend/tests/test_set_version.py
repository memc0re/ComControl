"""Tests for scripts/set_version.py (release version stamping)."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("set_version", REPO / "scripts" / "set_version.py")
set_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(set_version)


@pytest.mark.parametrize(
    ("tag", "semver", "pep440"),
    [
        ("v0.2.0", "0.2.0", "0.2.0"),
        ("1.10.3", "1.10.3", "1.10.3"),
        ("v1.2.0-rc.1", "1.2.0-rc.1", "1.2.0rc1"),
        ("v1.2.0-alpha.0", "1.2.0-alpha.0", "1.2.0a0"),
        ("v1.2.0-beta.4", "1.2.0-beta.4", "1.2.0b4"),
    ],
)
def test_parse_tag_accepts_release_tags(tag, semver, pep440):
    assert set_version.parse_tag(tag) == (semver, pep440)


@pytest.mark.parametrize(
    "tag", ["latest", "v1.2", "v01.2.3", "v1.2.3-rc1", "v1.2.3-dev.1", "v1.2.3+build", "release-1.2.3"]
)
def test_parse_tag_rejects_other_tags(tag):
    with pytest.raises(ValueError):
        set_version.parse_tag(tag)


@pytest.fixture
def repo_copy(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "frontend").mkdir()
    shutil.copy(REPO / "backend" / "pyproject.toml", tmp_path / "backend")
    for name in ("package.json", "package-lock.json"):
        shutil.copy(REPO / "frontend" / name, tmp_path / "frontend")
    return tmp_path


def test_stamp_writes_all_files(repo_copy):
    assert set_version.main(["set_version.py", "v1.2.0-rc.1", str(repo_copy)]) == 0

    pyproject = (repo_copy / "backend" / "pyproject.toml").read_text()
    assert 'version = "1.2.0rc1"' in pyproject
    assert pyproject.count('version = "') == 1
    pkg = json.loads((repo_copy / "frontend" / "package.json").read_text())
    lock = json.loads((repo_copy / "frontend" / "package-lock.json").read_text())
    assert pkg["version"] == "1.2.0-rc.1"
    assert lock["version"] == "1.2.0-rc.1"
    assert lock["packages"][""]["version"] == "1.2.0-rc.1"


def test_stamp_keeps_json_formatting(repo_copy):
    # Re-stamping the current version must not change a byte (the workflow
    # stamps the checkout before the tests run, so it is not always 0.0.0).
    original = (REPO / "frontend" / "package-lock.json").read_text()
    current = json.loads(original)["version"]
    set_version.stamp(current, repo_copy)
    assert (repo_copy / "frontend" / "package-lock.json").read_text() == original


def test_invalid_tag_changes_nothing(repo_copy):
    before = (repo_copy / "backend" / "pyproject.toml").read_text()
    assert set_version.main(["set_version.py", "nightly", str(repo_copy)]) == 1
    assert (repo_copy / "backend" / "pyproject.toml").read_text() == before
