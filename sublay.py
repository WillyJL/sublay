#!/usr/bin/env -S sh -c 'f="$(realpath "$0")"; exec "$(dirname "$f")/.venv/bin/python" "$f" "$@"'
import argparse

from modules import config, core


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
                      help="translate the text in an image: a file, - for stdin, clip for the clipboard, or "
                           "region to select part of the screen; "
                           "shown in a window unless -o is given")
    mode.add_argument("--fetch", nargs="*", metavar="KEY",
                      help="download the selected VAD/STT/translator models, the given model keys, or all")

    live = ap.add_argument_group("--live options")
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

    img = ap.add_argument_group("--image options")
    img.add_argument("--image-inpaint", choices=["auto", "fill", "lama"],
                     help="how text is erased: auto (LaMa on busy backgrounds, if fetched), fill (never LaMa) or "
                          "lama (LaMa everywhere); default from config ([image] inpaint)")
    args = ap.parse_args()

    def used(prefix):
        return [k for k, v in vars(args).items() if k.startswith(prefix) and v not in (None, False)]

    if args.subs is None and used("subs_"):
        ap.error("--subs-* options need --subs")
    if args.image is None and used("image_"):
        ap.error("--image-* options need --image")
    if (args.subs is not None or args.fetch is not None or args.image is not None) and used("live_"):
        ap.error("--live-* options need --live (or no mode)")
    if args.output is not None and args.subs is None and args.image is None:
        ap.error("-o needs --subs or --image")
    if args.subs_format and args.subs_mode not in (None, "file"):
        ap.error("--subs-format only applies to --subs-mode file")

    core.DEBUG = args.debug
    if args.image is not None:
        # Before the lock: with a live instance running, --image is only its client.
        from modules import control
        control.run_image(cfg, args.image, args.output, args.image_inpaint)
        return
    # Flags not given are None, not False: a split of False would turn off a profile's split.
    overrides = {k: getattr(args, k) if getattr(args, k) is not False else None
                 for k in ("stt", "stt_context", "stt_vocabulary", "translator", "no_translate", "split", "live_file",
                           "live_no_partial")}
    if args.subs is None and args.fetch is None:
        # Live mode loads nothing until asked, unless the command line picks a setup.
        from modules import service
        given = {k: v for k, v in overrides.items() if v not in (None, False)}
        home = service.Home()
        if args.profile is not None or given:
            home = service.Home(args.profile or "", given)
            if args.profile is not None:
                config.save_last_profile(args.profile)
        core.load_tc(args.verbose)
        service.run(cfg, home)
        return
    if args.subs is not None:
        from modules import control
        if control.live(cfg["live"]["port"]):
            # Live mode runs it on its models, loading this profile for it if need be.
            control.run_subs(cfg["live"]["port"], {
                "media": args.subs, "output": args.output, "mode": args.subs_mode, "track": args.subs_track,
                "format": args.subs_format, "profile": args.profile or "",
                **{k: v for k, v in overrides.items() if not k.startswith("live_")}})
            return
    lock = core.single_instance()  # held until exit
    config.apply(cfg, overrides)
    if args.fetch is not None:
        from modules.fetch import fetch
        fetch(cfg, args.fetch)
        return
    core.load_tc(args.verbose)
    from modules import subtitles
    core.progress_taps.append(core.draw_bar)
    subtitles.run(cfg, args.subs_mode or "file", args.subs, args.output, args.subs_track, args.subs_format)


if __name__ == "__main__":
    main()
