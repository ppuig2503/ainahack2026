/*
 * Descriu: càlcul de l'arrencada progressiva (funcions pures, sense DOM).
 *
 * El backend processa el vídeo per trossos mentre l'usuari el mira. Per no haver
 * d'aturar-se mai a esperar descripcions cal arrencar amb prou marge:
 *   r = segons de vídeo llestos per segon de rellotge.
 *   Si r < 1: B = max(MIN_START_BUFFER, (durada - posició) * (1 - r) + SAFETY).
 *   Si r >= 1: n'hi ha prou amb el primer tros (MIN_START_BUFFER).
 * Exportat com a mòdul (proves amb node) i com a global `DescriuStart` (navegador).
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DescriuStart = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const CONFIG = Object.freeze({
    MIN_START_BUFFER: 30,   // s: el primer tros
    SAFETY: 10,             // s de coixí quan r < 1
    RATE_MIN_WINDOW: 8,     // s de rellotge mínims per fiar-se de la velocitat mesurada
    STALL_AHEAD: 0.5,       // s: per sota d'això, la reproducció s'ha quedat sense descripcions
    EPS: 0.05,
  });

  const clamp = (x, lo, hi) => Math.min(Math.max(x, lo), hi);

  /** Segons llestos de manera contínua des de `t` i si arriben al final del vídeo. */
  function coverageAhead(ranges, t, duration) {
    const r = (ranges || []).find(([a, b]) => a <= t + CONFIG.EPS && t < b);
    if (!r) return { ahead: 0, end: false };
    return { ahead: r[1] - t, end: duration > 0 && r[1] >= duration - 0.5 };
  }

  /** Total de segons llestos (suma de tots els intervals). */
  function readyTotal(ranges) {
    return (ranges || []).reduce((sum, [a, b]) => sum + Math.max(0, b - a), 0);
  }

  /**
   * r = segons de vídeo llestos per segon de rellotge.
   * `samples`: [{t (ms), ready (s llestos en total)}] en ordre; `connectedMs`: quan es va obrir el flux.
   * Amb prou finestra (RATE_MIN_WINDOW) es mesura des de la primera mostra amb res llest (el primer
   * tros no compta, perquè el seu temps inclou la preparació); abans, estimació pessimista
   * llest / temps des de la connexió. Sense res llest: null.
   */
  function estimateRate(samples, connectedMs) {
    const withData = (samples || []).filter((s) => s.ready > 0);
    if (!withData.length) return null;
    const first = withData[0];
    const last = withData[withData.length - 1];
    const window = (last.t - first.t) / 1000;
    if (window >= CONFIG.RATE_MIN_WINDOW) return Math.max(0, (last.ready - first.ready) / window);
    const elapsed = (last.t - connectedMs) / 1000;
    return elapsed > 0 ? last.ready / elapsed : null;
  }

  /** Segons llestos necessaris per davant de `position` per arrencar sense aturar-se mai. */
  function startBuffer({ duration, position = 0, rate }) {
    const remaining = Math.max(0, duration - position);
    const first = Math.min(CONFIG.MIN_START_BUFFER, remaining);
    if (rate == null || rate >= 1) return first;
    return clamp(remaining * (1 - rate) + CONFIG.SAFETY, first, remaining);
  }

  /** Segons de rellotge fins a tenir `needed` per davant (null: no es pot saber). */
  function etaSeconds(needed, ahead, rate) {
    if (ahead >= needed) return 0;
    return rate > 0 ? Math.ceil((needed - ahead) / rate) : null;
  }

  /** Text de l'indicador: «Preparant: X s de Y s llestos · comença en ~Z s». */
  function progressText({ ahead, needed, eta, verb = "Preparant", tail = "comença" }) {
    const eta_ = eta == null ? "calculant…" : `~${eta} s`;
    return `${verb}: ${Math.floor(ahead)} s de ${Math.ceil(needed)} s llestos · ${tail} en ${eta_}`;
  }

  return { CONFIG, coverageAhead, readyTotal, estimateRate, startBuffer, etaSeconds, progressText };
});
