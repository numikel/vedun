"""Version metadata stays synchronized across package, lockfile, launchers and compose."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import vedun
from vedun.catalog import USER_AGENT
from vedun.server import settings

ROOT = Path(__file__).resolve().parent.parent


def _extract(path: Path, pattern: str) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(pattern, text, re.MULTILINE)
    assert m, f"pattern {pattern!r} not found in {path.relative_to(ROOT)}"
    return m.group(1)


def test_package_version_is_consistent_across_all_six_files():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.\-]+)?", version)

    assert vedun.__version__ == version
    assert settings.VERSION == version
    assert _extract(ROOT / "scripts/vedun.sh", r'^VEDUN_VERSION="([^"]+)"') == version
    assert _extract(ROOT / "scripts/vedun.ps1", r"^\$Version = '([^']+)'") == version
    assert (
        _extract(
            ROOT / "uv.lock",
            r'name = "vedun"\r?\nversion = "([^"]+)"',
        )
        == version
    )


def test_minor_image_line_matches_package_version():
    major, minor = vedun.__version__.split(".")[:2]
    minor_line = f"{major}.{minor}"

    assert _extract(ROOT / "compose.release.yaml", r"ghcr\.io/numikel/vedun:([0-9]+\.[0-9]+)\}") == minor_line
    assert _extract(ROOT / "scripts/vedun.sh", r'DEFAULT_IMAGE="ghcr\.io/numikel/vedun:([0-9]+\.[0-9]+)"') == minor_line
    assert _extract(ROOT / "scripts/vedun.ps1", r"^\$ImageLine = '([0-9]+\.[0-9]+)'") == minor_line


def test_user_agent_uses_package_version():
    assert USER_AGENT.startswith(f"vedun/{vedun.__version__} ")
