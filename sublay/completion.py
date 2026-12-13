"""Shell completion through argcomplete: the shell scripts, which run sublay to complete a command
line, and the per-user copies --install-completions writes."""

import os
from pathlib import Path

import argcomplete

from .config import system_data_dirs

SHELLS = ("bash", "zsh", "fish")
# Only files carrying this are removed.
MARK = "# Written by sublay --install-completions"
_DATA = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))
_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))
# Where each shell finds completions for a user without any setup; zsh has no such folder.
USER_FILES = {
    "bash": Path(os.environ.get("BASH_COMPLETION_USER_DIR") or _DATA / "bash-completion") / "completions" / "sublay",
    "fish": _CONFIG / "fish" / "completions" / "sublay.fish",
}


def script(shell):
    """The completion script for shell. bash's and zsh's are the same, starting with zsh's
    #compdef line, so it can be zsh's _sublay as it is."""
    return argcomplete.shellcode(["sublay"], shell=shell)


def completing():
    return "_ARGCOMPLETE" in os.environ


def words():
    """While completing: the words of the command line before the one being completed, the
    command itself left out."""
    line = os.environ.get("COMP_LINE", "")
    try:
        point = int(os.environ.get("COMP_POINT", len(line)))
    except ValueError:
        point = len(line)
    try:
        return argcomplete.split_line(line, point)[3][1:]
    except argcomplete.ArgcompleteException:
        return []


# Where packages install them, under each of the system's data folders.
SYSTEM_FILES = {
    "bash": Path("bash-completion/completions/sublay"),
    "zsh": Path("zsh/site-functions/_sublay"),
    "fish": Path("fish/vendor_completions.d/sublay.fish"),
}


def bash_completion_installed():
    """Whether bash-completion, which loads the user's bash scripts, is installed: its script in
    one of the folders XDG_DATA_DIRS lists, as every distribution puts it."""
    return any((d / "bash-completion" / "bash_completion").is_file() for d in system_data_dirs())


def system_scripts():
    """The completion scripts a package installed for sublay."""
    return [d / rel for d in system_data_dirs() for rel in SYSTEM_FILES.values() if (d / rel).is_file()]


def install():
    """Writes the bash and fish scripts where they're found without setup. Returns the paths."""
    if found := system_scripts():
        raise SystemExit(f"completions are already installed system-wide: {', '.join(map(str, found))}")
    out = []
    for shell, path in USER_FILES.items():
        first, _, rest = script(shell).partition("\n")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(f"{first}\n{MARK}\n{rest}")
        tmp.replace(path)
        out.append(path)
    return out


def uninstall():
    """Removes what install() wrote; returns the paths removed."""
    out = []
    for path in USER_FILES.values():
        try:
            if MARK not in path.read_text().splitlines():
                raise SystemExit(f"{path} wasn't written by sublay; leaving it alone")
        except FileNotFoundError:
            continue
        path.unlink()
        out.append(path)
    return out
