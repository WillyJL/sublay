"use strict";
// After shared/background.js, see manifest.json.

platform.scripts = ["target.js", "shared/content.js"];

let shown = 0;

browser.menus.onShown.addListener(async (info, tab) => {
  if (!tab || info.targetElementId === undefined) return;
  const id = ++shown;
  let state = "none";
  try {
    // Only answers in frames where an image was translated before (the script is injected then).
    state = (await sender(info, tab)({ type: "state", ...clicked(info) })) || "none";
  } catch {}
  if (id !== shown || state === "none") return;
  if (info.contexts.includes("image")) {
    await browser.menus.update(MENU, { title: TITLES[state], enabled: state !== "busy" });
    await browser.menus.update(WINDOW, { visible: false });
  } else {
    await browser.menus.update(MENU_TEXT, { title: TITLES[state], visible: true });
  }
  browser.menus.refresh();
});

browser.menus.onHidden.addListener(() => {
  shown++;
  browser.menus.update(MENU, { title: TITLES.none, enabled: true });
  browser.menus.update(WINDOW, { visible: true });
  browser.menus.update(MENU_TEXT, { visible: false });
});
