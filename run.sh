#!/bin/sh
cd "$(dirname "$0")"
export TRANSCRIBE_LIBRARY="$PWD/vendor/transcribe.cpp/build/src/libtranscribe.so"
export QT_QPA_PLATFORM=xcb
# Keep game-only Vulkan layers out of the inference processes.
export DISABLE_MANGOHUD=1 DISABLE_LSFGVK=1 DISABLE_LOW_LATENCY_LAYER=1
exec .venv/bin/python sublay.py "$@"
