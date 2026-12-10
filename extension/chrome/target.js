"use strict";
// In every frame from the start: the element last right-clicked, which the menu's click event
// doesn't tell. For content.js, injected only then, sharing these globals.
addEventListener("contextmenu", (ev) => {
  globalThis.sublayTarget = ev.composedPath()[0];
}, true);
