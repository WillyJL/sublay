"use strict";
// Injected on demand into the frame of a right-clicked image; may run more than once per frame.

if (!globalThis.sublayLoaded) {
  globalThis.sublayLoaded = true;

  // img -> {key, state: busy|translated|original, anim, note, saved, url, png, density, title,
  // blocks, w, h, font, layer}
  const entries = new WeakMap();
  const keys = new Map();
  // Shown messages -> {img, hide}, for keeping them on their image.
  const pinned = new Map();
  // Text layers over translated images -> {img, e, inner, clips, transform, clip}.
  const layers = new Map();
  let following = false;
  let next = 0;

  // The image el is, or is the text over.
  const imageOf = (el) => {
    if (el instanceof HTMLImageElement) return el;
    const layer = el?.closest?.("sublay-layer");
    return (layer && layers.get(layer)?.img) || null;
  };

  // The right-clicked image (see target.js), or the one showing src in a page from before the
  // extension was installed.
  const target = (src) =>
    imageOf(globalThis.sublayTarget) ||
    (src && [...document.images].find((img) => (img.currentSrc || img.src) === src)) || null;

  // The state of the image under the mouse, for the menu's titles (see setMenus in background.js).
  const hovered = () => imageOf([...document.querySelectorAll(":hover")].at(-1));
  let reported = "none";
  function report(img) {
    const state = entries.get(img)?.state || "none";
    if (state === reported) return;
    reported = state;
    // Throws, rather than rejecting, once the extension was reloaded or removed.
    try {
      chrome.runtime.sendMessage({ type: "hover", state }).catch(() => {});
    } catch {}
  }

  addEventListener("pointerover", (ev) => report(imageOf(ev.composedPath()[0])), true);
  document.documentElement.addEventListener("pointerleave", () => report(null));
  addEventListener("pagehide", () => report(null));
  document.addEventListener("visibilitychange", () => report(document.hidden ? null : hovered()));

  const forget = (img) => {
    const e = entries.get(img);
    if (!e) return;
    e.anim?.cancel();
    unpin(img, e);
    unlayer(e);
    keys.delete(e.key);
    entries.delete(img);
  };

  const setStyle = (el, style) => {
    for (const [k, v] of Object.entries(style)) el.style.setProperty(k, v, "important");
  };

  const BOX = {
    position: "absolute", left: "0", top: "0", width: "0", height: "0", margin: "0", padding: "0",
    border: "0", display: "block", overflow: "visible", "pointer-events": "none", "transform-origin": "0 0",
  };
  const measure = document.createElement("canvas").getContext("2d");

  // The text over the image, where it's drawn, transparent but selectable: the translation's lines
  // where it was drawn in, the source's elsewhere and on the original. Lines are in image pixels
  // inside inner, which is scaled onto the image every frame (follow).
  function layer(img, e) {
    unlayer(e);
    const translated = e.state === "translated";
    const lines = e.blocks.flatMap((b, i) =>
      ((translated && b.translation ? b.drawn : b.lines) || []).map((l) => ({ ...l, block: i })));
    if (!lines.length) return;
    const outer = document.createElement("sublay-layer");
    const inner = document.createElement("sublay-text");
    setStyle(outer, { ...BOX, "z-index": "2147483646" });
    setStyle(inner, BOX);
    // The font sublay drew the translations in, at the size each line was drawn at; the source's
    // lines, of unknown fonts, get it too, sized to their height.
    const family = e.font?.family ? `"${e.font.family.replace(/["\\]/g, "\\$&")}", sans-serif` : "sans-serif";
    const weight = e.font?.weight || 400;
    for (const { quad: [q0, q1, , q3], text, block, size: drawn } of lines) {
      const len = Math.hypot(q1[0] - q0[0], q1[1] - q0[1]);
      const h = Math.hypot(q3[0] - q0[0], q3[1] - q0[1]);
      if (!len || !h) continue;
      const size = drawn || 0.85 * h;
      measure.font = `${weight} ${size}px ${family}`;
      const natural = measure.measureText(text.trimEnd()).width || len;
      const angle = Math.atan2(q1[1] - q0[1], q1[0] - q0[0]);
      const line = document.createElement("sublay-line");
      line.textContent = text;
      line.dataset.block = block;
      const b = e.blocks[block];
      if (b.translation) line.title = `${b.source}\n\n${b.translation}`;
      setStyle(line, {
        position: "absolute", left: `${q0[0]}px`, top: `${q0[1]}px`, margin: "0", padding: "0", border: "0",
        display: "block", width: "auto", height: `${h}px`, "max-width": "none", background: "none",
        color: "transparent", font: `normal normal ${weight} ${size}px/${h}px ${family}`, "letter-spacing": "normal",
        "text-shadow": "none", "white-space": "pre", "transform-origin": "0 0",
        transform: `rotate(${angle}rad) scaleX(${len / natural})`, "pointer-events": "auto",
        "user-select": "text", cursor: "text",
      });
      inner.append(line);
    }
    outer.append(inner);
    document.documentElement.append(outer);
    e.layer = outer;
    // What hides parts of the image, and so the text over them: scrolled boxes it's in.
    const clips = [];
    for (let a = img.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
      const { overflowX, overflowY } = getComputedStyle(a);
      if (overflowX !== "visible" || overflowY !== "visible") clips.push(a);
    }
    layers.set(outer, { img, e, inner, clips, transform: null, clip: null });
    stickLayer(outer, layers.get(outer));
    if (!following) {
      following = true;
      requestAnimationFrame(follow);
    }
  }

  function unlayer(e) {
    if (!e.layer) return;
    layers.delete(e.layer);
    e.layer.remove();
    e.layer = null;
  }

  function stickLayer(outer, L) {
    const { img, e, inner } = L;
    const r = img.getBoundingClientRect();
    let [x0, y0, x1, y1] = [Math.max(r.left, 0), Math.max(r.top, 0), Math.min(r.right, innerWidth), Math.min(r.bottom, innerHeight)];
    for (const a of L.clips) {
      const c = a.getBoundingClientRect();
      [x0, y0, x1, y1] = [Math.max(x0, c.left), Math.max(y0, c.top), Math.min(x1, c.right), Math.min(y1, c.bottom)];
    }
    const seen = img.isConnected && x1 > x0 && y1 > y0;
    outer.style.setProperty("display", seen ? "block" : "none", "important");
    if (!seen) return;
    const o = outer.getBoundingClientRect();
    [x0, y0, x1, y1] = [x0 - o.left, y0 - o.top, x1 - o.left, y1 - o.top];
    const clip = `polygon(${x0}px ${y0}px, ${x1}px ${y0}px, ${x1}px ${y1}px, ${x0}px ${y1}px)`;
    if (clip !== L.clip) {
      outer.style.setProperty("clip-path", clip, "important");
      L.clip = clip;
    }
    const kx = (img.clientWidth || r.width) / e.w;
    const ky = (img.clientHeight || r.height) / e.h;
    const t = `matrix(${kx}, 0, 0, ${ky}, ${r.left + img.clientLeft - o.left}, ${r.top + img.clientTop - o.top})`;
    if (t !== L.transform) {
      inner.style.setProperty("transform", t, "important");
      L.transform = t;
    }
  }

  // Copying from a layer: its lines as their blocks' texts, blocks on lines of their own, rather
  // than each line on its own as the browser would.
  document.addEventListener("copy", (ev) => {
    const sel = getSelection();
    if (!sel?.rangeCount) return;
    const range = sel.getRangeAt(0);
    const outer = [...layers.keys()].find((l) => l.contains(range.commonAncestorContainer));
    if (!outer) return;
    let out = "";
    let block = null;
    for (const line of outer.querySelectorAll("sublay-line")) {
      const t = line.firstChild;
      if (!t || !range.intersectsNode(t)) continue;
      const start = range.startContainer === t ? range.startOffset : 0;
      const end = range.endContainer === t ? range.endOffset : t.length;
      if (block !== null && line.dataset.block !== block) out = out.trimEnd() + "\n";
      out += t.data.slice(start, end);
      block = line.dataset.block;
    }
    ev.clipboardData.setData("text/plain", out.trim());
    ev.preventDefault();
  }, true);

  // A message box at the image's top left, styled through the CSSOM so page CSP can't block it.
  function note(img, text, t = document.createElement("div")) {
    t.textContent = `sublay: ${text}`;
    setStyle(t, {
      position: "fixed", "z-index": "2147483647", "max-width": "360px", padding: "6px 10px",
      background: "rgba(0, 0, 0, 0.85)", color: "#fff", font: "13px/1.4 sans-serif",
      "border-radius": "6px", "pointer-events": "none", "white-space": "pre-wrap",
    });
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
    for (const [outer, L] of layers) stickLayer(outer, L);
    following = pinned.size > 0 || layers.size > 0;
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
    layer(img, e);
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
    layer(img, e);
  }

  function dataUrl(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(blob);
    });
  }

  // As a data: URL, since messages are JSON.
  async function read(img, src) {
    try {
      const r = await fetch(src, { credentials: "include" });
      if (r.ok) return await dataUrl(await r.blob());
    } catch {}
    if (img.complete && img.naturalWidth) {
      try {
        const c = document.createElement("canvas");
        c.width = img.naturalWidth;
        c.height = img.naturalHeight;
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        return c.toDataURL("image/png");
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
    if (msg.type === "start") {
      const img = target(msg.src);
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
      const img = target(msg.src);
      if (!img) throw new Error("only <img> images can be translated");
      return read(img, img.currentSrc || img.src);
    }

    if (msg.type === "toast") {
      toast(target(msg.src), msg.text);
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
        toast(img, msg.blocks.length ? "nothing to translate" : "no text found");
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
      e.blocks = msg.blocks;
      e.w = msg.w;
      e.h = msg.h;
      e.font = msg.font;
      showResult(img, e);
      return null;
    }
    return null;
  }

  chrome.runtime.onMessage.addListener((msg, _, reply) => {
    handle(msg)
      .then((value) => reply({ value }), (e) => reply({ error: e.message }))
      .finally(() => report(hovered()));
    return true;
  });
}
