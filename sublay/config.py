import json
import os
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
try:
    VERSION = metadata.version("sublay")
except metadata.PackageNotFoundError:
    VERSION = "unknown"
# config.toml with every setting, as of the latest commit.
DEFAULTS_URL = "https://github.com/WillyJL/sublay/blob/HEAD/sublay/config.toml"
ICON = ROOT / "icons" / "sublay.svg"
USER = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")) / "sublay"
# What sublay writes for itself: state.toml, llama-server.log.
STATE = Path(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")) / "sublay"
# What sublay downloads: models/, where model `file`s are, and llama.cpp/.
DATA = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")) / "sublay"
# Where config.toml and profiles/ are read from, in order: later ones merge over earlier ones.
DIRS = (ROOT, USER)


def system_data_dirs():
    """Where packages install shared data, such as desktop entries and completion scripts."""
    return [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(profile=None):
    """config.toml, with profiles/<profile>.toml merged over it (tables merge, other values
    replace). Each is the repo's file with the one in ~/.config/sublay merged over it."""
    cfg = _read_merged("config.toml")[0]
    if profile:
        _merge(cfg, _profile(profile))
    return cfg


def _read(path):
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"{path}: {e}") from None


def _read_merged(rel):
    """rel read from every one of DIRS that has it, merged in order, and the last file read;
    (None, None) if none has it."""
    data, where = None, None
    for d in DIRS:
        path = d / rel
        if path.is_file():
            data = _merge(data or {}, _read(path))
            where = path
    return data, where


def _profile(name, chain=()):
    """A profile's settings, merged over those of the profile it extends (extends = "NAME"),
    and so on up."""
    data, _ = _read_merged(f"profiles/{name}.toml")
    if data is None:
        have = ", ".join(profiles()) or "none"
        raise SystemExit(
            f"no profile {name}" + (f" (extended by {chain[-1]})" if chain else "") + f"; available: {have}"
        )
    if name in chain:
        raise SystemExit(f"profiles extend each other in a loop: {' -> '.join((*chain, name))}")
    base = data.pop("extends", None)
    if base is None:
        return data
    if not isinstance(base, str) or not base:
        raise SystemExit(f"profile {name}: extends must be a profile name")
    return _merge(_profile(base, (*chain, name)), data)


def profiles():
    return sorted({p.stem for d in DIRS for p in (d / "profiles").glob("*.toml")})


def apply(cfg, ov):
    """Command-line overrides (the command line's options, by dest) over a loaded config; only the
    ones given (not None/False) apply, except split, translate and partial, which False turns off."""
    if ov.get("stt"):
        cfg["stt"]["model"] = ov["stt"]
    if ov.get("stt_context") is not None:
        cfg["stt"]["context"] = ov["stt_context"]
    if ov.get("stt_vocabulary") is not None:
        cfg["stt"]["vocabulary"] = [t.strip() for t in ov["stt_vocabulary"].split(",") if t.strip()]
    if ov.get("translator"):
        cfg["translate"]["model"] = ov["translator"]
    if ov.get("no_translate"):
        cfg["translate"]["enabled"] = False
    if ov.get("split") is not None:
        cfg["audio"]["split_channels"] = bool(ov["split"])
    if ov.get("live_file"):
        cfg["audio"]["file"] = ov["live_file"]
    if ov.get("live_no_partial"):
        cfg["translate"]["partial"] = False
    # The tray's options, which win over the command line's.
    if ov.get("translate") is not None:
        cfg["translate"]["enabled"] = bool(ov["translate"])
    if ov.get("partial") is not None:
        cfg["translate"]["partial"] = bool(ov["partial"])
    if ov.get("source"):
        cfg["audio"]["source"] = ov["source"]
    if ov.get("screen") is not None:
        cfg["overlay"]["screen"] = ov["screen"]
    if ov.get("align"):
        cfg["overlay"]["align"] = ov["align"]
    return cfg


def _state_path():
    return STATE / "state.toml"


def _state():
    try:
        return tomllib.loads(_state_path().read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _save_state(**values):
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {k: v for k, v in {**_state(), **values}.items() if isinstance(v, (str, int, float))}
    tmp = path.with_suffix(".tmp")
    # JSON strings and numbers are valid TOML values.
    tmp.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in state.items()))
    tmp.replace(path)


def last_profile():
    """The profile last loaded by hand in live mode: a name, "" for config.toml alone, or None
    if there is none yet."""
    p = _state().get("profile")
    return p if isinstance(p, str) else None


def save_last_profile(name):
    _save_state(profile=name or "")


def pace(step, default):
    """Seconds the last run of step (embed, burn) took per second of media, else default."""
    v = _state().get(f"{step}_pace")
    return v if isinstance(v, (int, float)) and v > 0 else default


def save_pace(step, value):
    _save_state(**{f"{step}_pace": value})
