"use strict";
// A service worker: Chrome stops it after 30 s without extension API calls or events, and a
// response still streaming in isn't one, so keepingAlive() makes calls while a translation can take
// longer. Everything lasting is in the pages' content scripts and the menus, which outlive it.

const DEFAULT_PORT = 8738;
const MENU = "sublay";
// The same over the text laid on a translated image, which isn't the image to the browser.
const MENU_TEXT = "sublay-text";
const WINDOW = "sublay-window";
const TITLES = {
  none: "Translate image",
  busy: "Translating image…",
  translated: "Show original image",
  original: "Show translated image",
};

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.contextMenus.removeAll();
  chrome.contextMenus.create({ id: MENU, title: TITLES.none, contexts: ["image"] });
  chrome.contextMenus.create({ id: WINDOW, title: "Translate image in a window", contexts: ["image"] });
  chrome.contextMenus.create({ id: MENU_TEXT, title: TITLES.translated, contexts: ["page", "selection"], visible: false });
});

// Chrome has no event for a menu about to show, and changing it on right click is too late, so
// content scripts tell what the mouse is over beforehand.
function setMenus(state) {
  chrome.contextMenus.update(MENU, { title: TITLES[state], enabled: state !== "busy" });
  chrome.contextMenus.update(MENU_TEXT, { title: TITLES[state], visible: state !== "none" });
}

chrome.runtime.onStartup.addListener(() => setMenus("none"));
chrome.runtime.onMessage.addListener((msg) => {
  if (msg.type === "hover") setMenus(msg.state);
});

// Host permissions can be refused or revoked in about:addons; the options page asks for them.
const ALL_URLS = { origins: ["<all_urls>"] };

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (!tab) return;
  if (!(await chrome.permissions.contains(ALL_URLS))) {
    await chrome.runtime.openOptionsPage();
    return;
  }
  if (info.menuItemId === MENU || info.menuItemId === MENU_TEXT) await keepingAlive(() => translateInPage(info, tab));
  else if (info.menuItemId === WINDOW) await keepingAlive(() => translateInWindow(info, tab));
});

async function keepingAlive(work) {
  const timer = setInterval(() => chrome.runtime.getPlatformInfo(), 10000);
  try {
    return await work();
  } finally {
    clearInterval(timer);
  }
}

const inject = async (info, tab) => {
  const target = { tabId: tab.id, frameIds: [info.frameId] };
  // Through the extension, so the page's CSP can't block it: what the CSSOM can't set.
  await chrome.scripting.insertCSS({ target, files: ["content.css"] });
  await chrome.scripting.executeScript({ target, files: ["target.js", "content.js"], injectImmediately: true });
};

// Messages are JSON here, and only newer Chromes take promises from listeners: content scripts
// answer with {value} or {error}.
const sender = (info, tab) => async (msg) => {
  const r = await chrome.tabs.sendMessage(tab.id, msg, { frameId: info.frameId });
  if (r?.error) throw new Error(r.error);
  return r?.value;
};

const fromDataUrl = async (url) => (await fetch(url)).arrayBuffer();

const port = async () => (await chrome.storage.local.get("port")).port || DEFAULT_PORT;

async function translateInPage(info, tab) {
  const send = sender(info, tab);
  try {
    await inject(info, tab);
    const start = await send({ type: "start", src: info.srcUrl });
    if (!start) return;
    try {
      const data = (await fetchImage(start.src, info)) || (await fromDataUrl(await send({ type: "read", key: start.key })));
      const progress = (text) => send({ type: "progress", key: start.key, text }).catch(() => {});
      await send({ type: "done", key: start.key, ...(await translate(data, progress)) });
    } catch (e) {
      await send({ type: "failed", key: start.key, error: e.message });
    }
  } catch (e) {
    // Pages extensions can't touch (about:, the add-on store, reader view), or the tab went away.
    console.error("sublay:", e);
  }
}

// Has sublay open the image in one of its result windows, translating there; only failures
// show in the page.
async function translateInWindow(info, tab) {
  const send = sender(info, tab);
  try {
    await inject(info, tab);
  } catch (e) {
    console.error("sublay:", e);
    return;
  }
  try {
    const data = (await fetchImage(info.srcUrl, info)) || (await fromDataUrl(await send({ type: "data", src: info.srcUrl })));
    const p = await port();
    const title = encodeURIComponent(imageName(info.srcUrl) || tab.title || "image");
    let r;
    try {
      r = await fetch(`http://127.0.0.1:${p}/image/show?title=${title}`, {
        method: "POST", body: data, headers: { "Content-Type": "application/octet-stream" },
      });
    } catch {
      throw new Error(`sublay isn't running in live mode on port ${p}`);
    }
    if (!r.ok) {
      let body = {};
      try {
        body = await r.json();
      } catch {}
      throw new Error(body.error || `sublay answered ${r.status}`);
    }
  } catch (e) {
    await send({ type: "toast", src: info.srcUrl, text: e.message }).catch(() => {});
  }
}

function imageName(src) {
  try {
    const url = new URL(src);
    if (url.protocol === "data:" || url.protocol === "blob:") return null;
    return decodeURIComponent(url.pathname.split("/").pop()) || url.hostname;
  } catch {
    return null;
  }
}

async function fetchImage(src, info) {
  if (!src || src.startsWith("blob:")) return null;
  const rule = await sendReferer(src, info);
  try {
    const r = await fetch(src, { credentials: "include", cache: "force-cache" });
    if (r.ok) return await r.arrayBuffer();
    console.warn(`sublay: ${src} answered ${r.status}`);
  } catch (e) {
    console.warn(`sublay: can't fetch ${src}:`, e);
  } finally {
    if (rule) await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [rule] });
  }
  return null;
}

// Many sites only serve their images with their pages as the Referer, which fetch() can't set from
// here: adds a rule that does, for our requests to src's host. Returns its id, or null.
async function sendReferer(src, info) {
  const page = [info.frameUrl, info.pageUrl].find((u) => /^https?:/.test(u));
  if (!page || !/^https?:/.test(src)) return null;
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
    return id;
  } catch (e) {
    console.warn("sublay: can't set the Referer:", e);
    return null;
  }
}

// The translation, while onProgress(text) gets how far it is ("52% (translating boxes)").
async function translate(data, onProgress) {
  const p = await port();
  let r;
  try {
    r = await fetch(`http://127.0.0.1:${p}/image/translate?progress=1`, {
      method: "POST", body: data, headers: { "Content-Type": "application/octet-stream" },
    });
  } catch {
    throw new Error(`sublay isn't running in live mode on port ${p}`);
  }
  if (!r.ok || !r.headers.get("Content-Type")?.includes("ndjson")) {
    // Errors, and a sublay from before progress, answer with one JSON object.
    let body = {};
    try {
      body = await r.json();
    } catch {}
    if (!r.ok) throw new Error(body.error || `sublay answered ${r.status}`);
    return body;
  }
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += value;
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const msg = JSON.parse(buf.slice(0, nl));
      buf = buf.slice(nl + 1);
      if (msg.progress) onProgress(msg.progress);
      else if (msg.error) throw new Error(msg.error);
      else if (msg.result) return msg.result;
    }
  }
  throw new Error("sublay stopped before the translation was done");
}
