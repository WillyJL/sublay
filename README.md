<p align="center">
  <img src="https://raw.githubusercontent.com/WillyJL/sublay/HEAD/sublay/icons/sublay.png" width="128" alt="">
</p>

<h1 align="center">sublay</h1>

<p align="center">
  Fully local subtitles and translation of live system audio and offline videos,
  and text recognition, translation and replacement in images and screenshots.
</p>

> [!NOTE] 
> Yes, this app was made almost entirely by AI. I don't believe it to be entirely AI slop: it works,
> the engineering decisions behind it make sense, and to my knowledge there is no equivalent program.
>
> I chose to let AI do most of the work as this field is foreign to me, and I don't care enough
> about this functionality to spend a year working on it, but I did care enough about it to have
> an AI do it and perfect it with me as I wanted.
>
> If it means anything to you: I run this on my own PC daily in background, and it works way better
> than I'd have imagined.

## Requirements

- Linux: X11 or Wayland (through XWayland)
- Python: 3.12 or later, and `uv` or `pipx` to install sublay
- GPU: Vulkan-capable with 16 GB of VRAM<sup><a href="#fn1" id="ref1">1</a></sup>
- Optionals:
  - Subtitle system audio: PulseAudio, or PipeWire with PulseAudio compatibility (`parec`, `pactl`)
  - Subtitle video files: FFmpeg (`ffmpeg`, `ffprobe`)
  - Translate a screen region: `spectacle`, `grim` or `gnome-screenshot`
  - Browser extension: Firefox 140+ or Chrome 123+

<sup id="fn1">1. The default models take about 11 GB, so 12 GB of VRAM is a bit tight; profiles can
  pick smaller models, and `[translate.server] url` can leave the translation to another machine
  (see [config](https://github.com/WillyJL/sublay/blob/HEAD/docs/config.md#translation-server)).</sup>

## Setup

```sh
uv tool install sublay          # or pipx install sublay
sublay --install-desktop        # optional: add it to the application menu
sublay --autostart yes          # optional: start live mode with the desktop
sublay --install-completions    # optional: tab completion in bash and fish
```

On Arch Linux, install the [AUR package](https://aur.archlinux.org/packages/sublay) instead, for
example with `yay -S sublay`, which comes with the application menu entry and completions.

Nothing is compiled. Models download the first time they're needed. More in
[command line](https://github.com/WillyJL/sublay/blob/HEAD/docs/cli.md) and [config and profiles](https://github.com/WillyJL/sublay/blob/HEAD/docs/config.md).
To work on sublay itself, see [development](https://github.com/WillyJL/sublay/blob/HEAD/docs/development.md).

## Usage

### Live mode

Subtitles and English translation of whatever plays on your computer, in a click-through
overlay. It waits in the tray until you pick a profile to load, ready for images and videos
too.

```sh
sublay                      # start in the tray as a daemon, nothing loaded yet
sublay -p jpn               # load the jpn profile and start listening
sublay --live-file v.mkv    # a media file instead of the system audio
```

![German narration subtitled live by sublay, with the original and English lines over the desktop.](https://raw.githubusercontent.com/WillyJL/sublay/9a2fc99ed7d949709242d8b3f9b94a011aa4fad0/.github/assets/screenshot-live.png) \
<sub>Audio: <a href="https://commons.wikimedia.org/wiki/File:Die_Weltkarte_von_Mercator.webm">"Die Weltkarte von Mercator"</a> by ZDF/Terra X and others (credits on Wikimedia Commons), <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>, transcribed and translated by sublay.</sub>

More in [live mode](https://github.com/WillyJL/sublay/blob/HEAD/docs/live.md).

### Videos

Subtitle files, embedded tracks or burned-in subtitles for video and audio files, as fast as
the GPU goes, with chapter titles translated too.

```sh
sublay -p jpn --video v.mkv                # v.eng.vtt, v.mul.vtt, v.jpn.vtt
sublay --video v.mkv --video-subs embed    # v.subbed.mkv, with subtitle tracks
sublay --video v.mp4 --video-subs burn     # v.burned.mp4, with subtitles drawn in
```

![A Spanish-language space station tour with the original and English subtitles burned in by sublay.](https://raw.githubusercontent.com/WillyJL/sublay/9a2fc99ed7d949709242d8b3f9b94a011aa4fad0/.github/assets/screenshot-video.gif) \
<sub>Video: <a href="https://www.youtube.com/watch?v=0JU4z-iLmGQ">"Un tour de la Estación Espacial Internacional con Frank Rubio"</a> by NASA, public domain, subtitled by sublay.</sub>

More in [subtitling videos](https://github.com/WillyJL/sublay/blob/HEAD/docs/video.md).

### Images

The text in an image is read, translated, erased and drawn back in English. The result opens
in a window where you can select and copy the text.

```sh
sublay --image img.png            # show it translated in a window
sublay --image region             # select part of the screen; result covers it
sublay --image clip -o out.png    # the clipboard's image, saved to a file
```

![A Chinese Wikipedia homepage section translated in an overlay window by sublay.](https://raw.githubusercontent.com/WillyJL/sublay/8a49ad2e70dc08dbcde0b50503326afb4814543c/.github/assets/screenshot-region.gif) \
<sub>Text: Excerpt of <a href="https://zh.wikipedia.org/wiki/波森号战列舰">波森号战列舰</a> on Chinese Wikipedia homepage, by Wikipedia contributors, <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a>, translated by sublay. License: CC BY-SA 4.0.</sub>

More in [text in images](https://github.com/WillyJL/sublay/blob/HEAD/docs/image.md).

### Browser extension

Right-click an image in a web page, and its translation replaces it in the page. For
[Firefox](https://addons.mozilla.org/firefox/addon/sublay/) and
[Chrome](https://chromewebstore.google.com/detail/sublay/ogphpjheplpojgcdligfilhjglddmdnj),
with live mode running.

![A Japanese sign translated in place by sublay.](https://raw.githubusercontent.com/WillyJL/sublay/f23e3fbbde2b4dd0d81b451dff961bade8df40ca/.github/assets/screenshot-chrome-1.png) \
<sub>Photo: <a href="https://commons.wikimedia.org/wiki/File:Akabane_(14180424893).jpg">"Akabane"</a> on Wikimedia Commons, by Guilhem Vellut, <a href="https://creativecommons.org/licenses/by/2.0/">CC BY 2.0</a>, translated by sublay. License: CC BY 2.0.</sub>

More in [browser extension](https://github.com/WillyJL/sublay/blob/HEAD/docs/extension.md).

## License

sublay is licensed under the [GNU General Public License v3.0 (GPLv3) or later](https://github.com/WillyJL/sublay/blob/HEAD/LICENSE).
The models it downloads aren't part of it and come with their own licenses, on each model's
page, linked by its `url` in the config.
