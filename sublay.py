#!/usr/bin/env -S sh -c 'exec "$(dirname "$0")/.venv/bin/python" "$0" "$@"'
import argparse
import fcntl
import os
import sys

from modules import config, core


def single_instance(wait=False):
    """Exit (or with wait, block until it's free) if another instance holds the lock. The kernel
    drops it when the process dies, so a crash never leaves a stale lock behind."""
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/sublay-{os.getuid()}"
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    f = open(os.path.join(run_dir, "sublay.lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        holder = f.read().strip() or "?"
        if not wait:
            sys.exit(f"sublay is already running (pid {holder})")
        core.log(f"waiting for the running sublay (pid {holder}) to finish")
        fcntl.flock(f, fcntl.LOCK_EX)
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    return f


def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("-p", "--profile")
    cfg = config.load(pre.parse_known_args()[0].profile)
    ap = argparse.ArgumentParser(description="Live or offline subtitles and translation, fully local.")

    shared = ap.add_argument_group("shared options")
    shared.add_argument("-p", "--profile", help="merge profiles/PROFILE.toml over config.toml")
    shared.add_argument("--stt", help=f"one of {list(k for k in cfg['stt']['models'] if k != cfg['vad']['model'])}")
    shared.add_argument("--stt-context", metavar="TEXT", help="describe the audio to the STT (overrides stt.context)")
    shared.add_argument("--stt-vocabulary", metavar="TERMS",
                        help="comma-separated terms to bias the STT towards (overrides stt.vocabulary)")
    shared.add_argument("--translator", help=f"one of {list(cfg['translate']['models'])}")
    shared.add_argument("--no-translate", action="store_true")
    shared.add_argument("--split", action="store_true", help="transcribe left and right channels separately")
    shared.add_argument("-v", "--verbose", action="store_true", help="show native logs")
    shared.add_argument("--debug", action="store_true", help="log partials, drops and join decisions")

    modes = ap.add_argument_group("modes")
    mode = modes.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="live subtitles of system audio in an overlay (default)")
    mode.add_argument("--subs", metavar="MEDIA", help="subtitle a media file offline (see --subs-mode)")
    mode.add_argument("--image", metavar="SRC",
                      help="translate the text in an image file (- for stdin)")
    mode.add_argument("--fetch", nargs="*", metavar="KEY",
                      help="download the selected VAD/STT/translator models, the given model keys, or all")

    live = ap.add_argument_group("live overlay options")
    live.add_argument("--live-file", metavar="MEDIA", help="play a media file through the overlay instead of system audio")
    live.add_argument("--live-no-partial", action="store_true", help="don't translate in-progress lines")

    subs = ap.add_argument_group("--subs options")
    subs.add_argument("--subs-mode", choices=["file", "embed", "burn"],
                      help="file: write subtitle files next to MEDIA (default); embed: copy MEDIA with "
                           "subtitle tracks added; burn: re-encode MEDIA's video with subtitles rendered in")
    shared.add_argument("-o", "--output", "--subs-output", "--image-output", metavar="PATH",
                        help="--subs: output path, default MEDIA.LANG.FORMAT, MEDIA.subbed.EXT or "
                             "MEDIA.burned.EXT; --image: write the translated image here (PNG)")
    subs.add_argument("--subs-track", choices=["translation", "source", "combined", "all"],
                      help="what to write, embed or burn (all: every track, not for burn); default from config, "
                           "else all, or combined for burn")
    subs.add_argument("--subs-format", choices=["ass", "srt", "vtt"],
                      help="file format for --subs-mode file; default from config, else -o's extension, else ass")
    args = ap.parse_args()

    def used(prefix):
        return [k for k, v in vars(args).items() if k.startswith(prefix) and v not in (None, False)]

    if args.subs is None and used("subs_"):
        ap.error("--subs-* options need --subs")
    if (args.subs is not None or args.fetch is not None or args.image is not None) and used("live_"):
        ap.error("--live-* options need --live (or no mode)")
    if args.output is not None and args.subs is None and args.image is None:
        ap.error("-o needs --subs or --image")
    if args.image is not None and args.output is None:
        ap.error("--image needs -o for now")
    if args.subs_format and args.subs_mode not in (None, "file"):
        ap.error("--subs-format only applies to --subs-mode file")

    core.DEBUG = args.debug
    lock = single_instance(wait=args.image is not None)  # held until exit
    if args.stt:
        cfg["stt"]["model"] = args.stt
    if args.stt_context is not None:
        cfg["stt"]["context"] = args.stt_context
    if args.stt_vocabulary is not None:
        cfg["stt"]["vocabulary"] = [t.strip() for t in args.stt_vocabulary.split(",") if t.strip()]
    if args.translator:
        cfg["translate"]["model"] = args.translator
    if args.no_translate:
        cfg["translate"]["enabled"] = False
    if args.split:
        cfg["audio"]["split_channels"] = True
    if args.live_file:
        cfg["audio"]["file"] = args.live_file
    if args.live_no_partial:
        cfg["translate"]["partial"] = False

    if args.fetch is not None:
        from modules.fetch import fetch
        fetch(cfg, args.fetch)
        return
    if args.image is not None:
        from modules import image
        image.run_standalone(cfg, args.image, args.output, lock)
        return
    core.load_tc(args.verbose)
    if args.subs is not None:
        from modules import subtitles
        subtitles.run(cfg, args.subs_mode or "file", args.subs, args.output, args.subs_track, args.subs_format)
    else:
        from modules import overlay
        overlay.run(cfg)


if __name__ == "__main__":
    main()
