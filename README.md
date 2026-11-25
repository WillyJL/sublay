# sublay

Live subtitles + English translation of system audio, as a click-through overlay. Fully local.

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
./fetch_models.py          # selected models; `all` or model keys for others
```

## Usage

```sh
./run.sh                               # Ctrl+C to quit
./run.sh --stt whisper --translator vntl
./run.sh --file clip.mkv               # feed a media file instead of system audio
./run.sh --no-partial                  # only translate finished lines
./run.sh --debug                       # log partials, drops and join decisions
./run.sh -p ko                         # merge profiles/ko.toml over config.toml
```

Everything else (models, VAD timing, overlay look/position) is in `config.toml`. Profiles in
`profiles/` override just the parts that differ, see `profiles/example.toml`;
`./fetch_models.py -p NAME` fetches a profile's models.
