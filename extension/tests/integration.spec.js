// Bloque C: la extensión real contra el backend real (modo offline, vídeo local de data/videos/).
const { test, expect, chromium } = require("@playwright/test");
const WebSocket = require("ws");
const { toggleTest } = require("./fixtures");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { existsSync, readFileSync, mkdtempSync, rmSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const dir = path.resolve(__dirname, "..");
const root = path.resolve(dir, "..");
const python = path.join(root, process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python");
// 180 s: seis trozos de 30 s, suficientes para ver el planificador reordenarse tras un salto.
const VIDEO = process.env.DESCRIU_IT_VIDEO || "hem-de-parlar-la-familia-del-super3-ytmp4.savetube.vip";

test.skip(!existsSync(python) || !existsSync(path.join(root, "data/videos", VIDEO + ".mp4")),
  "Necesita el .venv del backend en la raíz y el vídeo en data/videos/");
test.setTimeout(240000);

async function segmentsFromCache() {
  const ws = new WebSocket("ws://127.0.0.1:8000/ws/stream");
  const segments = new Map();
  const done = new Promise((resolve, reject) => {
    ws.on("error", reject);
    ws.on("message", data => {
      const m = JSON.parse(data);
      if (m.type === "segment") segments.set(m.segment.id, m.segment);
      if (m.type === "complete" || m.type === "error") resolve(m);
    });
  });
  await once(ws, "open");
  ws.send(JSON.stringify({ type: "hello", protocol: 1, video: { source: "local", id: VIDEO },
    position: 0, playing: false, rate: 1 }));
  const end = await done;
  ws.close();
  expect(end.type).toBe("complete");
  return [...segments.values()].sort((a, b) => a.start - b.start);
}

test("C · extensión real + backend real: hello, salto que reordena el planificador y segmento atenuado", async ({}, info) => {
  const cache = mkdtempSync(path.join(os.tmpdir(), "descriu-it-"));
  const log = info.outputPath("backend.jsonl");
  const backend = spawn(python, [path.join(__dirname, "real_backend.py"), cache, log], { cwd: root });
  const exited = once(backend, "exit");
  let stderr = "";
  backend.stderr.on("data", d => { stderr += d; });
  const rows = () => existsSync(log) ? readFileSync(log, "utf8").trim().split(/\r?\n/).filter(Boolean).map(JSON.parse) : [];
  const chunks = () => rows().filter(r => r.event === "chunk").map(r => r.n);
  let ctx;
  try {
    await expect.poll(async () => {
      if (backend.exitCode !== null) throw Error(stderr);
      try { return (await fetch("http://127.0.0.1:8000/health")).ok; } catch { return false; }
    }, { timeout: 60000 }).toBe(true);

    ctx = await chromium.launchPersistentContext("", {
      headless: true, channel: "chromium",
      args: ["--disable-extensions-except=" + dir, "--load-extension=" + dir,
             "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling"]
    });
    const page = ctx.pages()[0];
    await page.goto("http://localhost:8766/watch?local=" + encodeURIComponent(VIDEO));
    await expect(page.locator("#descriu-extension audio")).toBeAttached();
    await page.waitForFunction(() => document.querySelector("video").readyState >= 2);
    await toggleTest(ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker"));
    await page.evaluate(() => {
      const video = document.querySelector("video");
      const audio = document.querySelector("#descriu-extension").shadowRoot.querySelector("audio");
      window.sounds = [];
      for (const name of ["playing", "pause", "ended"]) {
        audio.addEventListener(name, () => sounds.push({ name, t: video.currentTime, volume: video.volume }));
      }
    });

    // 1. hello del vídeo local.
    await expect.poll(() => rows().find(r => r.event === "hello")).toEqual(
      { event: "hello", source: "local", id: VIDEO, position: 0 });

    // 2. En cuanto empieza el primer trozo, saltamos a 150 s: el siguiente es el 5, antes que 2, 3 y 4.
    await expect.poll(chunks, { timeout: 120000 }).toContain(0);
    const before = chunks().length;
    await page.locator("video").evaluate(v => { v.currentTime = 150; });
    await expect.poll(() => chunks().length, { timeout: 120000 }).toBe(6);
    const order = chunks();
    info.annotations.push({ type: "orden de trozos", description: order.join(", ") });
    const after = order.slice(before).filter(n => n !== 1);  // el 1 pudo empezar antes de llegar el seek
    expect(after[0]).toBe(5);
    expect(order.indexOf(5)).toBeLessThan(order.indexOf(2));

    // 3. Un segmento real suena con el vídeo atenuado al 25 % y luego se restaura el volumen.
    const segments = await segmentsFromCache();
    expect(segments.length).toBeGreaterThan(0);
    // Uno del trozo 5, que llegó con el vídeo en 150 s: los que llegan con la posición ya pasada de
    // start + 1 s se descartan para siempre (contrato, lado cliente).
    const s = segments.find(x => x.start >= 151 && x.mode === "duck");
    expect(s).toBeTruthy();
    expect(s.id).toBe("ad-" + s.start.toFixed(2));
    await page.locator("video").evaluate(v => { v.volume = 0.8; });
    await page.locator("video").evaluate((v, t) => { v.currentTime = t; }, s.start - 0.6);
    await page.locator("video").evaluate(v => v.play());
    const volume = () => page.locator("video").evaluate(v => v.volume);
    await expect.poll(async () => (await page.evaluate(() => sounds.filter(e => e.name === "playing"))).length,
      { timeout: 15000 }).toBeGreaterThan(0);
    await expect.poll(volume).toBeCloseTo(0.2, 3);
    const first = (await page.evaluate(() => sounds.find(e => e.name === "playing")));
    expect(first.t - s.start).toBeGreaterThanOrEqual(0);
    expect(first.t - s.start).toBeLessThan(1);
    await expect.poll(volume, { timeout: 30000 }).toBeCloseTo(0.8, 3);
  } finally {
    await ctx?.close();
    backend.kill();
    await exited;
    rmSync(cache, { recursive: true, force: true });
  }
});
