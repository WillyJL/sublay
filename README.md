# sublay

Live subtitles + English translation of system audio, as a click-through overlay, or offline
for media files; and translation of the text in images, from the screen, clipboard or browser.
Fully local.

parec (default sink monitor) → Silero VAD → transcribe.cpp (Vulkan) → llama-server (Vulkan) → PyQt6 overlay (XWayland)

> [!NOTE] 
> Yes, this app was made almost entirely by AI.
>
> I don't believe it to be entirely AI slop: it works, the engineering decisions behind it make sense, and to my knowledge
> there is no equivalent program. I chose to let AI do most of the work as this field is foreign to me, and I don't care
> enough about this functionality to spend a year working on it, but I did care enough about it to have an AI do it for me.
>
> If it means anything to you: I run this on my own PC daily in background, and it works way better than I'd have imagined.

## Requirements

- Linux, on X11 or Wayland (the overlay and windows go through XWayland there).
- Python 3.12 or later, and uv or pipx to install sublay.
- A GPU with a Vulkan driver and ideally 16 GB of VRAM (what sublay targets). \
  The default models take about 11 GB, so 12 GB of VRAM is a bit tight; profiles can pick smaller
  models, and `[translate.server] url` can leave the translation to another machine (see below).
  
- PulseAudio, or PipeWire with its PulseAudio server (`parec`, `pactl`), for live subtitles of
  the system audio.
- FFmpeg (`ffmpeg`, `ffprobe`), for `--video` and `--live-file`.
- spectacle, grim or gnome-screenshot (or `[image] capture`), for `--image region`, and on Wayland
  wl-clipboard, for images on the clipboard.
- For the browser extension, Firefox 140 or Chrome 123, or later.

## Setup

Nothing is compiled: the Python packages all come as wheels (transcribe.cpp's with its
Vulkan backend), and the rest is downloaded when first needed into `~/.local/share/sublay`
(under `$XDG_DATA_HOME` if set): the models a profile uses when it loads, the OCR models and
LaMa on the first image, and llama-server as upstream's prebuilt Vulkan build of a pinned
llama.cpp release. Progress shows in the console and the tray tooltip. An interrupted
download resumes the next time it's needed.

```sh
uv tool install sublay       # or pipx install sublay
sublay --fetch               # optional: download what's selected now; `all` or model keys for others
sublay --install-desktop     # optional: add it to the application menu (--uninstall-desktop removes it)
sublay --autostart yes       # optional: start live mode with the desktop session
sublay --install-completions # optional: Tab completion in bash and fish (--uninstall-completions removes it)
```

Completion offers options, their choices, the profiles, and the models of the profile given
with `-p`, read from the config as you type. `--install-completions` writes the scripts where
bash and fish find them for the user without any setup, and warns when bash-completion, which
bash needs to load them, isn't installed. zsh has no such folder, so save the output of
`sublay --completion zsh` as a file named `_sublay` in one of the folders in `$fpath`.
Packages install them system-wide instead, with no setup for any shell:

```sh
sublay --completion bash > /usr/share/bash-completion/completions/sublay
sublay --completion zsh  > /usr/share/zsh/site-functions/_sublay
sublay --completion fish > /usr/share/fish/vendor_completions.d/sublay.fish
```

From a checkout of [the repository](https://github.com/WillyJL/sublay), `uv run sublay` runs it without installing anything outside `.venv/`, and
`uv run pytest` runs the tests (no models, GPU or display needed), including that the code is
formatted as `uv run ruff format` leaves it and passes `uv run ruff check`.

`[translate.server] binary` runs a llama-server of your own instead (CUDA, ROCm, a newer build).
`[translate.server] url` uses one that's already running elsewhere, such as on a GPU server on
the LAN (`api_key` if it was started with `--api-key`): sublay then starts and downloads no
llama-server or translator model, and the server must be serving the model `translate.model`
describes, whose prompts and sampling are still used.

## Usage

```sh
sublay                            # live mode (same as --live), nothing loaded yet; Ctrl+C to quit
sublay -p jpn                     # live mode with the jpn profile merged over config.toml
sublay -p jpn --translator vntl
sublay --live-file clip.mkv       # feed a media file instead of system audio
sublay --split                    # left and right channels as separate speakers
sublay --live-no-partial          # only translate finished lines
sublay --debug                    # log partials, drops and join decisions
```

### Live mode

Live mode is made to run in the background all the time (start it with your session). Plain
`sublay` loads nothing: no models, no llama-server, no audio capture, just a tray icon
and the local server for images, the browser extension and `--video`. Pick what to load from
the tray's *Profile* menu: *Default* (`config.toml` alone), one of the profiles, or *Disable*
to unload again; a profile picked there loads with listening paused, until you click the
icon. `-p` or any model option on the command line loads that setup at startup, listening.

The icon is grey with nothing loaded, pulses in the colour it is changing to while loading or
unloading, is yellow while listening, dimmed with a pause mark while paused, and blue while
`--video` jobs run. Left-clicking it pauses or resumes listening, or, with nothing loaded, loads
the profile last picked without listening yet (remembered in `~/.local/state/sublay/state.toml`,
under `$XDG_STATE_HOME` if set).
The menu also has *Translate clipboard image*, *Translate region…*, *Active* (unchecking it
unloads the profile, checking it loads the last one, like clicking the icon), *Pause listening*
(stops capturing audio altogether), *Reset listening* (starts over as if just launched: the line
being heard, the VAD's state and the translation context are forgotten).

*Options* change things until sublay quits, and stay when switching profiles: *Audio source*,
*Overlay screen*, *Overlay alignment*, *Split channels* (like `--split`), *Translate* and
*Translate in-progress lines*. They win over the config and the command line. *Settings* are
saved: *Edit config…* opens `~/.config/sublay/config.toml` (created if missing), *Manage
models…* lists the downloaded models by what they're for, with their size and the profiles that use them, to delete
them (they download again when next needed) or open their folder, the next two open the
profiles and log folders, and *Show in application menu* (`--install-desktop`) and *Start on
login* (`--autostart`) turn those entries on and off.

`--video` hands its job to a running live mode instead of loading the models a second time. Live
mode queues it, loads the profile and models it asks for, and the command prints the job's log
as it goes; Ctrl+C cancels the job. While the profile picked in the tray is the job's, listening
and images go on alongside it on the same models; otherwise listening is paused meanwhile and
images are refused. Jobs for the models already loaded go first, as long as no job for other
models was waiting before them. After the last one live mode keeps those models, and listening
as it was, a while (`[live] grace_secs`) in case more come, then goes back to what it had
loaded, or to nothing.

### Subtitling videos

These run as fast as the GPU allows, with no overlay (in live mode when that's running, see
above). After transcribing, every line is retranslated knowing the lines that follow it.

```sh
sublay --video clip.mkv                       # clip.eng.vtt, clip.mul.vtt, clip.jpn.vtt
sublay --video clip.mkv --video-subs-track translation --video-subs-format ass  # just clip.eng.ass
sublay --video clip.mkv -o out.mp4            # out.eng.vtt, out.mul.vtt, out.jpn.vtt and out.mp4
sublay --video clip.mkv --video-subs embed    # clip.subbed.mkv, all tracks added
sublay --video clip.mp4 --video-subs burn     # clip.burned.mp4 with the combined track
sublay --video clip.mkv --video-subs no -o clip.mp4  # no subtitles, just clip.mp4
sublay --video clip.mkv --video-subs no       # just the chapter titles, in clip.chapters.txt
sublay --video talk.mp3 -o talk.mp4           # talk.*.vtt and talk.mp4, the cover art as picture
```

`-o` is always the output video, whatever `--video-subs` is: subtitle files are named after it
and it's written too, a copy of the input (`file`, `no`), with subtitle tracks added
(`embed`) or burned in (`burn`). Without `-o`, `embed` and `burn` write `clip.subbed.mkv` /
`clip.burned.mkv`, and `file` writes no video. The container is the one `-o`'s extension names:
streams are copied as they are, except subtitle tracks MP4/MOV/WebM can't hold, which turn
plain (or are dropped when they're images, like PGS), and attachments outside Matroska. Video
is never re-encoded for a container (WebM needs VP8/VP9/AV1); audio is when the container can't
hold it (to AAC, or Opus for WebM).

Audio files (MP3, M4A, FLAC, WAV, …) work the same way. The video for them is made from their
cover art (scaled to 540–1080 lines) or, without one, black at 1080p, at 10 frames a second.
Without `-o`, `embed` writes `talk.subbed.mkv` and `burn` `talk.burned.mp4`; `-o` can't be an
audio-only format.

Chapter titles are translated too (`--video-chapters`): by default (`auto`) just the
translation when the subtitles are just the translation, else combined as
`Translation (Source)`, which `combined` and `translation` ask for outright and `no` turns off.
They go into the output video when there is one, else into `clip.chapters.txt` next to the input
(FFMETADATA, for mpv's `--chapters-file` or `ffmpeg -i clip.mkv -i clip.chapters.txt
-map_chapters 1`). Titles with nothing to translate (`Chapter 3`) stay as they are. With
`--video-subs no`, nothing is transcribed, so that's only llama-server, for a few seconds.
The model sees the first lines said in each chapter as context (`--video-chapters-context N`,
3 by default, 0 = off; models with a system prompt only): from the transcript, or with
`--video-subs no` from subtitles already there, a file named like the video next to it
(`clip.srt`, `clip.jpn.ass`, …) or else a text track in it, the original language first.

`--video-subs-track` picks `translation`, `source`, `combined` (source above translation, styled
like the overlay) or, except for burning, `all`. By default files and embeds get all of them
and burning gets combined. Embedding into MP4/MOV/WebM drops the styling, since their subtitle
codecs can't carry it, so combined there is just the two lines stacked. Burning
re-encodes the video with the source's codec and pixel format, using VAAPI/NVENC when that works, at the lowest quality setting that still
measures as visually the same as the source (VMAF 95 over a few samples), and copies the audio
as-is. Videos under 540 lines are upscaled to 540 first so the subtitles stay legible.
Defaults are under `[video]` in `config.toml`.

Everything else (models, VAD timing, overlay look/position) is in
[`sublay/config.toml`](https://github.com/WillyJL/sublay/blob/HEAD/sublay/config.toml). Profiles in
[`sublay/profiles/`](https://github.com/WillyJL/sublay/tree/HEAD/sublay/profiles)
override just the parts that differ. A profile can build on another with a top-level
`extends = "NAME"`: it's merged over that profile (which can extend another in turn) the same
way, so tables merge and other values, lists included, replace.
`~/.config/sublay/config.toml` and `~/.config/sublay/profiles/` (under `$XDG_CONFIG_HOME` if
set) are merged over sublay's own the same way: a profile there with the name of one of sublay's
overrides it, and is what a profile extending that name gets, while new names add profiles.
`sublay -p NAME --fetch` downloads a profile's models ahead of time.

### Text in images

Text in an image is found and read on the CPU (PP-OCR via onnxruntime), translated by the same
llama-server as the subtitles, erased and drawn back in English. Furigana are erased with
their text, and text the OCR isn't sure about (most sound effects) is left alone.

```sh
sublay --image page.png               # show it translated in a window
sublay --image page.png -o out.png    # write the translated image instead
sublay --image -                      # read the image from stdin
sublay --image clip                   # the image on the clipboard
sublay --image region                 # drag over part of the screen; the result covers it
sublay --image page.png --image-inpaint lama  # erase with LaMa everywhere (auto, fill, lama)
```

With a live instance running, `--image` hands the image to it and returns at once, translated
with the profile loaded there (and refused if there is none, or while a `--video` job runs on
another profile); otherwise it starts llama-server itself, translates, and stops it
again. If another sublay holds the GPU (`--video`, or live mode loading a profile), it waits
for it, and goes to live mode as soon as that answers.
Bind these to keys in your desktop if you want shortcuts; sublay has no global keybinds.

While an image translates, the window (and the browser extension) shows how far it is:
identifying boxes, translating boxes, then inpainting, and the percentage of the whole done,
updated every `[image] progress_secs`. In the window, Space toggles the original, text can be
selected where it's drawn (the translation, the source on the original, and text left as it is
on both) by dragging, or double-clicking a word and dragging on by whole words, Ctrl+A selects
all and Ctrl+C copies, hovering a text shows it and its translation, the right-click menu
copies the selection or the image, toggles the original or saves it, and Esc or Q closes. Region mode takes a screenshot with spectacle, grim or gnome-screenshot
(`[image] capture` for something else) and places the window right over the selected area.

In live mode, the tray menu translates the clipboard image or a region too. Images translate
on a second llama-server slot, so subtitles keep going meanwhile, a little slower.

The first image downloads the OCR models and LaMa (for erasing text from busy backgrounds;
~200 MB, skipped with `[image] inpaint = "fill"`). Different languages have been tuned and tested;
the `rus` profile switches to a Cyrillic recognizer. OCR, erasing and drawing settings are under `[image]`.

### Browser extension

The extension, for [Firefox](https://addons.mozilla.org/firefox/addon/sublay/) (140 or later) and
[Chrome](https://chromewebstore.google.com/detail/sublay/ogphpjheplpojgcdligfilhjglddmdnj) and browsers based on it (123 or later): right-click an image → *Translate image* sends it to the
running live instance and swaps the translation into the page, at the same size. The menu
then toggles between *Show original image* and *Show translated image* (right-clicking its text
too); hovering the image shows the translated text. The text on it can be selected and copied
where it's drawn, as in the window. *Translate image in a window* instead has sublay open the image in
one of its result windows, translating there, like `--image`. It only works while live mode runs with a profile loaded; it's served on
`127.0.0.1:8738` (`[live] port`; its options take the same port and show whether
sublay answers). It needs access to all websites, to read images and put
their translations in the page; if that's refused or revoked, its options ask for it again.

To try changes to it, Firefox loads `extension/firefox/` zipped, since it doesn't follow the link
to the code shared between browsers in `extension/shared/`, while `zip` does:

```sh
(cd extension/firefox && zip -FSr ../../sublay.xpi .)
```

then `about:debugging` → This Firefox → Load Temporary Add-on… → `sublay.xpi`, until the browser
restarts. Chrome loads `extension/chrome/` as it is: `chrome://extensions` → Developer mode → Load
unpacked.

## License

sublay is licensed under the [GNU General Public License v3.0 or later](https://github.com/WillyJL/sublay/blob/HEAD/LICENSE).
The models it downloads aren't part of it and come with their own licenses, on each model's
page, linked by its `url` in the config.
