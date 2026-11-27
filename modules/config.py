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
        path = PROFILES / f"{profile}.toml"
        if not path.is_file():
            have = ", ".join(sorted(p.stem for p in PROFILES.glob("*.toml"))) or "none"
            raise SystemExit(f"no profile {path}; available: {have}")
        _merge(cfg, tomllib.loads(path.read_text()))
    return cfg
