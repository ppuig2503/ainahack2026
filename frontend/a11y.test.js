// Proves de a11y.js: `node --test frontend/`
const test = require("node:test");
const assert = require("node:assert");
const A = require("./a11y.js");

test("els temps es diuen amb paraules", () => {
  assert.strictEqual(A.spoken(0), "0 segons");
  assert.strictEqual(A.spoken(1), "1 segon");
  assert.strictEqual(A.spoken(21), "21 segons");
  assert.strictEqual(A.spoken(65), "1 minut 5 segons");
  assert.strictEqual(A.spoken(140), "2 minuts 20 segons");
  assert.strictEqual(A.spoken(120), "2 minuts");
  assert.strictEqual(A.spoken(3725), "1 hora 2 minuts 5 segons");
  assert.strictEqual(A.spoken(-3), "0 segons");
  assert.strictEqual(A.spoken(NaN), "0 segons");
  assert.strictEqual(A.positionText(65, 140), "1 minut 5 segons de 2 minuts 20 segons");
});

test("el progrés només s'anuncia a l'inici, cada 25 % i al final", () => {
  const p = A.progressAnnouncer();
  const said = [0, 0.02, 0.1, 0.24, 0.26, 0.3, 0.5, 0.52, 0.76, 0.9, 0.99, 1, 1].map((f) => p.next(f)).filter((x) => x !== null);
  assert.deepStrictEqual(said, [0, 26, 52, 90, 100]);
  p.reset();
  assert.strictEqual(p.next(0.4), 40);
  assert.strictEqual(p.next(null), null);
});

test("els camps de text no deixen passar les dreceres", () => {
  const el = (tagName, type = "", extra = {}) => ({ tagName, type, ...extra });
  assert.strictEqual(A.isTextEntry(el("TEXTAREA")), true);
  assert.strictEqual(A.isTextEntry(el("INPUT", "text")), true);
  assert.strictEqual(A.isTextEntry(el("INPUT", "")), true);
  assert.strictEqual(A.isTextEntry(el("SELECT")), true);
  assert.strictEqual(A.isTextEntry(el("DIV", "", { isContentEditable: true })), true);
  assert.strictEqual(A.isTextEntry(el("INPUT", "range")), false);
  assert.strictEqual(A.isTextEntry(el("INPUT", "radio")), false);
  assert.strictEqual(A.isTextEntry(el("BUTTON")), false);
  assert.strictEqual(A.isTextEntry(null), false);
});
