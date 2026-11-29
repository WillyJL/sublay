"""Download models listed in the config."""
import subprocess
import sys

from .config import ROOT


def fetch(cfg, keys):
    """keys: model keys, ["all"] for every model, or [] for the selected VAD/STT/translator/OCR."""
    models = {**cfg["stt"]["models"], **cfg["translate"]["models"], **cfg["image"]["models"]}
    if not keys:
        keys = [cfg["vad"]["model"], cfg["stt"]["model"], cfg["translate"]["model"],
                cfg["image"]["ocr_det"], cfg["image"]["ocr_rec"]]
        if cfg["image"]["inpaint"] != "fill":
            keys.append("lama")
    elif keys == ["all"]:
        keys = list(models)
    for key in keys:
        if key not in models:
            sys.exit(f"unknown model key {key!r}; known: {', '.join(models)}")
    for key in keys:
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
