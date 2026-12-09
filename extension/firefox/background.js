"use strict";
// An event page: Firefox stops it after about 30 s without extension API calls or events, and a
// pending fetch isn't one, so keepingAlive() makes calls while a translation can take longer.
// Everything lasting is in the pages' content scripts and the menus, which outlive it.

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

browser.runtime.onInstalled.addListener(() => {
  browser.menus.create({ id: MENU, title: TITLES.none, contexts: ["image"] });
  browser.menus.create({ id: WINDOW, title: "Translate image in a window", contexts: ["image"] });
  browser.menus.create({ id: MENU_TEXT, title: TITLES.translated, contexts: ["page", "selection"], visible: false });
});

let shown = 0;

browser.menus.onShown.addListener(async (info, tab) => {
  if (!tab || info.targetElementId === undefined) return;
  const id = ++shown;
  let state = "none";
  try {
    // Only answers in frames where an image was translated before (the script is injected then).
    state = (await browser.tabs.sendMessage(tab.id, { type: "state", target: info.targetElementId },
      { frameId: info.frameId })) || "none";
  } catch {}
  if (id !== shown || state === "none") return;
  if (info.contexts.includes("image")) {
    await browser.menus.update(MENU, { title: TITLES[state], enabled: state !== "busy" });
  } else {
    await browser.menus.update(MENU_TEXT, { title: TITLES[state], visible: true });
  }
  browser.menus.refresh();
});

browser.menus.onHidden.addListener(() => {
  shown++;
  browser.menus.update(MENU, { title: TITLES.none, enabled: true });
  browser.menus.update(MENU_TEXT, { visible: false });
});

// Host permissions can be refused or revoked in about:addons; the options page asks for them.
const ALL_URLS = { origins: ["<all_urls>"] };

browser.menus.onClicked.addListener(async (info, tab) => {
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
  await browser.scripting.insertCSS({ target, files: ["content.css"] });
  await browser.scripting.executeScript({ target, files: ["content.js"], injectImmediately: true });
};

const port = async () => (await browser.storage.local.get("port")).port || DEFAULT_PORT;

async function translateInPage(info, tab) {
  const send = (msg) => browser.tabs.sendMessage(tab.id, msg, { frameId: info.frameId });
  try {
    await inject(info, tab);
    const start = await send({ type: "start", target: info.targetElementId });
    if (!start) return;
    try {
      const data = (await fetchImage(start.src)) || (await send({ type: "read", key: start.key }));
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
  const send = (msg) => browser.tabs.sendMessage(tab.id, msg, { frameId: info.frameId });
  try {
    await inject(info, tab);
  } catch (e) {
    console.error("sublay:", e);
    return;
  }
  try {
    const data = (await fetchImage(info.srcUrl)) || (await send({ type: "data", target: info.targetElementId }));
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
    await send({ type: "toast", target: info.targetElementId, text: e.message }).catch(() => {});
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

async function fetchImage(src) {
  if (!src || src.startsWith("blob:")) return null;
  try {
    const r = await fetch(src, { credentials: "include", cache: "force-cache" });
    return r.ok ? await r.arrayBuffer() : null;
  } catch {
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
