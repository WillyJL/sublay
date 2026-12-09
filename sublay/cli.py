import argparse

import argcomplete

from . import malloc

# Before the imports below, which start threads (numpy's OpenBLAS among them).
malloc.limit_arenas()

import os
import sys
from typing import Any

from . import completion, config

PATH_OPTIONS = (
    "--video",
    "--image",
    "--live-file",
    "-o",
    "--output",
    "--video-output",
    "--image-output",
    "--install-desktop",
    "--uninstall-desktop",
)


def _complete(action: Any, completer):
    """Sets argcomplete's completer for action, an attribute argparse doesn't declare."""
    action.completer = completer


def glue_dash_paths(argv, options):
    """argparse takes a value starting with - for an option unless it's glued on with =:
    glues it after the options that take a path, unless it's one of options as argparse would
    read it: a short one with anything after it, or a long one, abbreviated or not, with or
    without =VALUE."""

    def option(v):
        if v.startswith("--"):
            name = v.split("=", 1)[0]
            return any(o.startswith(name) for o in options if o.startswith("--"))
        return v[:2] in options

    out = []
    i = 0
    while i < len(argv):
        a = argv[i]
        out.append(a)
        i += 1
        if a == "--":
            out += argv[i:]
            break
        if a in PATH_OPTIONS and i < len(argv):
            v = argv[i]
            if len(v) > 1 and v[0] == "-" and not option(v):
                out[-1] = f"{a}={v}"
                i += 1
    return out


def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("-p", "--profile")
    completing = completion.completing()
    # While completing, the choices are those of the profile already typed out.
    argv = glue_dash_paths(completion.words() if completing else sys.argv[1:], {"-p", "--profile"})
    if completing and argv[-1:] in (["-p"], ["--profile"]):
        argv = argv[:-1]
    try:
        cfg = config.load(pre.parse_known_args(argv)[0].profile)
    except SystemExit:
        if not completing:
            raise
        cfg = config.load()
    ap = argparse.ArgumentParser(
        description="Live or offline subtitles and translation, fully local. "
        "[Bracketed] choices are what applies without the option, "
        "from config.toml and the profile."
    )

    def choices(names, active):
        return {"choices": names, "metavar": "{" + ",".join(f"[{n}]" if n == active else n for n in names) + "}"}

    vc = cfg["video"]

    shared = ap.add_argument_group("shared options")
    _complete(
        shared.add_argument("-p", "--profile", help="merge profiles/PROFILE.toml over config.toml"),
        lambda **_: config.profiles(),
    )
    shared.add_argument(
        "--stt",
        **choices([k for k in cfg["stt"]["models"] if k != cfg["vad"]["model"]], cfg["stt"]["model"]),
        help="speech-to-text model",
    )
    _complete(
        shared.add_argument(
            "--stt-context", metavar="TEXT", help="describe the audio to the STT (overrides stt.context)"
        ),
        argcomplete.SuppressCompleter(),
    )
    _complete(
        shared.add_argument(
            "--stt-vocabulary",
            metavar="TERMS",
            help="comma-separated terms to bias the STT towards (overrides stt.vocabulary)",
        ),
        argcomplete.SuppressCompleter(),
    )
    shared.add_argument(
        "--translator", **choices(list(cfg["translate"]["models"]), cfg["translate"]["model"]), help="translation model"
    )
    shared.add_argument("--no-translate", action="store_true")
    shared.add_argument("--split", action="store_true", help="transcribe left and right channels separately")
    shared.add_argument("-v", "--verbose", action="store_true", help="show native logs")
    shared.add_argument("--debug", action="store_true", help="log partials, drops and join decisions")

    modes = ap.add_argument_group("modes")
    mode = modes.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="live subtitles of system audio in an overlay (default)")
    mode.add_argument(
        "--video",
        metavar="MEDIA",
        help="subtitle a video or audio file offline (see --video-subs); an audio file's video, "
        "when one is written, is its cover art or black",
    )
    _complete(
        mode.add_argument(
            "--image",
            metavar="SRC",
            help="translate the text in an image: a file, - for stdin, clip for the clipboard, or "
            "region to select part of the screen; "
            "shown in a window unless -o is given",
        ),
        lambda prefix, **kw: (
            [s for s in ("clip", "region", "-") if s.startswith(prefix)]
            + list(argcomplete.FilesCompleter()(prefix, **kw))
        ),
    )
    _complete(
        mode.add_argument(
            "--fetch",
            nargs="*",
            metavar="KEY",
            help="download what is selected now (VAD, STT, llama-server and translator, OCR, LaMa), "
            "the given model keys, or all models",
        ),
        lambda **_: [
            "all",
            *dict.fromkeys([*cfg["stt"]["models"], *cfg["translate"]["models"], *cfg["image"]["models"]]),
        ],
    )
    mode.add_argument(
        "--install-desktop",
        nargs="?",
        const="",
        metavar="PATH",
        help="add sublay to the application menu: write a desktop entry starting this sublay to "
        "PATH (a file or directory), by default ~/.local/share/applications",
    )
    mode.add_argument(
        "--uninstall-desktop",
        nargs="?",
        const="",
        metavar="PATH",
        help="remove the desktop entry --install-desktop wrote",
    )
    mode.add_argument("--autostart", choices=["yes", "no"], help="start live mode with the desktop session")
    mode.add_argument(
        "--completion",
        choices=completion.SHELLS,
        help="print the shell's completion script, for packages to install (bash: "
        "/usr/share/bash-completion/completions/sublay, zsh: _sublay in a folder in "
        "fpath, fish: /usr/share/fish/vendor_completions.d/sublay.fish)",
    )
    mode.add_argument(
        "--install-completions",
        action="store_true",
        help="write bash and fish completion scripts for this user, where they're found without setup",
    )
    mode.add_argument(
        "--uninstall-completions", action="store_true", help="remove the scripts --install-completions wrote"
    )

    live = ap.add_argument_group("--live options")
    live.add_argument(
        "--live-file", metavar="MEDIA", help="play a media file through the overlay instead of system audio"
    )
    live.add_argument("--live-no-partial", action="store_true", help="don't translate in-progress lines")

    video = ap.add_argument_group("--video options")
    video.add_argument(
        "--video-subs",
        **choices(["no", "file", "embed", "burn"], "file"),
        help="no: no subtitles, no transcription; file: write subtitle files, next "
        "to -o's video if given, else MEDIA; embed: copy MEDIA with subtitle tracks added; "
        "burn: re-encode MEDIA's video with subtitles rendered in",
    )
    shared.add_argument(
        "-o",
        "--output",
        "--video-output",
        "--image-output",
        metavar="PATH",
        help="--video: the output video, always a video whatever --video-subs is (default "
        "MEDIA.subbed.EXT for embed, MEDIA.burned.EXT for burn, none otherwise), in the "
        "container its extension names; --image: write the translated image here (PNG)",
    )
    video.add_argument(
        "--video-subs-track",
        **choices(["translation", "source", "combined", "all"], vc["subs_track"] or "all"),
        help="what to write, embed or burn (all: every track, not for burn)"
        + ("" if vc["subs_track"] else "; combined when burning"),
    )
    video.add_argument(
        "--video-subs-format",
        **choices(["ass", "srt", "vtt"], vc["subs_format"] or "ass"),
        help="file format for --video-subs file",
    )
    video.add_argument(
        "--video-chapters",
        **choices(["no", "auto", "translation", "combined"], vc["chapters"]),
        help="translate chapter titles, into the output video if there is one, else "
        'MEDIA.chapters.txt: just the translation, combined as "Translation (Source)", '
        "or auto: translation when the subtitles are, else combined (always with "
        "--video-subs no)",
    )
    _complete(
        video.add_argument(
            "--video-chapters-context",
            type=int,
            metavar="N",
            help="show the model the first N lines said in each chapter (with --video-subs no, "
            f"from subtitles next to or in MEDIA), 0 = off; [{vc['chapters_context']}]",
        ),
        argcomplete.SuppressCompleter(),
    )

    img = ap.add_argument_group("--image options")
    img.add_argument(
        "--image-inpaint",
        **choices(["auto", "fill", "lama"], cfg["image"]["inpaint"]),
        help="how text is erased: auto (LaMa on busy backgrounds), fill (never LaMa) or lama (LaMa everywhere)",
    )
    # Completing exits here; what follows (and its imports) is only for running.
    argcomplete.autocomplete(ap)
    from . import core

    args = ap.parse_args(glue_dash_paths(sys.argv[1:], {o for a in ap._actions for o in a.option_strings}))
    # ffmpeg would take a relative path starting with - for an option too.
    for k in ("video", "live_file", "output"):
        if getattr(args, k):
            setattr(args, k, os.path.abspath(getattr(args, k)))

    def used(prefix):
        return [k for k, v in vars(args).items() if k.startswith(prefix) and v is not None and v is not False]

    if args.video is None and used("video_"):
        ap.error("--video-* options need --video")
    if args.image is None and used("image_"):
        ap.error("--image-* options need --image")
    desktop_mode = args.install_desktop is not None or args.uninstall_desktop is not None or args.autostart
    completion_mode = args.completion or args.install_completions or args.uninstall_completions
    if (
        args.video is not None or args.fetch is not None or args.image is not None or desktop_mode or completion_mode
    ) and used("live_"):
        ap.error("--live-* options need --live (or no mode)")
    if args.completion:
        print(completion.script(args.completion), end="")
        return
    if args.install_completions:
        for path in completion.install():
            core.log(f"wrote {path}")
        if not completion.bash_completion_installed():
            core.log(
                "bash: bash-completion isn't installed, and it's what loads the script; install it "
                "from your distribution's packages"
            )
        core.log(
            "zsh: there is no standard folder for a user's completions, save the output of "
            "`sublay --completion zsh` as a file named _sublay in one of the folders from `echo $fpath`"
        )
        return
    if args.uninstall_completions:
        removed = completion.uninstall()
        for path in removed:
            core.log(f"removed {path}")
        if not removed:
            core.log("no completion scripts to remove")
        return
    if desktop_mode:
        from . import desktop

        if args.install_desktop is not None:
            core.log(f"wrote {desktop.install(args.install_desktop or None)}")
        elif args.uninstall_desktop is not None:
            path = desktop.uninstall(args.uninstall_desktop or None)
            core.log(f"removed {path}" if path else "no desktop entry to remove")
        elif args.autostart == "yes":
            core.log(f"starting with the session: wrote {desktop.autostart(True)}")
        else:
            core.log(f"not starting with the session: no {desktop.autostart(False)}")
        return
    if args.output is not None and args.video is None and args.image is None:
        ap.error("-o needs --video or --image")
    if args.video_subs_format and args.video_subs not in (None, "file"):
        ap.error("--video-subs-format only applies to --video-subs file")
    if args.video_subs_track and args.video_subs == "no":
        ap.error("--video-subs-track doesn't apply to --video-subs no")
    # Nothing to transcribe or translate: no models, live mode or instance lock needed.
    if args.video is not None and args.video_subs == "no":
        from . import video

        translating = cfg["translate"]["enabled"] and not args.no_translate
        copy_only = not translating or video.chapters_how(cfg, "no", None, args.video_chapters) == "no"
    else:
        copy_only = False

    core.DEBUG = args.debug
    if args.image is not None:
        # Before the lock: with a live instance running, --image is only its client.
        from . import control

        control.run_image(cfg, args.image, args.output, args.image_inpaint)
        return
    # Flags not given are None, not False: a split of False would turn off a profile's split.
    overrides = {
        k: getattr(args, k) if getattr(args, k) is not False else None
        for k in (
            "stt",
            "stt_context",
            "stt_vocabulary",
            "translator",
            "no_translate",
            "split",
            "live_file",
            "live_no_partial",
        )
    }
    if args.video is None and args.fetch is None:
        # Live mode loads nothing until asked, unless the command line picks a setup.
        from . import service

        given = {k: v for k, v in overrides.items() if v not in (None, False)}
        home = service.Home()
        if args.profile is not None or given:
            home = service.Home(args.profile or "", given)
            if args.profile is not None:
                config.save_last_profile(args.profile)
        core.load_tc(args.verbose)
        service.run(cfg, home)
        return
    if args.video is not None and not copy_only:
        from . import control

        if control.live(cfg["live"]["port"]):
            # Live mode runs it on its models, loading this profile for it if need be.
            control.run_video(
                cfg["live"]["port"],
                {
                    "media": args.video,
                    "output": args.output,
                    "subs": args.video_subs,
                    "subs_track": args.video_subs_track,
                    "subs_format": args.video_subs_format,
                    "chapters": args.video_chapters,
                    "chapters_context": args.video_chapters_context,
                    "profile": args.profile or "",
                    **{k: v for k, v in overrides.items() if not k.startswith("live_")},
                },
            )
            return
    _lock = None if copy_only else core.single_instance()  # held until exit
    config.apply(cfg, overrides)
    if args.video_chapters_context is not None:
        cfg["video"]["chapters_context"] = args.video_chapters_context
    core.progress_taps.append(core.draw_bar)
    if args.fetch is not None:
        from .fetch import fetch

        fetch(cfg, args.fetch)
        return
    if not copy_only:
        core.load_tc(args.verbose)
    from . import video

    video.run(
        cfg,
        args.video_subs or "file",
        args.video,
        args.output,
        args.video_subs_track,
        args.video_subs_format,
        args.video_chapters,
    )
