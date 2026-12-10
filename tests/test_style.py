"""The code is formatted as `uv run ruff format` leaves it, and passes `uv run ruff check` and
`uv run ty check` (configured in pyproject.toml). The browser extensions' is formatted as `uv run
deno fmt` leaves it (configured in extension/deno.json)."""

import os
import subprocess
from pathlib import Path

from deno import find_deno_bin
from ruff.__main__ import find_ruff_bin
from ty import find_ty_bin

ROOT = Path(__file__).resolve().parent.parent
PATHS = ["sublay", "tests"]


def ruff(*args):
    return subprocess.run([find_ruff_bin(), *args, *PATHS], cwd=ROOT, capture_output=True, text=True)


def test_formatted():
    r = ruff("format", "--check", "--diff")
    assert r.returncode == 0, f"run `uv run ruff format` to fix:\n{r.stdout}{r.stderr}"


def test_linted():
    r = ruff("check", "--output-format", "concise")
    assert r.returncode == 0, f"`uv run ruff check --fix` fixes some of these:\n{r.stdout}{r.stderr}"


def test_typed():
    r = subprocess.run(
        [find_ty_bin(), "check", "--output-format", "concise", *PATHS], cwd=ROOT, capture_output=True, text=True
    )
    assert r.returncode == 0, f"`uv run ty check` finds:\n{r.stdout}{r.stderr}"


def test_extensions_formatted(tmp_path):
    r = subprocess.run(
        [find_deno_bin(), "fmt", "--check", "--config", "extension/deno.json", "extension"],
        cwd=ROOT,
        env={**os.environ, "DENO_DIR": str(tmp_path), "DENO_NO_UPDATE_CHECK": "1", "NO_COLOR": "1"},
        capture_output=True,
        text=True,
    )
    fix = "uv run deno fmt --config extension/deno.json extension"
    assert r.returncode == 0, f"run `{fix}` to fix:\n{r.stdout}{r.stderr}"
