"""Shell completion: completing command lines as the shell scripts have sublay do, and the
scripts themselves."""

import os
import subprocess
import sys

import pytest

from sublay import completion


def complete(line, tmp_path):
    out = tmp_path / "out"
    env = {
        **os.environ,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_IFS": "\n",
        "COMP_LINE": line,
        "COMP_POINT": str(len(line)),
        "_ARGCOMPLETE_STDOUT_FILENAME": str(out),
    }
    subprocess.run([sys.executable, "-m", "sublay"], env=env, check=True, stderr=subprocess.DEVNULL)
    return out.read_text().split("\n")


def test_choices_follow_the_profile(tmp_path):
    assert "gigaam" not in complete("sublay --stt ", tmp_path)
    assert "gigaam" in complete("sublay -p rus --stt ", tmp_path)
    # A profile that doesn't load leaves config.toml's.
    assert "whisper" in complete("sublay -p nope --stt ", tmp_path)


def test_values(tmp_path):
    assert {"jpn", "rus", "zho"} <= set(complete("sublay -p ", tmp_path))
    assert "all" in complete("sublay --fetch ", tmp_path)
    assert complete("sublay --image cl", tmp_path) == ["clip "]
    assert complete("sublay --completion f", tmp_path) == ["fish "]


@pytest.mark.parametrize("shell", completion.SHELLS)
def test_script(shell):
    s = completion.script(shell)
    assert "sublay" in s
    if shell != "fish":
        assert s.startswith("#compdef sublay\n")


def test_bash_completion_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_DIRS", f"{tmp_path / 'a'}:{tmp_path / 'b'}")
    assert not completion.bash_completion_installed()
    (tmp_path / "b" / "bash-completion").mkdir(parents=True)
    (tmp_path / "b" / "bash-completion" / "bash_completion").write_text("")
    assert completion.bash_completion_installed()


def test_install_and_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "system"))
    files = {"bash": tmp_path / "bash" / "sublay", "fish": tmp_path / "fish" / "sublay.fish"}
    monkeypatch.setattr(completion, "USER_FILES", files)
    assert completion.install() == list(files.values())
    assert files["bash"].read_text().startswith("#compdef sublay\n" + completion.MARK + "\n")
    assert completion.uninstall() == list(files.values())
    assert completion.uninstall() == []
    files["fish"].parent.mkdir(parents=True, exist_ok=True)
    files["fish"].write_text("mine\n")
    with pytest.raises(SystemExit, match="leaving it alone"):
        completion.uninstall()
    assert files["fish"].exists()


def test_not_over_system_scripts(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_DIRS", f"{tmp_path / 'a'}:{tmp_path / 'b'}")
    files = {"bash": tmp_path / "bash" / "sublay", "fish": tmp_path / "fish" / "sublay.fish"}
    monkeypatch.setattr(completion, "USER_FILES", files)
    script = tmp_path / "b" / "fish" / "vendor_completions.d" / "sublay.fish"
    script.parent.mkdir(parents=True)
    script.write_text("")
    assert completion.system_scripts() == [script]
    with pytest.raises(SystemExit, match="already installed system-wide"):
        completion.install()
    assert not any(f.exists() for f in files.values())
