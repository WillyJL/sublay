# Text in images

The text in an image is found and read on the CPU (PP-OCR through onnxruntime). It's translated
by the same llama-server as the subtitles, erased, and drawn back in English. Furigana are
erased along with their text. Text the OCR isn't sure about, like most sound effects, is left
alone.

```sh
sublay --image page.png               # show it translated in a window
sublay --image page.png -o out.png    # save the translated image instead
sublay --image -                      # read the image from stdin, such as a pipe
sublay --image clip                   # the image on the clipboard
sublay --image region                 # select part of the screen; result covers it
sublay --image page.png --image-inpaint lama # erase with LaMa everywhere (auto, fill, lama)
```

There are no global keybinds; bind these to keys in your desktop for shortcuts. In
[live mode](live.md), the tray menu has buttons to translate the clipboard image or a region
too. The [browser extension](extension.md) can translate images in web pages.

## Live mode

With live mode running, `--image` hands the image to it and returns at once. The image is
translated with the profile loaded there. It's refused if no profile is loaded, or while a
`--video` job runs on another profile. Images translate on a second llama-server slot, so
subtitles keep going meanwhile, a little slower.

Without live mode, `--image` starts llama-server itself, translates, and stops it again. If
another sublay holds the GPU (`--video`, or live mode loading a profile), it waits for it, and
hands the image to live mode as soon as that answers.

## Result window

While the image translates, the window shows how far it is: identifying boxes, translating
boxes, then inpainting, with the percentage done, updated every `[image] progress_secs`.

| Key or mouse | Action |
| --- | --- |
| Space | toggle the original |
| click and drag | select text where it's drawn |
| double-click a word, then drag | select by whole words |
| Ctrl+A, Ctrl+C | select all, copy |
| hover some text | show it and its translation |
| right-click | copy the selection or the image, toggle the original, or save it |
| Esc, Q | close |

The text that can be selected is the translation, the source on the original, and text left
as it is on both.

Region mode takes a screenshot with spectacle, grim or gnome-screenshot (or `[image] capture`
for something else), and places the window right over the selected area.

## Erasing and languages

`--image-inpaint` picks how text is erased:

- `auto` (default): LaMa only on busy backgrounds.
- `fill`: never LaMa.
- `lama`: LaMa everywhere.

The first image downloads the OCR models, and LaMa (about 200 MB) unless `[image] inpaint` is
`"fill"`.

Different languages have been tuned and tested. The `rus` profile switches to a Cyrillic
recognizer. The OCR, erasing and drawing settings are under `[image]` in the
[config](config.md).
