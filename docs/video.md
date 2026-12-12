# Subtitling videos

`--video` transcribes and translates a video or audio file as fast as the GPU allows, with no
overlay. After transcribing, every line is translated again, knowing the lines that follow it.

```sh
sublay -p jpn --video clip.mkv                # clip.eng.vtt, clip.mul.vtt, clip.jpn.vtt
sublay --video clip.mkv --video-subs-track translation --video-subs-format ass  # just clip.eng.ass
sublay --video clip.mkv -o out.mp4            # out.*.vtt and out.mp4
sublay --video clip.mkv --video-subs embed    # clip.subbed.mkv, all tracks added
sublay --video clip.mp4 --video-subs burn     # clip.burned.mp4, combined track drawn in
sublay --video clip.mkv --video-subs no       # just chapter titles in clip.chapters.txt
sublay --video clip.mkv --video-subs no -o clip.mp4  # just chapter titles in clip.mp4
sublay --video talk.mp3 -o talk.mp4           # talk.*.vtt, talk.mp4 from cover art
```

The defaults of all the options below are under `[video]` in the [config](config.md).

## Outputs

`--video-subs` picks what happens to the subtitles:

| `--video-subs` | Output | Without `-o` |
| --- | --- | --- |
| `file` (default) | subtitle files (`--video-subs-format`: `vtt`, `srt` or `ass`) | no video |
| `embed` | a copy with subtitle tracks added | `clip.subbed.mkv` |
| `burn` | the video re-encoded with the subtitles drawn in | `clip.burned.mkv` |
| `no` | nothing transcribed; only chapter titles are translated | no video |

`-o` is always the output video, whatever `--video-subs` is. Subtitle files are then named
after it.

`--video-subs-track` picks which subtitles:

- `translation`
- `source`
- `combined`: the source above the translation, styled like the overlay
- `all`: every one of them; can't be used for burning

By default, files and embeds get all of them, and burning gets combined.

## Containers

The output's container is the one `-o`'s extension names. Streams are copied as they are,
with these exceptions:

- Subtitle tracks that MP4, MOV and WebM can't hold are made plain, or dropped when they're
  images, like PGS.
- Attachments are dropped outside Matroska.
- Audio is re-encoded when the container can't hold it: to AAC, or Opus for WebM.
- Video is never re-encoded for a container, so WebM needs VP8, VP9 or AV1.

Embedding into MP4, MOV or WebM loses the styling, since their subtitle codecs can't carry it.
Combined subtitles for these containers are just the two lines stacked.

## Burning

Burning re-encodes the video with the source's codec and pixel format, with VAAPI or NVENC
when that works. It uses the lowest quality setting that still measures the same visual quality
as the source (VMAF 95 over a few samples). The audio is copied as it is. Videos under 540
lines are upscaled to 540 first, so the subtitles stay legible.

## Audio files

MP3, M4A, FLAC, WAV and others work the same way. When a video is written, its picture is the
cover art (scaled to 540-1080 lines), or black at 1080p without one, at 10 frames a second.
Without `-o`, `embed` writes `talk.subbed.mkv` and `burn` writes `talk.burned.mp4`. `-o` can't
be an audio-only format.

## Chapters

Chapter titles are translated too. `--video-chapters` picks how:

- `auto` (default): just the translation when the subtitles are just the translation, else
  combined.
- `translation`: just the translation.
- `combined`: `Translation (Source)`.
- `no`: left alone.

They go into the output video when there is one. Otherwise they go into `clip.chapters.txt`
next to the input, as FFMETADATA, for mpv's `--chapters-file` or
`ffmpeg -i clip.mkv -i clip.chapters.txt -map_chapters 1`. Titles with nothing to translate,
like `Chapter 3`, stay as they are.

The model sees the first lines said in each chapter as context: 3 by default, set with
`--video-chapters-context N` (0 turns it off; it only works with models that have a system
prompt). They come from the transcript. With `--video-subs no`, nothing is transcribed, so only
llama-server runs, for a few seconds. The lines then come from subtitles already there: a file
named like the video next to it (`clip.srt`, `clip.jpn.ass`, ...), or else a text track in it,
the original language first.

## Live mode

`--video` hands its job to a running [live mode](live.md) instead of loading the models a
second time. The command prints the job's log as it goes, and Ctrl+C cancels the job.

- Live mode queues the job, and loads the profile and models it asks for.
- If the profile picked in the tray is the same the job's, listening and images go on alongside
  it, on the same models. Otherwise listening is paused meanwhile, and images are refused.
- Jobs for the models already loaded go first, as long as no job for other models was waiting
  before them.
- After the last job, live mode keeps those models, and listening as it was, for a while
  (`[live] grace_secs`) in case more jobs come. Then it goes back to the previous state (what
  you had loaded, or unloaded).
