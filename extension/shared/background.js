"use strict";
// What the extensions' backgrounds share; each one's background.js has the rest. The browser stops
// them after 30 s without extension API calls or events, and a response still streaming in isn't
// one, so keepingAlive() makes calls while a translation can take longer. Everything lasting is in
// the pages' content scripts and the menus, which outlive them.

globalThis.browser ??= chrome;

// For each background.js to fill in.
const platform = {
  // Injected along with the stylesheet into the frame of an image to translate.
  scripts: [],
  // Called with an image's URL and the menu click's info before fetching it; returns a function to
  // call after.
  prepareFetch: async () => async () => {},
};

const DEFAULT_PORT = 8738;
const MENU = "sublay";
// The same over the text laid on a translated image, which isn't the image to the browser.
const MENU_TEXT = "sublay-text";
const WINDOW = "sublay-window";
const TITLES = {
  none: "Translate image",
  busy: "Translating image...",
  translated: "Show original image",
  original: "Show translated image",
};

const menus = browser.menus ?? browser.contextMenus;

browser.runtime.onInstalled.addListener(async () => {
  await menus.removeAll();
  menus.create({ id: MENU, title: TITLES.none, contexts: ["image"] });
  menus.create({ id: WINDOW, title: "Translate image in a window", contexts: ["image"] });
  menus.create({ id: MENU_TEXT, title: TITLES.translated, contexts: ["page", "selection"], visible: false });
});

// Host permissions can be refused or revoked; the options page asks for them.
const ALL_URLS = { origins: ["<all_urls>"] };

menus.onClicked.addListener(async (info, tab) => {
  if (!tab) return;
  if (!(await browser.permissions.contains(ALL_URLS))) {
    await browser.runtime.openOptionsPage();
    return;
  }
  if (info.menuItemId === MENU || info.menuItemId === MENU_TEXT) await keepingAlive(() => translateInPage(info, tab));
  else if (info.menuItemId === WINDOW) await keepingAlive(() => translateInWindow(info, tab));
});

async function keepingAlive(work) {
  const timer = setInterval(() => browser.runtime.getPlatformInfo(), 10000);
  try {
    return await work();
  } finally {
    clearInterval(timer);
  }
}

const inject = async (info, tab) => {
  const target = { tabId: tab.id, frameIds: [info.frameId] };
  // Through the extension, so the page's CSP can't block it: what the CSSOM can't set.
  await browser.scripting.insertCSS({ target, files: ["shared/content.css"] });
  await browser.scripting.executeScript({ target, files: platform.scripts, injectImmediately: true });
};

// Messages are JSON in Chrome, and only newer ones take promises from listeners: content scripts
// answer with {value} or {error}.
const sender = (info, tab) => async (msg) => {
  const r = await browser.tabs.sendMessage(tab.id, msg, { frameId: info.frameId });
  if (r?.error) throw new Error(r.error);
  return r?.value;
};

// What was clicked, for target.js.
const clicked = (info) => ({ target: info.targetElementId, src: info.srcUrl });

const fromDataUrl = async (url) => (await fetch(url)).arrayBuffer();

const port = async () => (await browser.storage.local.get("port")).port || DEFAULT_PORT;

async function translateInPage(info, tab) {
  const send = sender(info, tab);
  try {
    await inject(info, tab);
    const start = await send({ type: "start", ...clicked(info) });
    if (!start) return;
    try {
      const data = (await fetchImage(start.src, info)) ||
        (await fromDataUrl(await send({ type: "read", key: start.key })));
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
// show in the page. Not for images translated in the page, which its menu item is hidden for, as
// they'd be read as shown.
async function translateInWindow(info, tab) {
  const send = sender(info, tab);
  try {
    await inject(info, tab);
    if ((await send({ type: "state", ...clicked(info) })) !== "none") return;
  } catch (e) {
    console.error("sublay:", e);
    return;
  }
  try {
    const data = (await fetchImage(info.srcUrl, info)) ||
      (await fromDataUrl(await send({ type: "data", ...clicked(info) })));
    const p = await port();
    const title = encodeURIComponent(imageName(info.srcUrl) || tab.title || "image");
    let r;
    try {
      r = await fetch(`http://127.0.0.1:${p}/image/show?title=${title}`, {
        method: "POST",
        body: data,
        headers: { "Content-Type": "application/octet-stream" },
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
    await send({ type: "toast", ...clicked(info), text: e.message }).catch(() => {});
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
  const done = await platform.prepareFetch(src, info);
  try {
    const r = await fetch(src, { credentials: "include", cache: "force-cache" });
    if (r.ok) return await r.arrayBuffer();
    console.warn(`sublay: ${src} answered ${r.status}`);
  } catch (e) {
    console.warn(`sublay: can't fetch ${src}:`, e);
  } finally {
    await done();
  }
  return null;
}

// The translation, while onProgress(text) gets how far it is ("52% (translating boxes)").
async function translate(data, onProgress) {
  const p = await port();
  let r;
  try {
    r = await fetch(`http://127.0.0.1:${p}/image/translate?progress=1`, {
      method: "POST",
      body: data,
      headers: { "Content-Type": "application/octet-stream" },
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
