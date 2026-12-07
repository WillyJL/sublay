"""Downloads what a config needs: model files, and llama-server as upstream's prebuilt release.
Callers hold the instance lock, so only one sublay downloads at a time. An interrupted download
stays as <file>.part and resumes the next time the file is needed."""
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import core
from .config import DATA

# llama.cpp v1.1.1; its binaries are published under the matching nightly build.
LLAMA_BUILD = "b12977"
LLAMA_ASSETS = {
    "x86_64": ("ubuntu-vulkan-x64", "0c594d3959fc30b3bec61f7a6a488552bc78d97f3793ebd9e96400a4c168381a"),
    "aarch64": ("ubuntu-vulkan-arm64", "de471cf4f19b56cf41e08ea224ab821977a5d04073e493719e1b37fea0148611"),
}
RETRIES = 5

# The download underway, as text, or None; and who to tell when it changes (live mode's tray).
current = None
listeners = []
# Image requests in live mode can ask for the same file at once.
_lock = threading.Lock()


class Cancelled(Exception):
    pass


def model(m, what, cancel=None):
    """The path of model config m (a [*.models.*] table), downloaded first if it isn't there."""
    path = DATA / "models" / os.path.expanduser(m["file"])
    if path.exists():
        return path
    if not m.get("url"):
        raise SystemExit(f"{what}: {path} is missing and has no url to download it from")
    return _get(m["url"], path, what, cancel)


def llama_server(cfg, cancel=None):
    """[translate.server] binary if set, else the pinned prebuilt one, downloaded if need be."""
    if binary := cfg["translate"]["server"].get("binary"):
        return Path(os.path.expanduser(binary))
    home = DATA / "llama.cpp"
    path = home / LLAMA_BUILD / "llama-server"
    if path.exists():
        return path
    machine = platform.machine()
    if sys.platform != "linux" or machine not in LLAMA_ASSETS:
        raise SystemExit(f"no prebuilt llama-server for {sys.platform} {machine}; "
                         "set [translate.server] binary to one of your own")
    flavor, sha256 = LLAMA_ASSETS[machine]
    name = f"llama-{LLAMA_BUILD}-bin-{flavor}.tar.gz"
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}/{name}"
    archive = _get(url, home / name, "llama-server", cancel, sha256)
    tmp = home / f".{LLAMA_BUILD}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    with tarfile.open(archive) as tar:
        tar.extractall(tmp, filter="data")
    (top,) = tmp.iterdir()
    top.rename(home / LLAMA_BUILD)
    tmp.rmdir()
    archive.unlink()
    for old in home.iterdir():
        if old.name != LLAMA_BUILD:
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    core.log(f"llama-server {LLAMA_BUILD} installed in {home / LLAMA_BUILD}")
    return path


def fetch(cfg, keys):
    """--fetch. keys: model keys, ["all"] for every model, or [] for what cfg uses: VAD, STT,
    llama-server and translator, OCR and LaMa."""
    models = {**cfg["stt"]["models"], **cfg["translate"]["models"], **cfg["image"]["models"]}
    if not keys:
        keys = [cfg["vad"]["model"], cfg["stt"]["model"], cfg["translate"]["model"],
                cfg["image"]["ocr_det"], cfg["image"]["ocr_rec"]]
        if cfg["image"]["inpaint"] != "fill":
            keys.append("lama")
        llama_server(cfg)
    elif keys == ["all"]:
        keys = list(models)
    for key in keys:
        if key not in models:
            sys.exit(f"unknown model key {key!r}; known: {', '.join(models)}")
    for key in keys:
        path = model(models[key], key)
        core.log(f"{key}: {path}")


def _get(url, dest, what, cancel=None, sha256=None):
    with _lock:
        if dest.exists():
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        core.log(f"downloading {what} from {url}")
        for attempt in range(RETRIES + 1):
            had = _size_of(part)
            try:
                _download(url, part, what, cancel)
                break
            except OSError as e:
                # Retried: server errors, connections that dropped after getting somewhere, and a
                # .part thrown away to start over. Not: a 404, or no connection at all (offline).
                if isinstance(e, urllib.error.HTTPError):
                    retry = e.code >= 500
                else:
                    retry = _size_of(part) != had
                if not retry or attempt == RETRIES:
                    kept = f" (kept {part.name} to resume)" if part.exists() else ""
                    raise SystemExit(f"couldn't download {what}: {e}{kept}") from None
                core.log(f"{what}: {e}; retrying")
                time.sleep(2 ** attempt)
            finally:
                _status(None)
                core.progress(None)
        if sha256:
            h = hashlib.sha256()
            with open(part, "rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
            if h.hexdigest() != sha256:
                part.unlink()
                raise SystemExit(f"{what}: download doesn't match its sha256, deleted it")
        part.rename(dest)
        core.log(f"downloaded {what} to {dest}")
        return dest


def _open(url, start, end=""):
    headers = {"User-Agent": "sublay"}
    if start or end != "":
        headers["Range"] = f"bytes={start}-{end}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)


def _size_of(path):
    return path.stat().st_size if path.exists() else 0


def _download(url, part, what, cancel):
    have = _size_of(part)
    try:
        resp = _open(url, have)
    except urllib.error.HTTPError as e:
        if e.code != 416:
            raise
        # Asked for the bytes after the whole file: the .part is complete, unless the file changed.
        with _open(url, 0, 0) as r:
            if r.status == 206 and int(r.headers["Content-Range"].rpartition("/")[2]) == have:
                return
        part.unlink()
        raise OSError("the file changed since the download began; starting over")
    with resp:
        if resp.status == 206:
            total = int(resp.headers["Content-Range"].rpartition("/")[2])
        else:
            have, total = 0, int(resp.headers.get("Content-Length") or 0)
        if have:
            core.log(f"{what}: resuming at {_size(have)}")
        logged = int(have / total * 10) if total else 0
        with open(part, "ab" if have else "wb") as f:
            while chunk := resp.read(1 << 20):
                if cancel and cancel():
                    core.log(f"{what}: download stopped at {_size(have)}")
                    raise Cancelled
                f.write(chunk)
                have += len(chunk)
                frac = have / total if total else None
                text = f"{what} {_size(have)}" + (f" / {_size(total)}" if total else "")
                _status(f"downloading {text}" + (f" ({frac:.0%})" if frac is not None else ""))
                if frac is not None:
                    core.progress(frac, f"downloading {text}")
                    if int(frac * 10) > logged:
                        logged = int(frac * 10)
                        core.log(f"downloading {text} ({frac:.0%})")
    if total and have != total:
        raise OSError(f"got {_size(have)} of {_size(total)}")


_told = 0.0


def _status(text):
    """Tells listeners about the download underway, at most twice a second until it's over."""
    global current, _told
    now = time.monotonic()
    if text is not None and now - _told < 0.5:
        return
    _told, current = now, text
    for f in list(listeners):
        f()


def _size(n):
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB" if n >= 1e8 else f"{n / 1e6:.1f} MB"
