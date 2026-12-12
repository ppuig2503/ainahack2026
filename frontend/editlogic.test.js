// Proves de editlogic.js: `node --test frontend/`
const test = require("node:test");
const assert = require("node:assert");
const E = require("./editlogic.js");

const seg = (id, start, end, mode = "duck", text = "Text") => ({ id, start, end, mode, text: { ca: text }, audio_url: `/media/x/${id}.wav`, confidence: 0.9 });

test("formats i anàlisi de temps", () => {
  assert.strictEqual(E.fmtClock(83.9), "1:23");
  assert.strictEqual(E.fmtPrecise(83.46), "1:23.4");
  assert.strictEqual(E.fmtPrecise(0), "0:00.0");
  assert.strictEqual(E.parseTime("1:23.4"), 83.4);
  assert.strictEqual(E.parseTime("1:23"), 83);
  assert.strictEqual(E.parseTime("83,5"), 83.5);
  assert.strictEqual(E.parseTime(" 7 "), 7);
  for (const bad of ["", "abc", "1:99", "-3", "1:2:3", "1.2.3", null]) assert.strictEqual(E.parseTime(bad), null, String(bad));
});

test("l'etiqueta del bloc és llegible per a un lector de pantalla", () => {
  assert.strictEqual(E.segmentLabel(seg("a", 21, 24, "duck", "Tots dos surten molt elegants."), 2),
    "Descripció 3, a 21 segons, atenuació: Tots dos surten molt elegants.");
  assert.strictEqual(E.segmentLabel(seg("a", 65, 66), 2, 12), "Descripció 3 de 12, a 1 minut 5 segons, atenuació: Text");
  assert.match(E.segmentLabel(seg("a", 5, 6, "pause"), 0), /^Descripció 1, a 5 segons, pausa: /);
  assert.ok(E.segmentLabel(seg("a", 1, 2, "duck", "x".repeat(300)), 0).endsWith("…"));
});

test("moure no muta i manté la durada; queda dins del vídeo", () => {
  const s = seg("a", 10, 12.5);
  const frozen = Object.freeze({ ...s });
  const m = E.nudge(frozen, 0.1, 60);
  assert.strictEqual(m.start, 10.1);
  assert.strictEqual(m.end, 12.6);
  assert.strictEqual(m.edited, true);
  assert.strictEqual(frozen.start, 10);
  assert.strictEqual(E.nudge(s, -50, 60).start, 0);
  assert.strictEqual(E.nudge(s, 100, 60).end, 60);          // duck: acaba al final del vídeo
  assert.ok(E.nudge(seg("p", 10, 14, "pause"), 100, 60).start > 59);  // pausa: pot passar del final
});

test("ids nous únics", () => {
  assert.strictEqual(E.nextId([]), "u1");
  assert.strictEqual(E.nextId([seg("u1", 0, 1), seg("u2", 1, 2)]), "u3");
  assert.strictEqual(E.nextId([seg("u2", 0, 1)]), "u1");
});

test("encaix amb el diàleg: mateix criteri que el backend", () => {
  const speech = [[2, 3], [5, 6]];
  assert.deepStrictEqual(E.fitReport(seg("a", 3.1, 4.6), speech), { fits: true, overlap: 0, suggestPause: false });
  const clash = E.fitReport(seg("a", 1.5, 2.5), speech);
  assert.deepStrictEqual(clash, { fits: false, overlap: 0.5, suggestPause: true });
  assert.strictEqual(E.fitReport(seg("a", 1.5, 2.5, "pause"), speech).fits, true);
  assert.strictEqual(E.fitReport(seg("a", 1.9, 2.1), speech).fits, true);  // dins de la tolerància de 0,2 s
});

test("superposicions entre descripcions i problemes", () => {
  const list = [seg("b", 5, 8), seg("a", 1, 4), seg("c", 7.5, 9)];
  assert.deepStrictEqual(E.overlappingAds(list), ["b"]);
  assert.strictEqual(E.problemFor(seg("b", 5, 8), list, []).code, "ad");
  assert.strictEqual(E.problemFor(seg("a", 1, 4), list, [[2, 3]]).code, "dialogue");
  assert.strictEqual(E.problemFor(seg("a", 1, 4), list, []), null);
});

test("files de la línia de temps: les superposades no es tapen", () => {
  const { lanes, count } = E.packLanes([seg("a", 0, 5), seg("b", 3, 6), seg("c", 6, 8)]);
  assert.deepStrictEqual(lanes, { a: 0, b: 1, c: 0 });
  assert.strictEqual(count, 2);
  assert.strictEqual(E.packLanes([]).count, 1);
});

test("regla del temps amb pas rodó", () => {
  const t = E.rulerTicks(120);
  assert.strictEqual(t[0].t, 0);
  assert.ok(t.length >= 5 && t.length <= 13);
  assert.strictEqual(t[1].t, 15);
  assert.deepStrictEqual(E.rulerTicks(0), []);
});

test("historial de desfer", () => {
  const h = E.createHistory(3);
  assert.strictEqual(h.pop(), null);
  for (let i = 0; i < 5; i++) h.push([i], `canvi ${i}`);
  assert.strictEqual(h.size, 3);
  assert.strictEqual(h.lastLabel, "canvi 4");
  assert.deepStrictEqual(h.pop().snapshot, [4]);
  assert.deepStrictEqual(h.pop().snapshot, [3]);
  h.clear();
  assert.strictEqual(h.size, 0);
});

test("la càrrega per desar només porta camps que accepta el backend", () => {
  const p = E.toPayload([seg("b", 5, 6), seg("a", 1, 2)], true);
  assert.strictEqual(p.initial, true);
  assert.deepStrictEqual(p.segments.map((s) => s.id), ["a", "b"]);
  assert.deepStrictEqual(Object.keys(p.segments[0]).sort(),
    ["audio_url", "confidence", "edited", "end", "id", "kind", "mode", "origin", "review", "start", "text"]);
});

test("segment nou", () => {
  const n = E.newSegment([seg("u1", 0, 1)], { start: 4, text: "Hola", mode: "duck", audio_url: "/media/x/e.wav", duration: 1.5 }, 60);
  assert.deepStrictEqual([n.id, n.start, n.end, n.origin, n.edited], ["u2", 4, 5.5, "user", true]);
  assert.strictEqual(E.newSegment([], { start: 99, text: "a", mode: "duck", audio_url: "u", duration: 2 }, 60).end, 60);
});
