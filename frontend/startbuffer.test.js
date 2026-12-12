// Proves de startbuffer.js: `node --test frontend/`
const test = require("node:test");
const assert = require("node:assert");
const S = require("./startbuffer.js");

test("r >= 1 només demana el primer tros", () => {
  assert.strictEqual(S.startBuffer({ duration: 180, position: 0, rate: 1.5 }), 30);
});
test("vídeo més curt que el primer tros", () => {
  assert.strictEqual(S.startBuffer({ duration: 20, position: 0, rate: 0.5 }), 20);
});
test("r < 1: (durada - posició) * (1 - r) + coixí", () => {
  assert.strictEqual(S.startBuffer({ duration: 180, position: 0, rate: 0.5 }), 100);
  assert.strictEqual(S.startBuffer({ duration: 180, position: 60, rate: 0.5 }), 70);
});
test("mai demana més del que queda ni menys del primer tros", () => {
  assert.strictEqual(S.startBuffer({ duration: 180, position: 0, rate: 0.01 }), 180);
  assert.strictEqual(S.startBuffer({ duration: 180, position: 0, rate: 0.95 }), 30);
});
test("velocitat desconeguda: primer tros", () => {
  assert.strictEqual(S.startBuffer({ duration: 180, position: 0, rate: null }), 30);
});
test("cobertura contínua i final", () => {
  const ranges = [[0, 60], [90, 180]];
  assert.deepStrictEqual(S.coverageAhead(ranges, 10, 180), { ahead: 50, end: false });
  assert.deepStrictEqual(S.coverageAhead(ranges, 60, 180), { ahead: 0, end: false });
  assert.deepStrictEqual(S.coverageAhead(ranges, 100, 180), { ahead: 80, end: true });
});
test("estimació de velocitat: pessimista i amb finestra", () => {
  assert.strictEqual(S.estimateRate([], 0), null);
  assert.strictEqual(S.estimateRate([{ t: 20000, ready: 30 }], 0), 1.5);
  const samples = [{ t: 20000, ready: 30 }, { t: 40000, ready: 90 }];
  assert.strictEqual(S.estimateRate(samples, 0), 3);
});
test("eta i text", () => {
  assert.strictEqual(S.etaSeconds(100, 30, 0.5), 140);
  assert.strictEqual(S.etaSeconds(100, 30, 0), null);
  assert.strictEqual(S.etaSeconds(30, 30, 1), 0);
  assert.match(S.progressText({ ahead: 12.7, needed: 29.1, eta: 5 }), /^Preparant: 12 s de 30 s llestos · comença en ~5 s$/);
});
