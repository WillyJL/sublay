"use strict";
// The right-clicked element, for shared/content.js. The menu's click event doesn't tell it, so this
// is in every frame from the start to remember it; in pages from before the extension was
// installed, it's the image showing src.
if (!globalThis.sublayTarget) {
  let last = null;
  addEventListener("contextmenu", (ev) => {
    last = ev.composedPath()[0];
  }, true);
  globalThis.sublayTarget = ({ src }) =>
    last || (src && [...document.images].find((img) => (img.currentSrc || img.src) === src));
}
