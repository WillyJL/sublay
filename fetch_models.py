#!/usr/bin/env python3
"""Download models listed in config.toml.

  ./fetch_models.py            the selected stt/translate models + VAD
  ./fetch_models.py all        every model in the config
  ./fetch_models.py KEY...     specific model keys (e.g. whisper shisa)
  -p PROFILE                   apply profiles/PROFILE.toml first
"""
import subprocess
import sys

import config
from config import ROOT

args = sys.argv[1:]
profile = None
if args[:1] in (["-p"], ["--profile"]) and len(args) > 1:
    profile, args = args[1], args[2:]
cfg = config.load(profile)

models = {**cfg["stt"]["models"], **cfg["translate"]["models"]}
if not args:
    keys = [cfg["vad"]["model"], cfg["stt"]["model"], cfg["translate"]["model"]]
elif args == ["all"]:
    keys = list(models)
else:
    keys = args

for key in keys:
    if key not in models:
        sys.exit(f"unknown model key {key!r}; known: {', '.join(models)}")
    m = models[key]
    dest = ROOT / m["file"]
    if dest.exists():
        print(f"[{key}] already present: {dest.name}")
        continue
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print(f"[{key}] {m['url']}")
    subprocess.run(["curl", "-fL", "-C", "-", "--retry", "5", "-o", str(part), m["url"]], check=True)
    part.rename(dest)
