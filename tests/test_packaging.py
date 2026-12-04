"""Release metadata must agree across files."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _project():
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_package_reports_its_own_version():
    import solidworks_mcp

    assert solidworks_mcp.__version__ == _project()["version"], (
        f"solidworks_mcp.__version__ is {solidworks_mcp.__version__}, but this release is "
        f"{_project()['version']}: anyone checking the installed version is misled"
    )
