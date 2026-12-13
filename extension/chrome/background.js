"use strict";
importScripts("shared/background.js");

platform.scripts = ["target.js", "shared/content.js", "hover.js"];

// Chrome has no event for a menu about to show, and changing it on right click is too late, so
// hover.js tells what the mouse is over beforehand.
function setMenus(state) {
  chrome.contextMenus.update(MENU, { title: TITLES[state], enabled: state !== "busy" });
  chrome.contextMenus.update(WINDOW, { visible: state === "none" });
  chrome.contextMenus.update(MENU_TEXT, { title: TITLES[state], visible: state !== "none" });
}

chrome.runtime.onStartup.addListener(() => setMenus("none"));
chrome.runtime.onMessage.addListener((msg) => {
  if (msg.type === "hover") setMenus(msg.state);
});

// Many sites only serve their images with their pages as the Referer, which fetch() can't set from
// here: adds a rule that does, for our requests to src's host. Returns a function removing it.
platform.prepareFetch = async (src, info) => {
  const page = [info.frameUrl, info.pageUrl].find((u) => /^https?:/.test(u));
  if (!page || !/^https?:/.test(src)) return async () => {};
  const id = 1 + Math.floor(Math.random() * 0x7ffffffe);
  try {
    await chrome.declarativeNetRequest.updateSessionRules({
      addRules: [{
        id,
        action: {
          type: "modifyHeaders",
          requestHeaders: [{ header: "referer", operation: "set", value: `${new URL(page).origin}/` }],
        },
        condition: {
          initiatorDomains: [chrome.runtime.id],
          requestDomains: [new URL(src).hostname],
          requestMethods: ["get"],
          resourceTypes: ["xmlhttprequest"],
        },
      }],
    });
    return () => chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [id] });
  } catch (e) {
    console.warn("sublay: can't set the Referer:", e);
    return async () => {};
  }
};
