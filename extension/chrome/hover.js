"use strict";
// Tells background.js the state of the image under the mouse, for the menus. After
// shared/content.js, so its messages were handled there first.
if (!globalThis.sublayHover) {
  globalThis.sublayHover = true;

  const hovered = () => [...document.querySelectorAll(":hover")].at(-1);
  let reported = "none";
  const report = (el) => {
    const state = globalThis.sublayState(el);
    if (state === reported) return;
    reported = state;
    // Throws, rather than rejecting, once the extension was reloaded or removed.
    try {
      chrome.runtime.sendMessage({ type: "hover", state }).catch(() => {});
    } catch {}
  };

  addEventListener("pointerover", (ev) => report(ev.composedPath()[0]), true);
  document.documentElement.addEventListener("pointerleave", () => report(null));
  addEventListener("pagehide", () => report(null));
  document.addEventListener("visibilitychange", () => report(document.hidden ? null : hovered()));
  chrome.runtime.onMessage.addListener(() => {
    report(hovered());
  });
}
