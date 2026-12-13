"""The API reports the installed package version, not a hard-coded one."""

from importlib.metadata import version


def test_openapi_reports_package_version(env):
    assert env.client.get("/api/v1/openapi.json").json()["info"]["version"] == version("comcontrol")
