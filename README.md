<p align="center">
  <img src="https://raw.githubusercontent.com/WillyJL/sublay/HEAD/sublay/icons/sublay.png" width="128" alt="">
</p>

<h1 align="center">sublay</h1>

<p align="center">
  Fully local subtitles and translation of live system audio and offline videos,<br>
  and text recognition, translation and replacement in images and screenshots.
</p>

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
  models, and `[translate.server] url` can leave the translation to another machine (see [config](https://github.com/WillyJL/sublay/blob/HEAD/docs/config.md#translation-server)).
- PulseAudio, or PipeWire with its PulseAudio server (`parec`, `pactl`), for live subtitles of
  the system audio.
- FFmpeg (`ffmpeg`, `ffprobe`), for `--video` and `--live-file`.
- spectacle, grim or gnome-screenshot (or `[image] capture`), for `--image region`, and on Wayland
  wl-clipboard, for images on the clipboard.
- For the browser extension, Firefox 140 or Chrome 123, or later.

## Setup

```sh
uv tool install sublay        # or pipx install sublay
sublay --install-desktop      # optional: add it to the application menu
sublay --autostart yes        # optional: start live mode with the desktop session
sublay --install-completions  # optional: Tab completion in bash and fish
```

Nothing is compiled. Models download the first time they're needed. More in
[command line](https://github.com/WillyJL/sublay/blob/HEAD/docs/cli.md) and [config and profiles](https://github.com/WillyJL/sublay/blob/HEAD/docs/config.md).
To work on sublay itself, see [development](https://github.com/WillyJL/sublay/blob/HEAD/docs/development.md).

## Usage

### Live mode

Subtitles and English translation of whatever plays on your computer, in a click-through
overlay. It waits in the tray until you pick a profile to load, ready for images and videos
too.

```sh
sublay                   # start in the tray, nothing loaded yet
sublay -p jpn            # load the jpn profile and start listening
sublay --live-file x.mkv # a media file instead of the system audio
```

More in [live mode](https://github.com/WillyJL/sublay/blob/HEAD/docs/live.md).

### Videos

Subtitle files, embedded tracks or burned-in subtitles for video and audio files, as fast as
the GPU goes, with chapter titles translated too.

```sh
sublay --video clip.mkv                     # clip.eng.vtt, clip.mul.vtt, clip.jpn.vtt
sublay --video clip.mkv --video-subs embed  # clip.subbed.mkv, with the subtitle tracks
sublay --video clip.mp4 --video-subs burn   # clip.burned.mp4, with the subtitles drawn in
```

More in [subtitling videos](https://github.com/WillyJL/sublay/blob/HEAD/docs/video.md).

### Images

The text in an image is read, translated, erased and drawn back in English. The result opens
in a window where you can select and copy the text.

```sh
sublay --image page.png             # show it translated in a window
sublay --image region               # drag over part of the screen; the result covers it
sublay --image clip -o out.png      # the clipboard's image, written to a file
```

More in [text in images](https://github.com/WillyJL/sublay/blob/HEAD/docs/image.md).

### Browser extension

Right-click an image in a web page, and its translation replaces it in the page. For
[Firefox](https://addons.mozilla.org/firefox/addon/sublay/) and
[Chrome](https://chromewebstore.google.com/detail/sublay/ogphpjheplpojgcdligfilhjglddmdnj),
with live mode running.

More in [browser extension](https://github.com/WillyJL/sublay/blob/HEAD/docs/extension.md).

## License

sublay is licensed under the [GNU General Public License v3.0 or later](https://github.com/WillyJL/sublay/blob/HEAD/LICENSE).
The models it downloads aren't part of it and come with their own licenses, on each model's
page, linked by its `url` in the config.
