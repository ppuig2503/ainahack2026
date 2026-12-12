const { test: base, expect, chromium } = require("@playwright/test");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { readFileSync, existsSync } = require("node:fs");
const path = require("node:path");

const dir = path.resolve(__dirname, "..");
const python = path.join(dir, process.platform === "win32" ? ".test-venv/Scripts/python.exe" : ".test-venv/bin/python");
const url = "http://localhost:8766/watch?v=TESTVIDEO01";
// Activa la descripción en la pestaña de la página de prueba, como haría el atajo.
// Sin permiso "tabs" la URL no se puede filtrar: la página de prueba es la primera pestaña del perfil.
const videoTabId = worker => worker.evaluate(async () => Math.min(...(await chrome.tabs.query({})).map(t => t.id)));
const toggleTest = async worker => {
  const id = await videoTabId(worker);
  return worker.evaluate(tab => toggleTab(tab), id);
};
const test = base.extend({
  flags: [[], { option: true }],
  mock: async ({ flags }, use, info) => {
    const log = info.outputPath("messages.jsonl");
    const child = spawn(python, ["mock/mock_server.py", "--log", log, ...flags], { cwd: dir, windowsHide: true });
    const exited = once(child, "exit");
    let stderr = "";
    child.stderr.on("data", data => { stderr += data; });
    const rows = () => existsSync(log) ? readFileSync(log, "utf8").trim().split(/\r?\n/).filter(Boolean).map(JSON.parse) : [];
    try {
      await expect.poll(() => {
        if (child.exitCode !== null) throw Error(stderr);
        return stderr.includes("Uvicorn running");
      }).toBe(true);
      rows.origin = "http://localhost:" + stderr.match(/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/)[1];
      await use(rows);
    } finally {
      child.kill();
      await exited;
    }
  },
  browserSession: async ({ mock }, use) => {
    const ctx = await chromium.launchPersistentContext("", {
      headless: true, channel: "chromium",
      args: ["--disable-extensions-except=" + dir, "--load-extension=" + dir,
             "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling"]
    });
    try {
      const worker = ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker");
      await use({ ctx, worker, popupURL: "chrome-extension://" + new URL(worker.url()).host });
    } finally {
      await ctx.close();
    }
  },
  page: async ({ browserSession }, use) => {
    const page = browserSession.ctx.pages()[0];
    await page.goto(url);
    await expect(page.locator("#descriu-extension audio")).toBeAttached();
    await page.waitForFunction(() => document.querySelector("video").readyState >= 2);
    await toggleTest(browserSession.worker);
    // Observamos eventos de los elementos reales sin sustituir sus métodos.
    await page.evaluate(() => {
      const video = document.querySelector("video");
      const audio = document.querySelector("#descriu-extension").shadowRoot.querySelector("audio");
      window.sounds = [];
      for (const name of ["playing", "pause", "ended"]) {
        audio.addEventListener(name, () => sounds.push({ name, t: video.currentTime, time: Date.now() }));
      }
    });
    await use(page);
  }
});
module.exports = { test, expect, toggleTest, videoTabId };
