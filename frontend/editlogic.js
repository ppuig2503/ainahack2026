/*
 * Descriu: lògica pura de l'editor de l'estudi (sense DOM). Totes les funcions retornen valors nous i
 * no modifiquen mai els seus arguments (els segments són immutables). Exportat com a mòdul (proves
 * amb node) i com a global `DescriuEdit` (navegador).
 */
(function (root, factory) {
  const A11y = typeof module === "object" && module.exports ? require("./a11y.js") : root.DescriuA11y;
  const api = factory(A11y);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DescriuEdit = api;
})(typeof self !== "undefined" ? self : this, function (A11y) {
  "use strict";

  const CONFIG = Object.freeze({
    NUDGE: 0.1,            // s: pas fi
    NUDGE_BIG: 1,          // s: pas gros (Maj)
    DUCK_TOLERANCE: 0.2,   // s de diàleg que es tolera sota una descripció atenuada (com al backend)
    UNDO_LIMIT: 50,
    MIN_LENGTH: 0.3,       // s
    LABEL_TEXT_MAX: 90,
  });

  const round = (x, n = 2) => Math.round(x * 10 ** n) / 10 ** n;
  const clamp = (x, lo, hi) => Math.min(Math.max(x, lo), hi);

  /** 83.4 -> «1:23» */
  function fmtClock(s) {
    s = Math.max(0, Math.floor(s || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  /** 83.46 -> «1:23.4» (dècimes, sense arrodonir cap amunt). */
  function fmtPrecise(s) {
    s = Math.max(0, s || 0);
    const tenths = Math.floor(s * 10 + 1e-6);
    return `${Math.floor(tenths / 600)}:${String(Math.floor((tenths % 600) / 10)).padStart(2, "0")}.${tenths % 10}`;
  }

  /** «1:23.4», «1:23», «83,4», «83» -> segons; null si no és un temps. */
  function parseTime(text) {
    const t = String(text == null ? "" : text).trim().replace(",", ".");
    const m = /^(?:(\d{1,3}):)?(\d{1,5})(?:\.(\d{1,3}))?$/.exec(t);
    if (!m) return null;
    const mins = m[1] ? Number(m[1]) : 0;
    const secs = Number(m[2]) + (m[3] ? Number(`0.${m[3]}`) : 0);
    if (m[1] && Number(m[2]) >= 60) return null;
    return round(mins * 60 + secs, 3);
  }

  const modeName = (mode) => (mode === "pause" ? "pausa" : "atenuació");
  const lengthOf = (seg) => Math.max(0, seg.end - seg.start);

  /** Etiqueta per al lector de pantalla: «Descripció 3 de 12, a 21 segons, atenuació: Tots dos surten…». */
  function segmentLabel(seg, index, total) {
    const text = (seg.text && seg.text.ca) || "";
    const short = text.length > CONFIG.LABEL_TEXT_MAX ? `${text.slice(0, CONFIG.LABEL_TEXT_MAX - 1).trimEnd()}…` : text;
    const of = total ? ` de ${total}` : "";
    return `Descripció ${index + 1}${of}, a ${A11y.spoken(seg.start)}, ${modeName(seg.mode)}: ${short}`;
  }

  /** Mou la descripció (inici i final junts) sense sortir del vídeo; una pausa pot passar del final. */
  function moveTo(seg, start, duration) {
    const len = lengthOf(seg);
    const max = seg.mode === "pause" ? Math.max(0, duration - 0.05) : Math.max(0, duration - len);
    const s = round(clamp(start, 0, max), 3);
    return { ...seg, start: s, end: round(s + len, 3), edited: true };
  }

  const nudge = (seg, delta, duration) => moveTo(seg, seg.start + delta, duration);

  const byStart = (a, b) => a.start - b.start || String(a.id).localeCompare(String(b.id));
  const sorted = (segments) => [...segments].sort(byStart);

  /** Id nou i únic («u1», «u2»…) per a una descripció afegida pel creador. */
  function nextId(segments) {
    const used = new Set(segments.map((s) => s.id));
    let n = 1;
    while (used.has(`u${n}`)) n += 1;
    return `u${n}`;
  }

  function overlapSeconds(start, end, speech) {
    return (speech || []).reduce((sum, [a, b]) => sum + Math.max(0, Math.min(end, b) - Math.max(start, a)), 0);
  }

  /** Mateix criteri que `studio.fit_report` del backend. */
  function fitReport(seg, speech) {
    const overlap = seg.mode === "duck" ? overlapSeconds(seg.start, seg.end, speech) : 0;
    const fits = overlap <= CONFIG.DUCK_TOLERANCE;
    return { fits, overlap: round(overlap, 2), suggestPause: seg.mode === "duck" && !fits };
  }

  /** Índexs (en la llista ordenada) de les descripcions que pisen la següent. */
  function overlappingAds(segments) {
    const list = sorted(segments);
    return list.flatMap((s, i) => (i + 1 < list.length && s.end > list[i + 1].start + 0.05 ? [s.id] : []));
  }

  /** Descripció d'un problema per a una descripció, o null si va bé. */
  function problemFor(seg, segments, speech) {
    const fit = fitReport(seg, speech);
    if (!fit.fits) return { code: "dialogue", overlap: fit.overlap, suggestPause: true };
    if (overlappingAds(segments).includes(seg.id)) return { code: "ad", overlap: 0, suggestPause: false };
    return null;
  }

  /** Reparteix les descripcions en files perquè les que se superposen no es tapin. */
  function packLanes(segments) {
    const ends = [];
    const lanes = {};
    for (const s of sorted(segments)) {
      let lane = ends.findIndex((e) => e <= s.start + 0.01);
      if (lane < 0) { lane = ends.length; ends.push(0); }
      ends[lane] = Math.max(s.end, s.start + 0.5);
      lanes[s.id] = lane;
    }
    return { lanes, count: Math.max(1, ends.length) };
  }

  /** Marques de la regla del temps: un pas «rodó» que deixi unes 8-12 marques. */
  function rulerTicks(duration, target = 10) {
    if (!(duration > 0)) return [];
    const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
    const step = steps.find((s) => duration / s <= target) || steps[steps.length - 1];
    const ticks = [];
    for (let t = 0; t <= duration + 1e-6; t += step) ticks.push({ t, label: fmtClock(t) });
    return ticks;
  }

  /** Pila de desfer: guarda instantànies de la llista de segments. */
  function createHistory(limit = CONFIG.UNDO_LIMIT) {
    let stack = [];
    return {
      push(snapshot, label = "") { stack = [...stack, { snapshot, label }].slice(-limit); },
      pop() {
        if (!stack.length) return null;
        const last = stack[stack.length - 1];
        stack = stack.slice(0, -1);
        return last;
      },
      get size() { return stack.length; },
      get lastLabel() { return stack.length ? stack[stack.length - 1].label : ""; },
      clear() { stack = []; },
    };
  }

  /** Cos del PUT /studio/<id>/manifest: només els camps que accepta el backend. */
  function toPayload(segments, initial = false) {
    return {
      initial,
      segments: sorted(segments).map((s) => ({
        id: s.id, kind: "ad", start: s.start, end: s.end, text: { ca: s.text.ca }, audio_url: s.audio_url,
        confidence: s.confidence == null ? 1 : s.confidence, review: !!s.review, mode: s.mode,
        origin: s.origin || "engine", edited: !!s.edited,
      })),
    };
  }

  /** Segment nou del creador, amb l'àudio ja sintetitzat. */
  function newSegment(segments, { start, text, mode, audio_url, duration }, videoDuration) {
    const len = Math.max(CONFIG.MIN_LENGTH, duration);
    const s = round(clamp(start, 0, Math.max(0, videoDuration - (mode === "pause" ? 0.05 : len))), 3);
    return {
      id: nextId(segments), kind: "ad", start: s, end: round(s + len, 3), text: { ca: text }, audio_url,
      confidence: 1, review: false, mode, origin: "user", edited: true,
    };
  }

  const formatSeconds = (s) => `${round(s, 1).toLocaleString("ca")} s`;

  return { CONFIG, fmtClock, fmtPrecise, parseTime, segmentLabel, moveTo, nudge, sorted, nextId, fitReport,
           overlappingAds, problemFor, packLanes, rulerTicks, createHistory, toPayload, newSegment, lengthOf,
           modeName, formatSeconds, spoken: A11y.spoken };
});
