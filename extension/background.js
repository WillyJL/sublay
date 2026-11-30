"use strict";
// A persistent background page (Manifest V2): a translation can take a minute, longer than
// Firefox lets an idle MV3 event page live with a request in flight.

const DEFAULT_PORT = 8738;
const MENU = "sublay";
const TITLES = {
  none: "Translate image",
  busy: "Translating image…",
  translated: "Show original image",
  original: "Show translated image",
};

browser.menus.create({ id: MENU, title: TITLES.none, contexts: ["image"] });

let shown = 0;

browser.menus.onShown.addListener(async (info, tab) => {
  if (!info.contexts.includes("image") || !tab) return;
  const id = ++shown;
  let state = "none";
  try {
    // Only answers in frames where an image was translated before (the script is injected then).
    state = (await browser.tabs.sendMessage(tab.id, { type: "state", target: info.targetElementId },
      { frameId: info.frameId })) || "none";
  } catch {}
  if (id !== shown || state === "none") return;
  await browser.menus.update(MENU, { title: TITLES[state], enabled: state !== "busy" });
  browser.menus.refresh();
});

browser.menus.onHidden.addListener(() => {
  shown++;
  browser.menus.update(MENU, { title: TITLES.none, enabled: true });
});

browser.menus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU || !tab) return;
  const send = (msg) => browser.tabs.sendMessage(tab.id, msg, { frameId: info.frameId });
  try {
    await browser.tabs.executeScript(tab.id, {
      file: "content.js", frameId: info.frameId, matchAboutBlank: true, runAt: "document_start",
    });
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
});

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
  const { port = DEFAULT_PORT } = await browser.storage.local.get("port");
  let r;
  try {
    r = await fetch(`http://127.0.0.1:${port}/image/translate?progress=1`, {
      method: "POST", body: data, headers: { "Content-Type": "application/octet-stream" },
    });
  } catch {
    throw new Error(`sublay isn't running in live mode on port ${port}`);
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
