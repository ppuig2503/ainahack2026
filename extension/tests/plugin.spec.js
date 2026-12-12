const { test, expect, videoTabId } = require("./fixtures");
const AxeBuilder = require("@axe-core/playwright").default;
const WebSocket = require("ws");
const { once } = require("node:events");

const live = page => page.locator("#descriu-extension [role=status]");
const starts = page => page.evaluate(() => sounds.filter(e => e.name === "playing"));
const seek = (page, time) => page.locator("video").evaluate((v, t) => { v.currentTime = t; }, time);
const play = page => page.locator("video").evaluate(v => v.play());
const waitReady = page => expect(live(page)).toContainText("Descripcions a punt");
const popup = async session => {
  const page = await session.ctx.newPage();
  await page.goto(session.popupURL + "/src/popup.html");
  await expect(page.getByRole("button")).toHaveAccessibleName("Audiodescripció");
  return page;
};

test("A1 · /health, ready y cinco segmentos de protocolo 1 con audio WAV", async ({ mock }) => {
  const response = await fetch("http://127.0.0.1:8000/health");
  expect(await response.json()).toEqual({ status: "ok" });
  const ws = new WebSocket("ws://127.0.0.1:8000/ws/stream");
  const messages = [];
  const done = new Promise((resolve, reject) => {
    ws.on("error", reject);
    ws.on("message", data => {
      const m = JSON.parse(data);
      messages.push(m);
      if (m.type === "complete") resolve();
    });
  });
  await once(ws, "open");
  ws.send(JSON.stringify({ type: "hello", protocol: 1, video: { source: "youtube", id: "TESTVIDEO01" },
    position: 0, rate: 1, playing: false }));
  try {
    await done;
    expect(messages[0]).toMatchObject({ type: "ready", protocol: 1, video_id: "yt-TESTVIDEO01" });
    const segments = messages.filter(m => m.type === "segment").map(m => m.segment);
    expect(new Set(segments.map(s => s.id)).size).toBe(5);
    expect(segments).toHaveLength(5);
    for (const s of segments) {
      expect(s).toMatchObject({ id: "ad-" + s.start.toFixed(2), kind: "ad", text: { ca: expect.any(String) },
        mode: "duck", confidence: 1, review: false });
      expect(s.end).toBeGreaterThan(s.start);
      const audio = await fetch("http://127.0.0.1:8000" + s.audio_url);
      expect(Buffer.from(await audio.arrayBuffer()).toString("ascii", 0, 4)).toBe("RIFF");
    }
  } finally { ws.close(); }
});

test("A1/A2 · MV3 sin errores, capa inyectada y hello del vídeo de la URL", async ({ browserSession, page, mock }) => {
  await waitReady(page);
  expect(mock()[0].message).toEqual({ type: "hello", protocol: 1, video: { source: "youtube", id: "TESTVIDEO01" },
    position: 0, playing: false, rate: 1 });
  expect(await browserSession.worker.evaluate(() => chrome.runtime.getManifest().manifest_version)).toBe(3);
  const management = await browserSession.ctx.newPage();
  await management.goto("chrome://extensions");
  const item = management.locator("extensions-item").filter({ hasText: "Descriu" });
  await expect(item).toBeVisible();
  await expect(item.locator("#errors-button")).toBeHidden();
});

test.describe("Duplicados", () => {
  test.use({ flags: ["--duplicate"] });
  test("A2 · los cinco audios empiezan en menos de 300 ms, una sola vez", async ({ page }) => {
    await waitReady(page);
    await play(page);
    for (const [index, t] of [2, 8, 14, 20, 26].entries()) {
      await seek(page, t - 0.4);
      await expect.poll(async () => (await starts(page)).length).toBe(index + 1);
      const event = (await starts(page))[index];
      expect(event.t - t).toBeGreaterThanOrEqual(0);
      expect(event.t - t).toBeLessThan(0.3);
    }
    // Al retroceder, el segmento vuelve a sonar una sola vez aunque llegara duplicado.
    await seek(page, 1.8);
    await page.waitForFunction(() => document.querySelector("video").currentTime > 3);
    expect(await starts(page)).toHaveLength(6);
  });
});

test("A2 · duck baja al 25 % y restaura el volumen del usuario", async ({ page }) => {
  await waitReady(page);
  await page.locator("video").evaluate(v => { v.volume = 0.8; });
  await seek(page, 1.7);
  await play(page);
  const volume = () => page.locator("video").evaluate(v => v.volume);
  await expect.poll(volume).toBeCloseTo(0.2, 3);
  await expect.poll(volume).toBeCloseTo(0.8, 3);
});

test("A2 · el modo extendido pausa el vídeo, locuta y lo reanuda", async ({ page }) => {
  await waitReady(page);
  await page.keyboard.press("Alt+Shift+P");
  await expect(live(page)).toContainText("Pausa");
  await seek(page, 1.7);
  await play(page);
  await expect.poll(async () => (await starts(page)).length).toBe(1);
  expect(await page.locator("video").evaluate(v => v.paused)).toBe(true);
  await page.waitForFunction(() => document.querySelector("video").currentTime > 2.5);
});

for (const reason of ["pause", "seek"]) {
  test("A2 · " + reason + " corta el audio en 200 ms y llega al servidor en 500 ms", async ({ page, mock }) => {
    await waitReady(page);
    await seek(page, 1.7);
    await play(page);
    await expect.poll(async () => (await starts(page)).length).toBe(1);
    const at = await page.locator("video").evaluate((v, reason) => {
      const now = Date.now();
      if (reason === "pause") v.pause();
      else v.currentTime = 6;
      return now;
    }, reason);
    await expect.poll(() => mock().some(r => r.message.reason === reason && r.time * 1000 >= at)).toBe(true);
    const row = mock().find(r => r.message.reason === reason && r.time * 1000 >= at);
    expect(row.time * 1000 - at).toBeLessThan(500);
    const stop = await page.evaluate(() => sounds.find(e => e.name === "pause"));
    expect(stop.time - at).toBeGreaterThanOrEqual(0);
    expect(stop.time - at).toBeLessThan(200);
    expect(await page.locator("video").evaluate(v => v.volume)).toBe(1);
  });
}

test.describe("Reconexión", () => {
  test.use({ flags: ["--drop-after", "2"] });
  test("A2 · reenvía hello con posición actual y conserva los segmentos reproducidos", async ({ page, mock }) => {
    await waitReady(page);
    await seek(page, 1.7);
    await play(page);
    await expect.poll(() => mock().filter(r => r.message.type === "hello").length).toBe(2);
    const hello = mock().filter(r => r.message.type === "hello")[1].message;
    expect(hello.position).toBeGreaterThan(2);
    expect(hello.playing).toBe(true);
    await page.waitForFunction(() => document.querySelector("video").currentTime > 4.5);
    expect(await starts(page)).toHaveLength(1);
  });
});

test("A2 · inhibe la locución durante anuncios y cambia de vídeo con bye y hello", async ({ page, mock }) => {
  await waitReady(page);
  await page.getByRole("button").click();
  await seek(page, 1.7);
  await play(page);
  await page.waitForFunction(() => document.querySelector("video").currentTime > 3.2);
  expect(await starts(page)).toHaveLength(0);
  await page.evaluate(() => {
    history.pushState({}, "", "/watch?v=TESTVIDEO02");
    document.dispatchEvent(new Event("yt-navigate-finish"));
  });
  await expect.poll(() => mock().some(r => r.message.video?.id === "TESTVIDEO02")).toBe(true);
  expect(mock().some(r => r.message.type === "bye")).toBe(true);
});

test.describe("Retraso", () => {
  test.use({ flags: ["--delay", "2"] });
  test("A2 · descarta un segmento que llega pasado start + 1 s", async ({ page }) => {
    await seek(page, 3.1);
    await play(page);
    await waitReady(page);
    await page.waitForTimeout(1000);
    expect(await starts(page)).toHaveLength(0);
    // Bloque C: al volver atrás, el segmento que llegó tarde sí suena.
    await seek(page, 1.8);
    await expect.poll(async () => (await starts(page)).length).toBe(1);
  });
});

test.describe("Espera", () => {
  test.use({ flags: ["--delay", "3"] });
  test("C · sin descripciones preparadas el vídeo se pausa y continúa solo al llegar", async ({ page }) => {
    // play() puede quedar pendiente hasta que termine la espera; no bloqueamos la comprobación.
    await page.locator("video").evaluate(v => { void v.play().catch(() => {}); });
    await expect(live(page)).toHaveText("Esperant les descripcions. El vídeo continuarà sol.");
    const t = await page.locator("video").evaluate(v => v.currentTime);
    expect(await page.locator("video").evaluate(v => v.paused)).toBe(true);
    expect(t).toBeLessThan(1);
    await expect(live(page)).toContainText("Continua el vídeo", { timeout: 10000 });
    await expect.poll(() => page.locator("video").evaluate(v => !v.paused)).toBe(true);
    // El primer segmento (2 s) suena porque el vídeo esperó.
    await expect.poll(async () => (await starts(page)).length, { timeout: 10000 }).toBe(1);
  });
});

test("A3 · los cuatro atajos de página anuncian su acción y R repite la descripción", async ({ page }) => {
  await waitReady(page);
  await page.keyboard.press("Alt+Shift+D");
  await expect(live(page)).toContainText("desactivada");
  await page.keyboard.press("Alt+Shift+S");
  await expect(live(page)).toContainText("segons preparats");
  await page.keyboard.press("Alt+Shift+D");
  await page.keyboard.press("Alt+Shift+P");
  await expect(live(page)).toContainText("Pausa");
  await seek(page, 1.7);
  await play(page);
  await expect.poll(async () => (await starts(page)).length).toBe(1);
  await page.waitForFunction(() => document.querySelector("video").currentTime > 2.5);
  await page.keyboard.press("Alt+Shift+R");
  await expect(live(page)).toHaveText("Repetint l’última descripció");
  await expect.poll(async () => (await starts(page)).length).toBe(2);
});

test.describe("Error", () => {
  test.use({ flags: ["--error", "video_not_allowed"] });
  test("A3 · el error terminal se anuncia y también aparece al abrir el popup", async ({ page, mock, browserSession }) => {
    await expect(live(page)).toHaveText("Aquest vídeo no està a la llista permesa");
    const id = await videoTabId(browserSession.worker);
    const popup = await browserSession.ctx.newPage();
    await popup.addInitScript(tab => { chrome.tabs.query = async () => [{ id: tab }]; }, id);
    await popup.goto(browserSession.popupURL + "/src/popup.html");
    await expect(popup.locator("#status")).toHaveText("Aquest vídeo no està a la llista permesa");
    await page.waitForTimeout(1400);
    expect(mock().filter(r => r.message.type === "hello")).toHaveLength(1);
  });
});

test("A3 · lector de pantalla anuncia cada segmento sin reproducir audio", async ({ page, browserSession }) => {
  await waitReady(page);
  await browserSession.worker.evaluate(() =>
    chrome.storage.sync.set({ output: "reader", showText: true, wait: false }));
  await play(page);
  for (const [i, line] of ["Una noia", "Un home", "La noia", "Tots dos", "La porta"].entries()) {
    await seek(page, 1.7 + 6*i);
    await expect(live(page)).toContainText(line);
    await expect(page.locator("#descriu-extension p")).toContainText(line);
  }
  expect(await starts(page)).toHaveLength(0);
});

const tabId = videoTabId;
const sessionTabs = worker => worker.evaluate(async () => (await chrome.storage.session.get({ tabs: {} })).tabs);

test("A3 · el popup tiene un único botón con aria-pressed, foco inicial y nombre constante", async ({ page, browserSession }) => {
  const id = await tabId(browserSession.worker);
  const options = await browserSession.ctx.newPage();
  await options.addInitScript(tab => { chrome.tabs.query = async () => [{ id: tab }]; }, id);
  await options.goto(browserSession.popupURL + "/src/popup.html");
  const button = options.getByRole("button");
  await expect(button).toHaveCount(1);
  await expect(options.locator("input, select, textarea, a[href]")).toHaveCount(0);
  await expect(button).toBeFocused();
  await expect(button).toHaveAccessibleName("Audiodescripció");
  await expect(button).toHaveAttribute("aria-pressed", "true");   // la fixture ya la activó
  await expect(button).toContainText("Activada");
  await expect(options.locator("#shortcut")).toHaveText(/^Drecera: .+D$/);
  await options.keyboard.press("Enter");
  await expect(button).toHaveAttribute("aria-pressed", "false");
  await expect(button).toContainText("Desactivada");
  await expect(live(page)).toHaveText("Audiodescripció desactivada");
  await options.keyboard.press("Space");
  await expect(button).toHaveAttribute("aria-pressed", "true");
  await expect(options.locator("#status")).toHaveText("Preparant les descripcions…");
  await expect(button).toHaveAccessibleName("Audiodescripció");
});

test("A3 · sin vídeo el botón se queda desactivado y lo dice", async ({ browserSession }) => {
  const options = await browserSession.ctx.newPage();
  await options.goto(browserSession.popupURL + "/src/popup.html");
  await options.getByRole("button").click();
  await expect(options.locator("#status")).toContainText("No es detecta cap vídeo");
  await expect(options.getByRole("button")).toHaveAttribute("aria-pressed", "false");
});

test("A3 · el atajo conmuta el estado de la pestaña, la insignia y el título", async ({ page, browserSession }) => {
  const { worker } = browserSession;
  const id = await tabId(worker);
  const badge = () => worker.evaluate(async t => [await chrome.action.getBadgeText({ tabId: t }),
                                                  await chrome.action.getTitle({ tabId: t })], id);
  expect(await sessionTabs(worker)).toEqual({ [id]: true });
  expect(await badge()).toEqual(["ON", "Descriu: activada"]);
  await page.keyboard.press("Alt+Shift+D");
  await expect(live(page)).toHaveText("Audiodescripció desactivada");
  expect(await sessionTabs(worker)).toEqual({});
  expect(await badge()).toEqual(["", "Descriu: desactivada"]);
  await page.keyboard.press("Alt+Shift+D");
  await expect(live(page)).toHaveText("Audiodescripció activada");
  expect(await badge()).toEqual(["ON", "Descriu: activada"]);
});

test("A3 · la confirmación suena con los ficheros de Matxa de la extensión, no con chrome.tts", async ({ page }) => {
  const prompt = () => page.evaluate(() => document.documentElement.dataset.descriuPrompt);
  const count = () => page.evaluate(() => Number(document.documentElement.dataset.descriuPromptCount));
  await page.keyboard.press("Alt+Shift+D");
  await expect.poll(prompt).toBe("off");
  const first = await count();
  await page.keyboard.press("Alt+Shift+D");
  await expect.poll(prompt).toBe("on");
  expect(await count()).toBeGreaterThan(first);
});

test("A3 · una descripción a tiempo corta la confirmación en curso", async ({ page }) => {
  await waitReady(page);
  await page.keyboard.press("Alt+Shift+D");
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.descriuPrompt)).toBe("off");
  await page.keyboard.press("Alt+Shift+D");
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.descriuPrompt)).toBe("on");
  await seek(page, 1.8);
  await play(page);
  await expect.poll(async () => (await starts(page)).length).toBeGreaterThan(0);
  const event = (await starts(page))[0];
  expect(event.t - 2).toBeLessThan(0.3);
  expect(Number(await page.evaluate(() => document.documentElement.dataset.descriuPromptCut))).toBeGreaterThanOrEqual(1);
});

test("A3 · el manifiesto declara la orden toggle, los audios accesibles y los permisos", async ({ browserSession }) => {
  const manifest = await browserSession.worker.evaluate(() => chrome.runtime.getManifest());
  expect(manifest.commands.toggle.suggested_key.default).toBe("Alt+Shift+D");
  expect(manifest.permissions).toEqual(expect.arrayContaining(["offscreen", "tts"]));
  const [resource] = manifest.web_accessible_resources;
  expect(resource.resources).toEqual(["audio/*.mp3"]);
  expect(resource.matches).toEqual(manifest.content_scripts[0].matches);
  for (const name of ["on", "off", "noVideo"]) {
    const response = await browserSession.worker.evaluate(
      async n => (await fetch(chrome.runtime.getURL(`audio/${n}.mp3`))).status, name);
    expect(response).toBe(200);
  }
});

test("A3 · axe sin infracciones graves en popup y capa", async ({ page, browserSession }) => {
  const options = await popup(browserSession);
  for (const builder of [new AxeBuilder({ page: options }), new AxeBuilder({ page }).include("#descriu-extension")]) {
    const { violations } = await builder.analyze();
    expect(violations.filter(v => ["serious", "critical"].includes(v.impact))).toEqual([]);
  }
});

test("A2 · la descripción sigue el volumen del vídeo, calla si está silenciado y la atenuación no la cambia", async ({ page }) => {
  await waitReady(page);
  const gain = () => page.evaluate(() =>
    document.querySelector("#descriu-extension").shadowRoot.querySelector("audio").dataset.gain).then(Number);
  await page.locator("video").evaluate(v => { v.volume = 0.4; });
  await expect.poll(gain).toBeCloseTo(0.4, 3);
  await page.locator("video").evaluate(v => { v.muted = true; });
  await expect.poll(gain).toBe(0);
  await page.locator("video").evaluate(v => { v.muted = false; });
  await expect.poll(gain).toBeCloseTo(0.4, 3);
  await seek(page, 1.7);
  await play(page);
  await expect.poll(() => page.locator("video").evaluate(v => v.volume)).toBeCloseTo(0.1, 3);
  expect(await gain()).toBeCloseTo(0.4, 3);
  await expect.poll(() => page.locator("video").evaluate(v => v.volume)).toBeCloseTo(0.4, 3);
  expect(await gain()).toBeCloseTo(0.4, 3);
});

test("A2 · en YouTube la descripción sigue el control del reproductor, no el volumen normalizado del vídeo", async ({ page }) => {
  await waitReady(page);
  const gain = () => page.evaluate(() =>
    document.querySelector("#descriu-extension").shadowRoot.querySelector("audio").dataset.gain).then(Number);
  // Simula el control de volumen de YouTube: 40 % en pantalla, pero el <video> normalizado al 20 %.
  await page.evaluate(() => {
    const panel = document.createElement("div");
    panel.className = "ytp-volume-panel";
    panel.setAttribute("aria-valuenow", "40");
    document.body.append(panel);
  });
  await page.locator("video").evaluate(v => { v.volume = 0.2; });
  await expect.poll(gain).toBeCloseTo(0.4, 3);
  await page.evaluate(() => document.querySelector(".ytp-volume-panel").setAttribute("aria-valuenow", "70"));
  await expect.poll(gain).toBeCloseTo(0.7, 3);
  await page.locator("video").evaluate(v => { v.muted = true; });
  await expect.poll(gain).toBe(0);
  await page.locator("video").evaluate(v => { v.muted = false; });
  await expect.poll(gain).toBeCloseTo(0.7, 3);
  await seek(page, 1.7);
  await play(page);
  await expect.poll(() => page.locator("video").evaluate(v => v.volume)).toBeCloseTo(0.05, 3);
  expect(await gain()).toBeCloseTo(0.7, 3);
});

test.describe("Servidor configurable", () => {
  test.use({ flags: ["--port", "0"] });
  test("A3 · cambiar la URL conecta y reproduce audio sin recargar la página", async ({ page, browserSession, mock }) => {
    const options = await browserSession.ctx.newPage();
    await options.goto(browserSession.popupURL + "/src/options.html");
    await options.locator("#backend").fill(mock.origin);
    await options.locator("#backend").press("Tab");
    await options.close();
    await waitReady(page);
    await seek(page, 1.7);
    await play(page);
    await expect.poll(async () => (await starts(page)).length).toBe(1);
  });
});
