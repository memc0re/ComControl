#!/usr/bin/env python3
"""Stamp the release version into the backend and frontend package files.

Used by the release workflow: the version comes from the release tag, the
files in the repository only carry the placeholder 0.0.0.

Accepted tags: vX.Y.Z or vX.Y.Z-(alpha|beta|rc).N (the leading "v" is
optional). The frontend gets the SemVer string, the backend the equivalent
PEP 440 version (e.g. 1.2.0-rc.1 -> 1.2.0rc1).

Usage: set_version.py TAG [REPO_ROOT]
Prints the SemVer version on success.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

TAG_RE = re.compile(r"^v?(?P<core>(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*))(?:-(?P<pre>alpha|beta|rc)\.(?P<num>0|[1-9]\d*))?$")
PEP440_PRE = {"alpha": "a", "beta": "b", "rc": "rc"}
PYPROJECT_VERSION_RE = re.compile(r'^version = "[^"]*"$', re.MULTILINE)


def parse_tag(tag: str) -> tuple[str, str]:
    """Return (semver, pep440) for a release tag or raise ValueError."""
    m = TAG_RE.match(tag.strip())
    if not m:
        raise ValueError(
            f"release tag {tag!r} is not vX.Y.Z or vX.Y.Z-(alpha|beta|rc).N"
        )
    core, pre, num = m["core"], m["pre"], m["num"]
    if pre is None:
        return core, core
    return f"{core}-{pre}.{num}", f"{core}{PEP440_PRE[pre]}{num}"


def _set_pyproject(path: Path, version: str) -> None:
    text = path.read_text()
    new, count = PYPROJECT_VERSION_RE.subn(f'version = "{version}"', text)
    if count != 1:
        raise ValueError(f"{path}: expected exactly one version line, found {count}")
    path.write_text(new)


def _set_json(path: Path, version: str, lockfile: bool) -> None:
    data = json.loads(path.read_text())
    data["version"] = version
    if lockfile:
        data["packages"][""]["version"] = version
    path.write_text(json.dumps(data, indent="\t", ensure_ascii=False) + "\n")


def stamp(tag: str, root: Path) -> str:
    semver, pep440 = parse_tag(tag)
    _set_pyproject(root / "backend" / "pyproject.toml", pep440)
    _set_json(root / "frontend" / "package.json", semver, lockfile=False)
    _set_json(root / "frontend" / "package-lock.json", semver, lockfile=True)
    return semver


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__.strip().splitlines()[-2], file=sys.stderr)
        return 2
    root = Path(argv[2]) if len(argv) == 3 else Path(__file__).resolve().parent.parent
    try:
        print(stamp(argv[1], root))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
