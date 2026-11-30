"use strict";

const DEFAULT_PORT = 8738;
const portInput = document.getElementById("port");
const status = document.getElementById("status");

async function check(port) {
  status.textContent = "checking…";
  try {
    const r = await fetch(`http://127.0.0.1:${port}/status`);
    const body = await r.json();
    status.textContent = body.translate
      ? `sublay is running${body.active !== undefined ? ` (${body.active || "Default"})` : ""}`
      : `sublay is running, but can't translate: ${body.unavailable || "translation is off"}`;
  } catch {
    status.textContent = `nothing answers on 127.0.0.1:${port}; is ./sublay.py --live running?`;
  }
}

browser.storage.local.get("port").then(({ port = DEFAULT_PORT }) => {
  portInput.value = port;
  check(port);
});

document.getElementById("save").addEventListener("click", async () => {
  const port = Number(portInput.value);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    status.textContent = "the port must be a number from 1 to 65535";
    return;
  }
  await browser.storage.local.set({ port });
  check(port);
});
