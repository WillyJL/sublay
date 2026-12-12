# Browser extension

The extension translates images in web pages with a running sublay. Get it for
[Firefox](https://addons.mozilla.org/firefox/addon/sublay/) (140 or later), or for
[Chrome](https://chromewebstore.google.com/detail/sublay/ogphpjheplpojgcdligfilhjglddmdnj)
and browsers based on it (123 or later).

## Usage

Right-click an image:

- *Translate image* sends it to [live mode](live.md) and swaps the translation into the page,
  at the same size. Then the menu switches between *Show original image* and *Show translated
  image*, also when right-clicking the text drawn on it.
- *Translate image in a window* has sublay open the image in a result window of its own,
  translating there, like [`--image`](image.md#the-window).

Hovering a translated image shows its text. That text can be selected and copied where it's
drawn, as in the window. Progress shows over the image while it translates.

## Setup

It only works while live mode runs with a profile loaded. sublay serves it on `127.0.0.1:8738`
(`[live] port`). The extension's options take the same port, and show whether sublay answers.

It needs access to all websites, to read images and put their translations in the page. If
that's refused or revoked, its options page asks for it again.

Images only go to sublay on your own computer; the extension sends nothing anywhere else.
