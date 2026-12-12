# Live mode

Live subtitles and English translation of the system audio, in a click-through overlay:

parec (default sink monitor) → Silero VAD → transcribe.cpp (Vulkan) → llama-server (Vulkan) →
PyQt6 overlay (XWayland)

```sh
sublay                             # live mode, same as --live, nothing loaded yet
sublay -p jpn                      # load the jpn profile and listen right away
sublay -p jpn --translator vntl    # with another translator
sublay --live-file clip.mkv        # a media file instead of the system audio
sublay --split                     # left and right channels as separate speakers
sublay --live-no-partial           # only translate finished lines
sublay --debug                     # log partials, drops and join decisions
```

## Background daemon

Live mode is made to run all the time; start it with your session (`sublay --autostart yes`).
Plain `sublay` loads nothing: no models, no llama-server, no audio capture. It's just a tray
icon, and the local server for [`--image`](image.md), the [browser extension](extension.md) and
[`--video`](video.md#with-live-mode-running).

Pick what to load from the tray's *Profile* menu: *Default* (the config alone), one of the
[profiles](config.md#profiles), or *Disable* to unload again. A profile picked there loads
with listening paused, until you click the icon. Using `-p` or any model option on the command
line loads that setup at startup, listening right away.

## Tray icon

| Icon | Meaning |
| --- | --- |
| grey | nothing loaded |
| pulsing | loading or unloading, in the colour it's changing to |
| yellow | loaded and listening |
| dimmed, with a pause icon | loaded but not listening |
| blue | `--video` jobs running |

Left-clicking it pauses or resumes listening. With nothing loaded, clicking it loads the last
profile picked, without listening yet. That profile is remembered in `~/.local/state/sublay/state.toml`.

## Tray menu

- *Translate clipboard image*, *Translate region...*: like [`--image`](image.md).
- *Active*: unchecking it unloads the profile, checking it loads the last one, like clicking the
  icon.
- *Pause listening*: stops capturing audio entirely but keeps the profile loaded.
- *Reset listening*: starts over as if just launched, forgetting the line being heard, the VAD's
  state and the translation context.

*Options* last until sublay quits, and stay when switching profiles. They win over the config
and the command line:

- *Audio source*
- *Overlay screen*, *Overlay alignment*
- *Split channels* (like `--split`)
- *Translate*, *Translate in-progress lines*

*Settings* are saved:

- *Edit config...* opens `~/.config/sublay/config.toml`, creating it if missing; see
  [config](config.md).
- *Manage models...* lists the downloaded models by what they're for, with their size and the
  profiles using them. You can delete them (they download again when next needed) or open their
  folder.
- *Open profiles folder* and *Open log folder* do as stated.
- *Show in application menu* (`--install-desktop`) and *Start on login* (`--autostart`) turn
  those entries on and off.
