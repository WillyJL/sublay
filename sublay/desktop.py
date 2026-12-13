"""The desktop entry (application menu) and autostart entry, written for the running sublay."""

import os
import shutil
import sys
from pathlib import Path

from .config import ICON, USER, system_data_dirs

NAME = "sublay.desktop"
APPLICATIONS = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")) / "applications"
AUTOSTART = USER.parent / "autostart"
# Only files carrying this are removed, so a path given by mistake can't delete something else.
MARK = "# Written by sublay"


def command():
    """How to start this sublay again: the command it was started as, as an absolute path but
    with symlinks kept (uv tool and pipx link it into ~/.local/bin; the link survives
    reinstalls), or this Python running the package."""
    argv0 = sys.argv[0]
    if Path(argv0).name == "sublay":
        found = argv0 if os.sep in argv0 else shutil.which(argv0)
        if found:
            return [os.path.abspath(found)]
    return [sys.executable, "-m", "sublay"]


def _exec(args):
    # Desktop entry Exec quoting: arguments with reserved characters go in double quotes.
    out = []
    for a in args:
        if any(c in a for c in " \t\n\"'\\><~|&;$*?#()`"):
            a = '"' + "".join("\\" + c if c in '"`$\\' else c for c in a) + '"'
        # The value's own escaping comes on top: a backslash is written twice.
        out.append(a.replace("\\", "\\\\").replace("%", "%%"))
    return " ".join(out)


def entry():
    return "\n".join(
        [
            "[Desktop Entry]",
            MARK,
            "Type=Application",
            "Name=sublay",
            "GenericName=Subtitles and translation",
            "Comment=Live and offline subtitles and translation of audio, video and images",
            f"Exec={_exec(command())}",
            f"Icon={ICON}",
            "Terminal=false",
            "Categories=Utility;Accessibility;",
            "StartupNotify=false",
            "",
        ]
    )


def _target(dest, default_dir):
    path = Path(os.path.expanduser(dest)) if dest else default_dir or APPLICATIONS
    return path / NAME if not dest or path.is_dir() or dest.endswith(os.sep) else path


def system_entry():
    """The desktop entry a package installed for sublay, or None."""
    return next((p for d in system_data_dirs() if (p := d / "applications" / NAME).is_file()), None)


def install(dest=None, default_dir=None):
    """Writes the entry to dest (a file, or a directory to put sublay.desktop in), by default the
    user's applications directory. Returns the path."""
    if not dest and not default_dir and (system := system_entry()):
        raise SystemExit(f"sublay is already in the application menu, from {system}")
    path = _target(dest, default_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(entry())
    tmp.replace(path)
    return path


def uninstall(dest=None, default_dir=None):
    """Removes an entry install() wrote; returns its path, or None if there was none there."""
    path = _target(dest, default_dir)
    if not installed(path):
        if path.exists():
            raise SystemExit(f"{path} wasn't written by sublay; leaving it alone")
        return None
    path.unlink()
    return path


def installed(path=None):
    path = path or APPLICATIONS / NAME
    try:
        return MARK in path.read_text().splitlines()
    except OSError:
        return False


def autostart(on):
    """Starts live mode with the session, or stops doing so. Returns the entry's path."""
    return install(default_dir=AUTOSTART) if on else (uninstall(default_dir=AUTOSTART) or AUTOSTART / NAME)


def autostarts():
    return installed(AUTOSTART / NAME)
