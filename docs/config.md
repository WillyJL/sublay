# Config and profiles

Everything sublay does is set in TOML: models, VAD timing, the overlay's look and position,
video and image settings. sublay's own [`config.toml`](../sublay/config.toml) has every setting,
with comments, and its [profiles](../sublay/profiles) change just what differs for a language.

## Files

| File | Content |
| --- | --- |
| `sublay/config.toml` | sublay's defaults |
| `~/.config/sublay/config.toml` | your config, merged over the defaults |
| `sublay/profiles/NAME.toml` | sublay's profiles |
| `~/.config/sublay/profiles/NAME.toml` | your profiles, merged over sublay's profile of the same name, or a new one |

`~/.config` is `$XDG_CONFIG_HOME` if set. The tray's *Edit config...* opens your `config.toml`,
creating it if it's missing.

## Config priority

From weakest to strongest:

1. sublay's `config.toml`
2. your `config.toml`
3. the profile (`-p NAME`, or picked in the tray), each of its files merged as above
4. the command line's options (`--translator`, `--split`, ...)
5. the tray's *Options*, until sublay quits

So a profile overrides your `config.toml` where both set something. To change a setting for
one profile only, put it in your file for that profile.

## Config merging

Tables merge key by key; everything else, lists included, replaces what was there. Your files
only need what you change:

```toml
# ~/.config/sublay/config.toml
[overlay]
translation_size = 30

[translate]
model = "hymt"
```

A profile can build on another with a top-level `extends`. It's merged over that profile the
same way, which can extend another in turn:

```toml
# ~/.config/sublay/profiles/anime.toml
extends = "jpn"

[stt]
context = "An anime episode."
```

Extending the name of one of sublay's profiles gets it with your file for that name merged
in, if you have one.

## Profiles

| Profile | Purpose |
| --- | --- |
| `jpn` | Japanese: translation models made for it, and filters for laughter and the STT's usual hallucinations |
| `rus` | Russian: GigaAM speech recognition, and a Cyrillic text recognizer for images |
| `zho` | Chinese: Fun-ASR as another speech recognizer, and filters for laughter and fillers |

Without a profile (*Default* in the tray), the config alone is used.

## Models

Each model has a `url` in the config, and is downloaded from it the first time something
needs it, into `~/.local/share/sublay/models` (`$XDG_DATA_HOME` if set). Progress shows in the
console and the tray icon's tooltip, and interrupted downloads resume. The tray's *Manage models...* lists the downloaded ones with their size and the profiles
using them, to delete them or open their folder; [`--fetch`](cli.md#downloading-ahead)
downloads them ahead of time.

The models aren't part of sublay and come with their own licenses, on the page each `url`
points to.

## Translation server

By default sublay downloads and runs llama-server, upstream's prebuilt Vulkan build of a pinned
llama.cpp release. Under `[translate.server]`:

- `binary` runs a llama-server of your own instead: CUDA, ROCm, a newer build.
- `url` uses one already running elsewhere, such as a GPU server on LAN, with `api_key` if it
  was started with `--api-key`. sublay then starts no llama-server and downloads no translator
  model. That server must serve the model `translate.model` describes; sublay still
  uses its prompts and sampling settings.

## Other files

- `~/.local/state/sublay/` (`$XDG_STATE_HOME` if set): `state.toml`, with the profile last picked in
  the tray, and `llama-server.log`.
- `~/.local/share/sublay/` (`$XDG_DATA_HOME` if set): the models and llama.cpp binaries.
