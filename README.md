# sublay

Live subtitles + English translation of system audio, as a click-through overlay, or offline
for media files; and translation of the text in images, from the screen, clipboard or browser.
Fully local.

parec (default sink monitor) → Silero VAD → transcribe.cpp (Vulkan) → llama-server (Vulkan) → PyQt6 overlay (XWayland)

## Setup

Everything lives in this directory (`vendor/`, `models/`, `.venv/`).

Needs `vulkan-headers`, `spirv-headers`, `glslc`, cmake, ninja.

```sh
git clone --depth 1 https://github.com/handy-computer/transcribe.cpp vendor/transcribe.cpp
cmake -S vendor/transcribe.cpp -B vendor/transcribe.cpp/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DTRANSCRIBE_VULKAN=ON -DTRANSCRIBE_BUILD_SHARED=ON -DTRANSCRIBE_BUILD_TESTS=OFF -DTRANSCRIBE_USE_SYSTEM_BLAS=OFF
cmake --build vendor/transcribe.cpp/build
git clone --depth 1 https://github.com/ggml-org/llama.cpp vendor/llama.cpp
cmake -S vendor/llama.cpp -B vendor/llama.cpp/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DGGML_VULKAN=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF
cmake --build vendor/llama.cpp/build --target llama-server

uv sync --python /usr/bin/python3.12
./sublay.py --fetch        # selected models; `all` or model keys for others
```

## Usage

```sh
./sublay.py                            # live mode (same as --live), nothing loaded yet; Ctrl+C to quit
./sublay.py -p jpn                     # live mode with profiles/jpn.toml merged over config.toml
./sublay.py -p jpn --translator vntl
./sublay.py --live-file clip.mkv       # feed a media file instead of system audio
./sublay.py --split                    # left and right channels as separate speakers
./sublay.py --live-no-partial          # only translate finished lines
./sublay.py --debug                    # log partials, drops and join decisions
./profiles/jpn.toml --video clip.mkv   # same as ./sublay.py -p jpn --video clip.mkv
```

### Live mode

Live mode is made to run in the background all the time (start it with your session). Plain
`./sublay.py` loads nothing: no models, no llama-server, no audio capture, just a tray icon
and the local server for images, the browser extension and `--video`. Pick what to load from
the tray's *Profile* menu: *Default* (`config.toml` alone), one of `profiles/`, or *Disable*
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
being heard, the VAD's state and the translation context are forgotten) and *Split channels*
(like `--split`; kept when switching profiles).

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
./sublay.py --video clip.mkv                       # clip.eng.vtt, clip.mul.vtt, clip.jpn.vtt
./sublay.py --video clip.mkv --video-subs-track translation --video-subs-format ass  # just clip.eng.ass
./sublay.py --video clip.mkv -o out.mp4            # out.eng.vtt, out.mul.vtt, out.jpn.vtt and out.mp4
./sublay.py --video clip.mkv --video-subs embed    # clip.subbed.mkv, all tracks added
./sublay.py --video clip.mp4 --video-subs burn     # clip.burned.mp4 with the combined track
./sublay.py --video clip.mkv --video-subs no -o clip.mp4  # no subtitles, just clip.mp4
./sublay.py --video clip.mkv --video-subs no       # just the chapter titles, in clip.chapters.txt
./sublay.py --video talk.mp3 -o talk.mp4           # talk.*.vtt and talk.mp4, the cover art as picture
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

Everything else (models, VAD timing, overlay look/position) is in `config.toml`. Profiles in
`profiles/` override just the parts that differ. A profile can build on another with a top-level
`extends = "NAME"`: it's merged over that profile (which can extend another in turn) the same
way, so tables merge and other values, lists included, replace.
`~/.config/sublay/config.toml` and `~/.config/sublay/profiles/` (under `$XDG_CONFIG_HOME` if
set) are merged over the repo's the same way: a profile there with the name of one in the repo
overrides it, and is what a profile extending that name gets, while new names add profiles.
`./sublay.py -p NAME --fetch` fetches a profile's models.

### Text in images

Text in an image is found and read on the CPU (PP-OCR via onnxruntime), translated by the same
llama-server as the subtitles, erased and drawn back in English. Furigana are erased with
their text, and text the OCR isn't sure about (most sound effects) is left alone.

```sh
./sublay.py --image page.png               # show it translated in a window
./sublay.py --image page.png -o out.png    # write the translated image instead
./sublay.py --image -                      # read the image from stdin
./sublay.py --image clip                   # the image on the clipboard
./sublay.py --image region                 # drag over part of the screen; the result covers it
./sublay.py --image page.png --image-inpaint lama  # erase with LaMa everywhere (auto, fill, lama)
```

With a live instance running, `--image` hands the image to it and returns at once, translated
with the profile loaded there (and refused if there is none, or while a `--video` job runs on
another profile); otherwise it starts llama-server itself, translates, and stops it
again. If another sublay holds the GPU (`--video`, or live mode loading a profile), it waits
for it, and goes to live mode as soon as that answers.
Bind these to keys in your desktop if you want shortcuts; sublay has no global keybinds.

While an image translates, the window (and the browser extension) shows how far it is:
identifying boxes, translating boxes, then inpainting, and the percentage of the whole done,
updated every `[image] progress_secs`. In the window, click or Space toggles the original, hovering a text
shows it and its translation, the right-click menu copies the image or text or saves it, and
Esc or Q closes. Region mode takes a screenshot with spectacle, grim or gnome-screenshot
(`[image] capture` for something else) and places the window right over the selected area.

In live mode, the tray menu translates the clipboard image or a region too. Images translate
on a second llama-server slot, so subtitles keep going meanwhile, a little slower.

`--fetch` gets the OCR models and LaMa (for erasing text from busy backgrounds; ~200 MB,
skipped with `[image] inpaint = "fill"`). Only Japanese is tuned and tested; the `rus` profile
switches to a Cyrillic recognizer. OCR, erasing and drawing settings are under `[image]`.

### Browser extension

`extension/` is a Firefox add-on: right-click an image → *Translate image* sends it to the
running live instance and swaps the translation into the page, at the same size. The menu
then toggles between *Show original image* and *Show translated image*; hovering the image
shows the translated text. *Translate image in a window* instead has sublay open the image in
one of its result windows, translating there, like `--image`. It only works while live mode runs with a profile loaded; it's served on
`127.0.0.1:8738` (`[live] port`; the add-on's preferences take the same port and show whether
sublay answers).

The add-on isn't signed. To try it until the browser restarts, open `about:debugging` → This
Firefox → Load Temporary Add-on… and pick `extension/manifest.json`. To keep it installed, set
`xpinstall.signatures.required` to `false` in `about:config` (Developer Edition and
Nightly allow this; release Firefox doesn't) and install `sublay.xpi` from `about:addons` → ⚙ →
Install Add-on From File… After changing `extension/`, rebuild it with

```sh
(cd extension && zip -r ../sublay.xpi .)
```
