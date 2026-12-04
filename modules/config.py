import json
import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "profiles"


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(profile=None):
    """config.toml, with profiles/<profile>.toml merged over it (tables merge, other values replace)."""
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    if profile:
        _merge(cfg, _profile(profile))
    return cfg


def _profile(name, chain=()):
    """A profile's settings, merged over those of the profile it extends (extends = "NAME"),
    and so on up."""
    path = PROFILES / f"{name}.toml"
    if not path.is_file():
        have = ", ".join(profiles()) or "none"
        raise SystemExit(f"no profile {path}" + (f" (extended by {chain[-1]})" if chain else "")
                         + f"; available: {have}")
    if name in chain:
        raise SystemExit(f"profiles extend each other in a loop: {' -> '.join((*chain, name))}")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"{path}: {e}") from None
    base = data.pop("extends", None)
    if base is None:
        return data
    if not isinstance(base, str) or not base:
        raise SystemExit(f"{path}: extends must be a profile name")
    return _merge(_profile(base, (*chain, name)), data)


def profiles():
    return sorted(p.stem for p in PROFILES.glob("*.toml"))


def apply(cfg, ov):
    """Command-line overrides (sublay.py's options, by dest) over a loaded config; only the
    ones given (not None/False) apply, except split, which False turns off."""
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
    return cfg


def _state_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "sublay" / "state.toml"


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
