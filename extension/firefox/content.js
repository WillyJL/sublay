"use strict";
// Injected on demand into the frame of a right-clicked image; may run more than once per frame.

if (!globalThis.sublayLoaded) {
  globalThis.sublayLoaded = true;

  // img -> {key, state: busy|translated|original, anim, note, saved, url, png, density, title}
  const entries = new WeakMap();
  const keys = new Map();
  // Shown messages -> {img, hide}, for keeping them on their image.
  const pinned = new Map();
  let following = false;
  let next = 0;

  const target = (id) => {
    const el = browser.menus.getTargetElement(id);
    return el instanceof HTMLImageElement ? el : null;
  };

  const forget = (img) => {
    const e = entries.get(img);
    if (!e) return;
    e.anim?.cancel();
    unpin(img, e);
    keys.delete(e.key);
    entries.delete(img);
  };

  // A message box at the image's top left, styled through the CSSOM so page CSP can't block it.
  function note(img, text, t = document.createElement("div")) {
    t.textContent = `sublay: ${text}`;
    const style = {
      position: "fixed", "z-index": "2147483647", "max-width": "360px", padding: "6px 10px",
      background: "rgba(0, 0, 0, 0.85)", color: "#fff", font: "13px/1.4 sans-serif",
      "border-radius": "6px", "pointer-events": "none", "white-space": "pre-wrap",
    };
    for (const [k, v] of Object.entries(style)) t.style.setProperty(k, v, "important");
    place(img, t);
    if (!t.isConnected) document.documentElement.append(t);
    return t;
  }

  function place(img, t) {
    const r = img?.isConnected ? img.getBoundingClientRect() : { left: 0, top: 0 };
    t.style.setProperty("left", `${Math.max(8, Math.min(r.left + 8, innerWidth - 376))}px`, "important");
    t.style.setProperty("top", `${Math.max(8, Math.min(r.top + 8, innerHeight - 48))}px`, "important");
  }

  // Messages stay on their image, moved along every frame while shown. Errors are kept in the
  // window when it's out of view, so they aren't missed; progress and "original image" hide.
  function toast(img, text) {
    const t = note(img, text);
    if (img) track(img, t, false);
    setTimeout(() => t.remove(), 6000);
  }

  function pin(img, e, text) {
    e.note = note(img, text, e.note || undefined);
    track(img, e.note, true);
  }

  function unpin(img, e) {
    e.note?.remove();
    e.note = null;
  }

  function track(img, t, hide) {
    pinned.set(t, { img, hide });
    stick(t, img, hide);
    if (!following) {
      following = true;
      requestAnimationFrame(follow);
    }
  }

  function stick(t, img, hide) {
    place(img, t);
    if (!hide) return;
    const r = img.getBoundingClientRect();
    const seen = img.isConnected && r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight;
    t.style.setProperty("display", seen ? "block" : "none", "important");
  }

  function follow() {
    for (const [t, { img, hide }] of pinned) {
      if (t.isConnected) stick(t, img, hide);
      else pinned.delete(t);
    }
    following = pinned.size > 0;
    if (following) requestAnimationFrame(follow);
  }

  // The attributes that decide what an <img> shows; a <picture>'s sources override its own.
  function save(img) {
    const sources = img.parentElement instanceof HTMLPictureElement
      ? [...img.parentElement.querySelectorAll(":scope > source")] : [];
    return {
      src: img.getAttribute("src"),
      srcset: img.getAttribute("srcset"),
      title: img.getAttribute("title"),
      sources: sources.map((s) => [s, s.getAttribute("srcset")]),
    };
  }

  const setAttr = (el, name, value) =>
    value === null ? el.removeAttribute(name) : el.setAttribute(name, value);

  function restore(img, saved) {
    setAttr(img, "src", saved.src);
    setAttr(img, "srcset", saved.srcset);
    setAttr(img, "title", saved.title);
    for (const [s, srcset] of saved.sources) setAttr(s, "srcset", srcset);
  }

  // Swapped in at the original's pixel density, so the image keeps its layout size.
  function swap(img, e, url) {
    const srcset = e.density === 1 ? url : `${url} ${e.density}x`;
    img.setAttribute("src", url);
    if (e.saved.srcset !== null || e.density !== 1) img.setAttribute("srcset", srcset);
    for (const [s] of e.saved.sources) s.setAttribute("srcset", srcset);
    img.setAttribute("title", e.title);
  }

  function show(img, e, translated) {
    e.state = translated ? "translated" : "original";
    unpin(img, e);
    if (translated) swap(img, e, e.url);
    else {
      restore(img, e.saved);
      pin(img, e, "original image");
    }
  }

  // Blob URLs from a content script, or data: URLs, can be refused by the page (its CSP);
  // try the other, then give up.
  function showResult(img, e) {
    const urls = [e.url, `data:image/png;base64,${e.png}`];
    const attempt = () => {
      if (e.url.startsWith("blob:") && urls.length < 2) URL.revokeObjectURL(e.url);
      const url = urls.shift();
      if (!url) {
        restore(img, e.saved);
        forget(img);
        toast(img, "this page won't show a replaced image");
        return;
      }
      e.url = url;
      img.addEventListener("load", () => {
        img.removeEventListener("error", attempt);
        delete e.png;
      }, { once: true });
      img.addEventListener("error", attempt, { once: true });
      swap(img, e, url);
    };
    e.state = "translated";
    attempt();
  }

  async function read(img, src) {
    const tries = [() => fetch(src, { credentials: "include" })];
    if (typeof content !== "undefined") tries.push(() => content.fetch(src, { credentials: "include" }));
    for (const get of tries) {
      try {
        const r = await get();
        if (r.ok) return await r.arrayBuffer();
      } catch {}
    }
    if (img.complete && img.naturalWidth) {
      try {
        const c = document.createElement("canvas");
        c.width = img.naturalWidth;
        c.height = img.naturalHeight;
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        const blob = await new Promise((resolve) => c.toBlob(resolve, "image/png"));
        if (blob) return await blob.arrayBuffer();
      } catch {}
    }
    throw new Error("couldn't download the image (the site refuses)");
  }

  function decode(b64) {
    const s = atob(b64);
    const out = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
    return out;
  }

  async function handle(msg) {
    if (msg.type === "state") return entries.get(target(msg.target))?.state || "none";

    if (msg.type === "start") {
      const img = target(msg.target);
      if (!img) {
        toast(null, "only <img> images can be translated");
        return null;
      }
      const e = entries.get(img);
      if (e) {
        if (e.state !== "busy") show(img, e, e.state === "original");
        return null;
      }
      const key = String(++next);
      const src = img.currentSrc || img.src;
      const anim = img.animate([{ opacity: 0.5 }, { opacity: 0.25 }],
        { duration: 700, direction: "alternate", iterations: Infinity, easing: "ease-in-out" });
      entries.set(img, { key, src, state: "busy", anim });
      keys.set(key, img);
      return { key, src };
    }

    if (msg.type === "data") {
      const img = target(msg.target);
      if (!img) throw new Error("only <img> images can be translated");
      return read(img, img.currentSrc || img.src);
    }

    if (msg.type === "toast") {
      toast(target(msg.target), msg.text);
      return null;
    }

    const img = keys.get(msg.key);
    const e = img && entries.get(img);
    if (!e) throw new Error("the image is gone");

    if (msg.type === "read") return read(img, e.src);

    if (msg.type === "progress") {
      if (e.state === "busy") pin(img, e, msg.text);
      return null;
    }

    if (msg.type === "failed") {
      forget(img);
      toast(img, msg.error);
      return null;
    }

    if (msg.type === "done") {
      e.anim.cancel();
      unpin(img, e);
      const texts = msg.blocks.map((b) => b.translation).filter(Boolean);
      if (!texts.length) {
        forget(img);
        toast(img, "no text found");
        return null;
      }
      if ((img.currentSrc || img.src) !== e.src) {
        forget(img);
        toast(img, "the image changed while it was being translated");
        return null;
      }
      e.saved = save(img);
      e.title = texts.join("\n");
      e.png = msg.png;
      e.url = URL.createObjectURL(new Blob([decode(msg.png)], { type: "image/png" }));
      e.density = img.naturalWidth ? Math.round((msg.w / img.naturalWidth) * 1000) / 1000 : 1;
      showResult(img, e);
      return null;
    }
    return null;
  }

  browser.runtime.onMessage.addListener((msg) => handle(msg));
}
