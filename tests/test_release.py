"""The package and the browser extensions are released together, with the same version."""

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_versions_match():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    for manifest in sorted(ROOT.glob("extension/*/manifest.json")):
        assert json.loads(manifest.read_text())["version"] == version, manifest.relative_to(ROOT)
