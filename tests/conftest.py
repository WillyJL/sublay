import os

# Before anything imports Qt: no display needed.
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest

from sublay import config, fetch


@pytest.fixture(scope="session")
def qapp():
    from sublay import gui

    return gui.app()


@pytest.fixture(autouse=True)
def user_dir(tmp_path, monkeypatch):
    """An empty ~/.config/sublay (and state and models folders) instead of the real ones, for
    every test."""
    user = tmp_path / "config"
    (user / "profiles").mkdir(parents=True)
    monkeypatch.setattr(config, "USER", user)
    monkeypatch.setattr(config, "DIRS", (config.ROOT, user))
    monkeypatch.setattr(config, "STATE", tmp_path / "state")
    monkeypatch.setattr(fetch, "MODELS", tmp_path / "models")
    return user
