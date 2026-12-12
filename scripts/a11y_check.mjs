#!/usr/bin/env node
/*
 * Comprobación de accesibilidad del frontend con Playwright + axe-core (sin CDN).
 *
 * Requisitos: un servidor en BASE (por defecto http://localhost:8012) arrancado con STREAM_OFFLINE=1 y un
 * CACHE_DIR de pruebas, y `playwright`, `axe-core` y `@axe-core/playwright` instalados (por ejemplo en un
 * directorio temporal: `npm install --no-save playwright axe-core @axe-core/playwright`; apúntalo con
 * A11Y_MODULES=/ruta/al/directorio). Un vídeo corto: A11Y_VIDEO=/ruta/a/video.mp4 (se genera con ffmpeg si falta).
 *
 *   node scripts/a11y_check.mjs axe        # violaciones axe en landing, formulario y editor
 *   node scripts/a11y_check.mjs keyboard   # recorrido solo con teclado (landing + estudio completo)
 *   node scripts/a11y_check.mjs contrast   # pares de color de la paleta, claro y oscuro
 *   node scripts/a11y_check.mjs reflow     # 320 px sin scroll horizontal y objetivos ≥ 24 px
 *   node scripts/a11y_check.mjs tree       # árbol de accesibilidad del editor (como lo leería un lector)
 *   node scripts/a11y_check.mjs            # las tres cosas
 */
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const modulesDir = process.env.A11Y_MODULES || process.cwd();
const require = createRequire(path.join(modulesDir, "package.json"));
const { chromium } = require("playwright");
const AxeBuilder = require("@axe-core/playwright").default || require("@axe-core/playwright");

const BASE = process.env.A11Y_BASE || "http://localhost:8012";
const modes = process.argv.slice(2).length ? process.argv.slice(2) : ["axe", "keyboard", "contrast", "reflow", "tree"];
let VIDEO = process.env.A11Y_VIDEO;
if (!VIDEO || !existsSync(VIDEO)) {
  VIDEO = path.join(mkdtempSync(path.join(tmpdir(), "a11y-")), "tiny.mp4");
  execFileSync("ffmpeg", ["-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=8:size=320x240:rate=10",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
    "-shortest", VIDEO]);
}

let failures = 0;
const check = (ok, what) => { console.log(`${ok ? "OK  " : "FAIL"} ${what}`); if (!ok) failures += 1; };

async function axe(page, label, { dark = false } = {}) {
  const res = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]).analyze();
  console.log(`\n== axe · ${label}${dark ? " (mode fosc)" : ""}: ${res.violations.length} violacions`);
  for (const v of res.violations) {
    console.log(`  [${v.impact}] ${v.id}: ${v.help} (${v.nodes.length})`);
    for (const n of v.nodes.slice(0, 3)) console.log(`      ${n.target.join(" ")}  ${(n.failureSummary || "").split("\n")[1] || ""}`);
  }
  return res.violations.length;
}

/** Sube el vídeo (el diálogo nativo de archivos no se puede manejar con teclado en Playwright) y abre el editor. */
async function reachEditor(page) {
  await page.goto(`${BASE}/estudi`);
  await page.setInputFiles("#file", VIDEO);
  await page.focus("#go");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#view-editor:not([hidden])", { timeout: 90000 });
  await page.waitForSelector(".tl-seg", { timeout: 15000 });
}

async function runAxe(browser) {
  let total = 0;
  for (const dark of [false, true]) {
    const ctx = await browser.newContext({ colorScheme: dark ? "dark" : "light", viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    await page.goto(`${BASE}/`);
    await page.waitForSelector("#video-choices input", { timeout: 10000 }).catch(() => {});
    total += await axe(page, "landing", { dark });
    await page.goto(`${BASE}/estudi`);
    total += await axe(page, "estudi · formulari", { dark });
    await page.setInputFiles("#file", VIDEO);
    await page.waitForSelector('#go[aria-disabled="false"]');
    await page.waitForTimeout(400);   // acaba la transició de colors del botó
    total += await axe(page, "estudi · formulari amb fitxer", { dark });
    await reachEditor(page);
    await page.click(".tl-seg");
    total += await axe(page, "estudi · editor", { dark });
    await ctx.close();
  }
  console.log(`\nTOTAL violacions axe: ${total}`);
  return total;
}

async function runTree(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  await reachEditor(page);
  await page.click(".tl-seg");
  console.log("\n== Arbre d'accessibilitat de l'editor\n" + await page.locator("body").ariaSnapshot());
  await ctx.close();
}

async function runKeyboard(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const tab = (n = 1) => page.keyboard.press("Tab").then(() => n > 1 ? tab(n - 1) : null);
  const focused = () => page.evaluate(() => {
    const e = document.activeElement;
    return e ? (e.id || e.getAttribute("aria-label") || e.textContent.trim().slice(0, 40) || e.tagName) : "";
  });
  const tabTo = async (selector, max = 80) => {
    for (let i = 0; i < max; i++) {
      if (await page.evaluate((s) => document.activeElement && document.activeElement.matches(s), selector)) return true;
      await page.keyboard.press("Tab");
    }
    return false;
  };

  // --- Landing: salta al contingut, tria vídeo, genera, reprodueix
  await page.goto(`${BASE}/`);
  await page.waitForSelector("#video-choices input");
  await page.keyboard.press("Tab");
  check(await page.evaluate(() => document.activeElement.className === "skip-link"), "landing: el primer Tab és l'enllaç «Salta al contingut»");
  await page.keyboard.press("Enter");
  check(await page.evaluate(() => location.hash === "#main"), "landing: l'enllaç de salt navega a #main");
  check(await tabTo("#video-choices input"), "landing: es pot arribar als vídeos amb Tab");
  check(await tabTo("#process-btn"), "landing: es pot arribar a «Genera l'audiodescripció»");
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => window.descriu && window.descriu.state.segments.length > 0, null, { timeout: 60000 }).catch(() => {});
  check(await tabTo("#play-btn"), "landing: es pot arribar al botó de reproduir");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(1500);
  const playing = await page.evaluate(() => !document.getElementById("video").paused || document.getElementById("video").currentTime > 0);
  check(playing, "landing: Enter sobre reprodueix el vídeo");
  const label = await page.getAttribute("#play-btn", "aria-label");
  check(/Pausa|Reprodueix/.test(label || ""), `landing: el botó de reproduir té nom accessible («${label}»)`);
  check(await tabTo("#seek"), "landing: la barra de posició rep el focus");
  await page.keyboard.press("ArrowRight");
  const vt = await page.getAttribute("#seek", "aria-valuetext");
  check(/segons? de/.test(vt || ""), `landing: aria-valuetext llegible («${vt}»)`);

  // --- Estudi complet amb teclat
  await page.goto(`${BASE}/estudi`);
  await page.setInputFiles("#file", VIDEO);
  check((await page.textContent("#file-name")).includes("tiny") || (await page.textContent("#file-name")).includes(".mp4"), "estudi: s'anuncia el nom del fitxer");
  check(await tabTo("#go"), "estudi: es pot arribar al botó «Descriu»");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#view-editor:not([hidden])", { timeout: 90000 });
  check((await page.title()).includes("Editor"), `estudi: títol de pàgina canvia a l'editor («${await page.title()}»)`);
  check(await tabTo(".tl-seg[tabindex='0']"), "editor: es pot arribar a la línia de temps amb Tab");
  const n0 = await page.locator(".tl-seg").count();
  await page.keyboard.press("Enter");
  check(await page.evaluate(() => !!document.querySelector(".seg.is-open")), "editor: Retorn obre l'edició d'una descripció");
  // Edita el text de la descripció oberta
  await page.focus(".seg.is-open textarea");
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.type("Una descripció editada amb el teclat.");
  await page.keyboard.press("ControlOrMeta+Enter");
  await page.waitForFunction(() => /editada amb el teclat/.test(document.querySelector(".seg.is-open .seg-excerpt").textContent));
  await page.waitForTimeout(800);
  check(await page.evaluate(() => /editada amb el teclat/.test(document.querySelector(".seg.is-open .seg-excerpt").textContent)), "editor: el text editat es manté");
  // Afegeix una descripció
  await page.focus("#new-text");
  await page.keyboard.type("Una descripció nova afegida.");
  await page.keyboard.press("ControlOrMeta+Enter");
  await page.waitForFunction((n) => document.querySelectorAll(".tl-seg").length === n + 1, n0, { timeout: 20000 }).catch(() => {});
  check((await page.locator(".tl-seg").count()) === n0 + 1, `editor: s'afegeix una descripció amb el teclat (${await page.textContent("#new-error")})`);
  check(await page.evaluate(() => document.activeElement.classList.contains("seg-head")), "editor: després d'afegir, el focus va a la nova descripció");
  // «P» a la línia de temps, Esc des de l'edició, esborrar amb Supr i recuperar amb Desfés
  await page.focus(".tl-seg[tabindex='0']");
  await page.keyboard.press("p");
  check(await page.evaluate(() => document.activeElement.classList.contains("tl-seg")), "editor: P porta el focus a la descripció més propera al cursor");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  check(await page.evaluate(() => document.activeElement.classList.contains("tl-seg")), "editor: Esc torna de l'edició a la línia de temps");
  const n1 = await page.locator(".tl-seg").count();
  await page.keyboard.press("Delete");
  check((await page.locator(".tl-seg").count()) === n1 - 1, "editor: Supr esborra la descripció");
  check(await page.evaluate(() => document.activeElement.classList.contains("seg-head") || document.activeElement.id === "new-text"), "editor: després d'esborrar, el focus va a un lloc raonable");
  await page.focus("#undo-btn");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(300);
  check((await page.locator(".tl-seg").count()) === n1, "editor: Desfés recupera la descripció");
  check(await page.evaluate(() => document.activeElement.classList.contains("seg-head")), "editor: després de desfer, el focus va a la descripció recuperada");
  // Exporta WebVTT
  await page.focus('[data-export="vtt"]');
  await page.keyboard.press("Enter");
  await page.waitForSelector("#dl-vtt-out a", { timeout: 30000 });
  check(true, "editor: el WebVTT es genera i apareix l'enllaç de descàrrega");
  check(await page.evaluate(() => document.activeElement.closest("#dl-vtt-out") !== null), "editor: el focus va a l'enllaç de descàrrega");
  await ctx.close();
}

// --- Contraste de los pares de color de la paleta (variables CSS), en claro y oscuro -----------------------
const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
  .reduce((acc, v, i) => acc + v * [0.2126, 0.7152, 0.0722][i], 0);
const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

async function runContrast(browser) {
  // [texto/elemento, primer plano, fondo, mínimo]: 4,5 texto normal, 3 texto grande y componentes de interfaz
  const PAIRS = [
    ["tinta sobre paper", "--ink", "--paper", 4.5], ["tinta sobre paper-2", "--ink", "--paper-2", 4.5],
    ["text secundari sobre paper", "--ink-2", "--paper", 4.5], ["text secundari sobre paper-2", "--ink-2", "--paper-2", 4.5],
    ["accent (codis de temps, errors) sobre paper", "--accent", "--paper", 4.5],
    ["accent sobre paper-2 (llista oberta)", "--accent", "--paper-2", 4.5],
    ["text sobre accent (blocs de la línia de temps)", "--on-accent", "--accent", 4.5],
    ["botó desactivat: text secundari sobre paper-2", "--ink-2", "--paper-2", 4.5],
    ["vora de camps i botons (ink sobre paper)", "--ink", "--paper", 3], ["bloc d'accent sobre paper (UI)", "--accent", "--paper", 3],
    ["bloc de diàleg (ink-2) sobre paper-2 (UI)", "--ink-2", "--paper-2", 3],
    ["text del reproductor", "--screen-ink", "--screen", 4.5], ["text secundari del reproductor", "--screen-ink-2", "--screen", 4.5],
    ["marcadors AD del reproductor (UI)", "--screen-accent", "--screen", 3],
  ];
  for (const dark of [false, true]) {
    const ctx = await browser.newContext({ colorScheme: dark ? "dark" : "light" });
    const page = await ctx.newPage();
    await page.goto(`${BASE}/`);
    const vars = await page.evaluate(() => {
      const cs = getComputedStyle(document.documentElement);
      const out = {};
      for (const n of ["--ink", "--ink-2", "--paper", "--paper-2", "--accent", "--on-accent", "--screen", "--screen-ink", "--screen-ink-2", "--screen-accent"]) out[n] = cs.getPropertyValue(n).trim();
      return out;
    });
    console.log(`\n== Contrast · ${dark ? "mode fosc" : "mode clar"}`);
    for (const [name, fg, bg, min] of PAIRS) {
      const r = ratio(rgb(vars[fg]), rgb(vars[bg]));
      check(r >= min, `${name}: ${r.toFixed(2)}:1 (mínim ${min})`);
    }
    await ctx.close();
  }
}

// --- Reflow a 320 px (sin scroll horizontal) y tamaño de objetivos ≥ 24 px --------------------------------
async function runReflow(browser) {
  const ctx = await browser.newContext({ viewport: { width: 320, height: 700 } });
  const page = await ctx.newPage();
  const overflow = () => page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
  const small = () => page.evaluate(() => [...document.querySelectorAll("button, a[href], input:not([type=hidden]), select, textarea, [role=slider]")]
    .filter((e) => e.offsetParent !== null || e.getClientRects().length)
    .filter((e) => !(e.closest("p, li, span.hint") && e.tagName === "A" && !e.classList.contains("btn")))
    .map((e) => ({ e, r: e.getBoundingClientRect() }))
    .filter(({ e, r }) => (r.width < 24 || r.height < 24) && r.width > 0 && !(e.type === "file") && getComputedStyle(e).opacity !== "0")
    .map(({ e, r }) => `${e.tagName.toLowerCase()}#${e.id || e.className} ${Math.round(r.width)}x${Math.round(r.height)}`));
  const pages = [["landing", `${BASE}/`], ["accessibilitat", `${BASE}/accessibilitat`], ["estudi", `${BASE}/estudi`]];
  for (const [name, url] of pages) {
    await page.goto(url);
    await page.waitForTimeout(500);
    const o = await overflow();
    check(o.sw <= o.cw, `reflow 320px · ${name}: sense scroll horitzontal (${o.sw} ≤ ${o.cw})`);
    const sm = await small();
    check(sm.length === 0, `objectius ≥ 24px · ${name}${sm.length ? ": " + sm.join(", ") : ""}`);
  }
  await reachEditor(page);
  await page.click(".tl-seg");
  const o = await overflow();
  check(o.sw <= o.cw, `reflow 320px · editor: sense scroll horitzontal (${o.sw} ≤ ${o.cw})`);
  const sm = await small();
  check(sm.length === 0, `objectius ≥ 24px · editor${sm.length ? ": " + sm.join(", ") : ""}`);
  await ctx.close();
}

const browser = await chromium.launch();
try {
  if (modes.includes("axe")) await runAxe(browser);
  if (modes.includes("keyboard")) await runKeyboard(browser);
  if (modes.includes("contrast")) await runContrast(browser);
  if (modes.includes("reflow")) await runReflow(browser);
  if (modes.includes("tree")) await runTree(browser);
} finally {
  await browser.close();
}
if (failures) { console.log(`\n${failures} comprovacions han fallat`); process.exit(1); }
