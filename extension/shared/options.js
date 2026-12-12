"use strict";

globalThis.browser ??= chrome;

const DEFAULT_PORT = 8738;
const portInput = document.getElementById("port");
const status = document.getElementById("status");

// state: "good", "bad" or "".
function show(text, state) {
  status.textContent = text;
  status.className = state;
}

async function check(port) {
  show("checking...", "");
  try {
    const r = await fetch(`http://127.0.0.1:${port}/status`);
    const body = await r.json();
    if (body.translate) {
      show(`sublay is running${body.active !== undefined ? ` (${body.active || "Default"})` : ""}`, "good");
    } else {
      show(`sublay is running, but can't translate: ${body.unavailable || "translation is off"}`, "bad");
    }
  } catch {
    show(`nothing answers on 127.0.0.1:${port}; is sublay --live running?`, "bad");
  }
}

const ALL_URLS = { origins: ["<all_urls>"] };
const access = document.getElementById("access");

async function showAccess() {
  access.hidden = await browser.permissions.contains(ALL_URLS);
}

document.getElementById("grant").addEventListener("click", async () => {
  await browser.permissions.request(ALL_URLS);
  await showAccess();
  check(Number(portInput.value) || DEFAULT_PORT);
});

showAccess();
browser.permissions.onAdded.addListener(showAccess);
browser.permissions.onRemoved.addListener(showAccess);

browser.storage.local.get("port").then(({ port = DEFAULT_PORT }) => {
  portInput.value = port;
  check(port);
});

document.getElementById("save").addEventListener("click", async () => {
  const port = Number(portInput.value);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    show("the port must be a number from 1 to 65535", "bad");
    return;
  }
  await browser.storage.local.set({ port });
  check(port);
});
