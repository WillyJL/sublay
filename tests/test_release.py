"""The package and the browser extensions are released together, with the same version."""

import json
import tomllib
from pathlib import Path

from sublay import config

ROOT = Path(__file__).resolve().parent.parent


def test_versions_match():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    for manifest in sorted(ROOT.glob("extension/*/manifest.json")):
        assert json.loads(manifest.read_text())["version"] == version, manifest.relative_to(ROOT)


def test_defaults_say_their_version():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert (ROOT / "sublay" / "config.toml").read_text().startswith(f"# sublay v{version}\n")
    assert version == config.VERSION
