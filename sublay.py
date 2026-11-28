#!/usr/bin/env -S sh -c 'exec "$(dirname "$0")/.venv/bin/python" "$0" "$@"'
import argparse
import fcntl
import os
import sys

from modules import config, core


def single_instance():
    """Exit if another instance holds the lock. The kernel drops it when the process dies,
    so a crash never leaves a stale lock behind."""
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/sublay-{os.getuid()}"
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    f = open(os.path.join(run_dir, "sublay.lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        sys.exit(f"sublay is already running (pid {f.read().strip() or '?'})")
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    return f


def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("-p", "--profile", help="merge profiles/PROFILE.toml over config.toml")
    cfg = config.load(pre.parse_known_args()[0].profile)
    ap = argparse.ArgumentParser(parents=[pre])
    ap.add_argument("--stt", help=f"one of {list(k for k in cfg['stt']['models'] if k != cfg['vad']['model'])}")
    ap.add_argument("--translator", help=f"one of {list(cfg['translate']['models'])}")
    ap.add_argument("--no-translate", action="store_true")
    ap.add_argument("--no-partial", action="store_true", help="don't translate in-progress lines")
    media = ap.add_mutually_exclusive_group()
    media.add_argument("--file", help="play a media file through the pipeline instead of system audio")
    media.add_argument("--subs", metavar="MEDIA", help="write MEDIA.LANG.ass (or --format) next to MEDIA, or to -o")
    media.add_argument("--embed", metavar="MEDIA", help="copy MEDIA with subtitle tracks added")
    media.add_argument("--burn", metavar="MEDIA", help="re-encode MEDIA's video with subtitles rendered in")
    media.add_argument("--fetch", nargs="*", metavar="KEY",
                       help="download the selected VAD/STT/translator models, the given model keys, or all")
    ap.add_argument("-o", "--output", help="output path for --subs/--embed/--burn")
    ap.add_argument("--track", choices=["translation", "source", "combined", "all"],
                    help="what --subs writes, --embed adds and --burn renders (all: every track); default from config")
    ap.add_argument("--format", choices=["ass", "srt", "vtt"],
                    help="--subs file format; default from config, else -o's extension, else ass")
    ap.add_argument("--split", action="store_true", help="transcribe left and right channels separately")
    ap.add_argument("-v", "--verbose", action="store_true", help="show native logs")
    ap.add_argument("--debug", action="store_true", help="log partials, drops and join decisions")
    args = ap.parse_args()
    lock = single_instance()  # held until exit
    core.DEBUG = args.debug
    if args.stt:
        cfg["stt"]["model"] = args.stt
    if args.translator:
        cfg["translate"]["model"] = args.translator
    if args.no_translate:
        cfg["translate"]["enabled"] = False
    if args.file:
        cfg["audio"]["file"] = args.file
    if args.no_partial:
        cfg["translate"]["partial"] = False
    if args.split:
        cfg["audio"]["split_channels"] = True

    if args.fetch is not None:
        from modules.fetch import fetch
        fetch(cfg, args.fetch)
        return
    core.load_tc(args.verbose)
    mode = next((m for m in ("subs", "embed", "burn") if getattr(args, m)), None)
    if mode:
        from modules import subtitles
        subtitles.run(cfg, mode, getattr(args, mode), args.output, args.track, args.format)
    else:
        from modules import overlay
        overlay.run(cfg)


if __name__ == "__main__":
    main()
