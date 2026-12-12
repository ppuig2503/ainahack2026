/*
 * Descriu: landing. L'únic element gràfic: una ona sintètica d'un vídeo, determinista (sense atzar real),
 * amb les descripcions col·locades als silencis. És decorativa (aria-hidden): el seu sentit va en el peu de figura, amb els instants dits amb paraules.
 */
(() => {
  "use strict";
  const svg = document.getElementById("wave-svg");
  if (!svg) return;

  const W = 1200, H = 140, MID = H / 2, BARS = 150, BAR_W = W / BARS;
  // Tram de diàleg: [inici, final) en barres. Entre ells, silencis on cap una AD.
  const SPEECH = [[0, 14], [20, 38], [47, 66], [73, 95], [103, 118], [125, 150]];
  const AD = [[14, 20, "0:03"], [38, 47, "0:21"], [66, 73, "0:34"], [95, 103, "0:52"], [118, 125, "1:06"]];

  // LCG amb llavor fixa: la mateixa ona a cada visita.
  let seed = 7;
  const rand = () => { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; };

  const inRange = (i, list) => list.find(([a, b]) => i >= a && i < b);
  const parts = [];
  for (let i = 0; i < BARS; i++) {
    const x = i * BAR_W + BAR_W * 0.2;
    const w = BAR_W * 0.6;
    if (inRange(i, SPEECH)) {
      const h = 14 + Math.pow(rand(), 1.6) * 92;
      parts.push(`<rect x="${x.toFixed(1)}" y="${(MID - h / 2).toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" fill="currentColor"/>`);
    } else if (!inRange(i, AD)) {
      parts.push(`<rect x="${x.toFixed(1)}" y="${MID - 1}" width="${w.toFixed(1)}" height="2" fill="currentColor"/>`);
    }
  }
  const ads = AD.map(([a, b, tc]) => {
    const x = a * BAR_W, w = (b - a) * BAR_W - BAR_W * 0.4;
    return `<rect x="${x.toFixed(1)}" y="${MID - 30}" width="${w.toFixed(1)}" height="60" fill="var(--accent)"/>`;
  });
  // Els codis de temps són HTML (no SVG): el dibuix s'estira sense deformar el text.
  const tcs = document.getElementById("wave-tcs");
  if (tcs) {
    tcs.innerHTML = AD.map(([a, , tc]) => `<span class="tc" style="left:${((a * BAR_W) / W * 100).toFixed(2)}%">[${tc}]</span>`).join("");
  }
  const desc = document.getElementById("wave-desc");
  const A = window.DescriuA11y;
  if (desc && A) {
    const secs = AD.map(([, , tc]) => { const [m, s] = tc.split(":").map(Number); return A.spoken(m * 60 + s); });
    desc.textContent = `Les descripcions (en vermell) entren als silencis: aquí n'hi ha ${AD.length}, a ${secs.slice(0, -1).join(", ")} i ${secs[secs.length - 1]}.`;
  }
  svg.innerHTML = `<line x1="0" x2="${W}" y1="${MID}" y2="${MID}" stroke="currentColor" stroke-opacity=".25"/>${parts.join("")}${ads.join("")}`;
})();
