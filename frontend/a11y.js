/*
 * Descriu: utilitats d'accessibilitat compartides (landing i estudi).
 *
 *  - spoken(s): «65» -> «1 minut 5 segons», perquè un lector de pantalla no llegeixi «1:05» ni «[1:05]».
 *  - say(msg, {assertive}): UNA regió polida (role=status) i una d'assertiva (role=alert) per pàgina, sempre
 *    al DOM. Els missatges enviats a la vegada s'ajunten, i un de repetit es torna a llegir.
 *  - progressAnnouncer(): decideix quan val la pena anunciar un progrés (inici, cada 25 %, final).
 *  - isTextEntry(el): els camps on s'escriu: les dreceres d'una sola lletra no hi poden actuar.
 * Exportat com a mòdul (proves amb node) i com a global `DescriuA11y` (navegador).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DescriuA11y = api;
})(typeof self !== "undefined" ? self : this, function (root) {
  "use strict";

  const COALESCE_MS = 80;

  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

  /** 65 -> «1 minut 5 segons»; 0 -> «0 segons»; 3725 -> «1 hora 2 minuts 5 segons». */
  function spoken(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const parts = [];
    if (h) parts.push(plural(h, "hora", "hores"));
    if (m) parts.push(plural(m, "minut", "minuts"));
    if (s || !parts.length) parts.push(plural(s, "segon", "segons"));
    return parts.join(" ");
  }

  /** Valor llegible d'un lliscador de posició: «1 minut 5 segons de 2 minuts 20 segons». */
  const positionText = (t, d) => `${spoken(t)} de ${spoken(d)}`;

  /**
   * Anunci de progrés amb moderació: la primera crida, cada `step` de progrés i el 100 %.
   * `next(fraction)` retorna el percentatge a anunciar (0-100) o null.
   */
  function progressAnnouncer({ step = 0.25 } = {}) {
    let last = -1;
    return {
      next(fraction) {
        if (fraction == null || Number.isNaN(fraction)) return null;
        const f = Math.min(1, Math.max(0, fraction));
        const done = f >= 1 && last < 1;
        if (last < 0 || done || f - last >= step - 1e-9) {
          last = f;
          return Math.round(f * 100);
        }
        return null;
      },
      reset() { last = -1; },
    };
  }

  /** Camps on s'escriu text: no s'hi ha de segrestar cap tecla. */
  function isTextEntry(el) {
    if (!el || !el.tagName) return false;
    const tag = el.tagName.toLowerCase();
    if (tag === "textarea" || tag === "select" || el.isContentEditable) return true;
    if (tag !== "input") return false;
    return !["range", "checkbox", "radio", "button", "submit", "file"].includes((el.type || "").toLowerCase());
  }

  // --- Regions en viu (només al navegador) ---------------------------------------------------------
  const regions = {};
  let pending = { polite: [], assertive: [] };
  let timer = { polite: 0, assertive: 0 };

  function region(kind) {
    if (regions[kind] || typeof document === "undefined") return regions[kind] || null;
    const el = document.createElement("div");
    el.className = "visually-hidden";
    el.id = kind === "assertive" ? "live-alert" : "live-status";
    el.setAttribute("role", kind === "assertive" ? "alert" : "status");
    el.setAttribute("aria-live", kind);
    el.setAttribute("aria-atomic", "true");
    document.body.appendChild(el);
    regions[kind] = el;
    return el;
  }

  /** Anuncia un missatge a la regió polida (o assertiva per a errors). */
  function say(message, { assertive = false } = {}) {
    const kind = assertive ? "assertive" : "polite";
    const el = region(kind);
    if (!el || !message) return;
    pending[kind].push(message);
    if (timer[kind]) return;
    el.textContent = "";   // buida primer: així un missatge igual es torna a llegir
    timer[kind] = setTimeout(() => {
      el.textContent = pending[kind].join(" ");
      pending[kind] = [];
      timer[kind] = 0;
    }, COALESCE_MS);
  }

  if (typeof document !== "undefined") {
    const init = () => { region("polite"); region("assertive"); };
    if (document.body) init(); else document.addEventListener("DOMContentLoaded", init);
  }

  return { spoken, positionText, progressAnnouncer, isTextEntry, say };
});
