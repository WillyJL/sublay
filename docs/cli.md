# Command line

`sublay --help` lists every option. In it, the choices in brackets are what applies without
the option, from the config and the profile given with `-p`.

## Modes

| Mode | Purpose |
| --- | --- |
| `--live` (the default) | [live subtitles](live.md) in an overlay, and the tray |
| `--video MEDIA` | [subtitles for a video or audio file](video.md) |
| `--image SRC` | [translate the text in an image](image.md) |
| `--fetch [KEY ...]` | download models ahead of time |
| `--install-desktop`, `--autostart` | set up desktop integration |
| `--completion`, `--install-completions` | set up shell completion |

These options work in every mode:

- `-p NAME`: use a [profile](config.md#profiles).
- `--stt`, `--translator`: pick a model.
- `--stt-context`, `--stt-vocabulary`: steer the speech recognition.
- `--no-translate`, `--split`, `--debug`: as their names say.

## Model pre-loading

Models download when first needed. To download them ahead of time, for example before going
offline:

```sh
sublay --fetch               # what is selected by the config: VAD, STT, llama-server and translator, OCR, LaMa
sublay -p jpn --fetch        # same, as selected by a profile
sublay --fetch all           # every model known to the config
sublay -p jpn --fetch all    # same, including profile-specific models
sublay --fetch gemma lama    # only specific models
```

## Desktop integration

```sh
sublay --install-desktop      # add sublay to this user's application menu
sublay --uninstall-desktop
sublay --autostart yes        # start live mode daemon with this user's desktop
sublay --autostart no
```

`--install-desktop PATH` writes the entry somewhere else than `~/.local/share/applications`,
a file or a folder. The tray's *Show in application menu* and *Start on login* do the same.

When a package already put sublay in the application menu, `--install-desktop` refuses, so it
doesn't show twice, and the tray's toggle is greyed out.

## Shell completion

Completion offers options, their choices, the profiles, and the models of the profile given
with `-p`, read from the config as you type.

```sh
sublay --install-completions      # bash and fish, for this user
sublay --uninstall-completions
```

This writes the scripts where bash and fish find them without any setup. It warns when
bash-completion isn't installed, since bash needs it to load them.

zsh has no such folder. Save the output of `sublay --completion zsh` as a file named `_sublay`
in one of the folders in `$fpath`.

Packages should install the scripts system-wide instead, which needs no setup for any shell.
`--install-completions` then refuses, as the shells already have them:

```sh
sublay --completion bash > /usr/share/bash-completion/completions/sublay
sublay --completion zsh  > /usr/share/zsh/site-functions/_sublay
sublay --completion fish > /usr/share/fish/vendor_completions.d/sublay.fish
```
