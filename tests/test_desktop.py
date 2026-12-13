"""The desktop entry: the user's, and not over one a package installed."""

import pytest

from sublay import desktop


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "APPLICATIONS", tmp_path / "user")
    monkeypatch.setenv("XDG_DATA_DIRS", f"{tmp_path / 'a'}:{tmp_path / 'b'}")
    return tmp_path


def test_install_and_uninstall(dirs):
    assert desktop.system_entry() is None
    path = desktop.install()
    assert path == dirs / "user" / desktop.NAME and desktop.installed()
    assert "Exec=" in path.read_text()
    assert desktop.uninstall() == path and not path.exists()
    assert desktop.uninstall() is None


def test_not_over_a_system_entry(dirs):
    system = dirs / "b" / "applications" / desktop.NAME
    system.parent.mkdir(parents=True)
    system.write_text("[Desktop Entry]\n")
    assert desktop.system_entry() == system
    with pytest.raises(SystemExit, match="already in the application menu"):
        desktop.install()
    assert not (dirs / "user").exists()
    assert desktop.install(str(dirs / "elsewhere") + "/") == dirs / "elsewhere" / desktop.NAME
