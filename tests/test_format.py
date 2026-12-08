"""The code is formatted as `uv run ruff format` leaves it (configured in pyproject.toml)."""

import subprocess
from pathlib import Path

from ruff.__main__ import find_ruff_bin

ROOT = Path(__file__).resolve().parent.parent


def test_formatted():
    r = subprocess.run(
        [find_ruff_bin(), "format", "--check", "--diff", "sublay", "tests"], cwd=ROOT, capture_output=True, text=True
    )
    assert r.returncode == 0, f"run `uv run ruff format` to fix:\n{r.stdout}{r.stderr}"
