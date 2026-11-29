# sublay

Live subtitles + English translation of system audio, as a click-through overlay, or offline
for media files. Fully local.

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
./sublay.py                            # live overlay (same as --live); Ctrl+C to quit
./sublay.py -p ja --translator vntl
./sublay.py --live-file clip.mkv       # feed a media file instead of system audio
./sublay.py --split                    # left and right channels as separate speakers
./sublay.py --live-no-partial          # only translate finished lines
./sublay.py --debug                    # log partials, drops and join decisions
./sublay.py -p ja                      # merge profiles/ja.toml over config.toml (ja, ru, zh)
./profiles/ja.toml --subs clip.mkv     # same as ./sublay.py -p ja --subs clip.mkv
```

### Subtitling files

These run as fast as the GPU allows, with no overlay. After transcribing, every line is
retranslated knowing the lines that follow it.

```sh
./sublay.py --subs clip.mkv                         # clip.eng.vtt, clip.mul.vtt, clip.jpn.vtt
./sublay.py --subs clip.mkv --subs-track translation --subs-format ass  # just clip.eng.ass
./sublay.py --subs clip.mkv -o out.srt              # out.eng.srt, out.mul.srt, out.jpn.srt
./sublay.py --subs clip.mkv --subs-mode embed       # clip.subbed.mkv, all tracks added
./sublay.py --subs clip.mp4 --subs-mode burn        # clip.burned.mp4 with the combined track
```

`--subs-track` picks `translation`, `source`, `combined` (source above translation, styled
like the overlay) or, except for burning, `all`. By default files and embeds get all of them
and burning gets combined. Embedding into MP4/MOV/WebM drops the styling, since their subtitle
codecs can't carry it, so combined there is just the two lines stacked. Burning
re-encodes the video with the source's codec and pixel format, using VAAPI/NVENC when that works, at the lowest quality setting that still
measures as visually the same as the source (VMAF 95 over a few samples), and copies the audio
as-is. Videos under 540 lines are upscaled to 540 first so the subtitles stay legible.
Defaults are under `[subtitles]` in `config.toml`.

Everything else (models, VAD timing, overlay look/position) is in `config.toml`. Profiles in
`profiles/` override just the parts that differ;
`./sublay.py -p NAME --fetch` fetches a profile's models.
