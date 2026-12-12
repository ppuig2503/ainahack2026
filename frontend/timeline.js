/*
 * Descriu: línia de temps de l'editor. Cada descripció és un botó (navegable amb el teclat) sobre una
 * regla de temps; sota hi ha el diàleg (només visual). No hi ha informació només per color: les pauses
 * van ratllades i amb la lletra P, els avisos amb «!» i el contorn discontinu, i cada bloc té etiqueta
 * completa per al lector de pantalla.
 */
(() => {
  "use strict";
  const E = window.DescriuEdit;

  /**
   * @param {HTMLElement} root  contenidor .tl (ja té .tl-scroll, .tl-inner, ...; vegeu estudi.html)
   * @param {{duration: () => number, onSelect: (id: string, edit: boolean) => void, onNudge: (id: string, delta: number) => void,
   *   onDelete: (id: string) => void, onSeek: (t: number) => void, onPlayhead: () => void,
   *   warning: (id: string) => string}} opts
   */
  function create(root, opts) {
    const scroll = root.querySelector(".tl-scroll");
    const inner = root.querySelector(".tl-inner");
    const ruler = root.querySelector(".tl-ruler");
    const speechLane = root.querySelector(".tl-speech");
    const adLane = root.querySelector(".tl-ads");
    const playhead = root.querySelector(".tl-playhead");
    let zoom = 1;
    let data = { segments: [], speech: [], selectedId: null, problems: new Set() };
    const pct = (t) => `${(t / Math.max(opts.duration(), 0.001)) * 100}%`;

    function renderRuler() {
      ruler.replaceChildren(...E.rulerTicks(opts.duration(), 10 * zoom).map(({ t, label }) => {
        const tick = document.createElement("span");
        tick.className = "tl-tick";
        tick.style.left = pct(t);
        tick.textContent = label;
        return tick;
      }));
    }

    function renderSpeech() {
      speechLane.replaceChildren(...data.speech.map(([a, b]) => {
        const block = document.createElement("span");
        block.className = "tl-speech-block";
        block.style.left = pct(a);
        block.style.width = pct(Math.max(0.1, b - a));
        return block;
      }));
    }

    function render(next) {
      data = { ...data, ...next };
      const hadFocus = adLane.contains(document.activeElement) ? document.activeElement.dataset.id : null;
      inner.style.width = `${zoom * 100}%`;
      const sorted = E.sorted(data.segments);
      const { lanes, count } = E.packLanes(sorted);
      adLane.style.setProperty("--lanes", count);
      const tabbable = data.selectedId && sorted.some((s) => s.id === data.selectedId) ? data.selectedId : (sorted[0] && sorted[0].id);
      adLane.replaceChildren(...sorted.map((seg, i) => {
        const li = document.createElement("li");
        li.className = "tl-item";
        const b = document.createElement("button");
        b.type = "button";
        b.className = "tl-seg";
        b.dataset.id = seg.id;
        if (seg.mode === "pause") b.classList.add("is-pause");
        const problem = data.problems.has(seg.id);
        if (problem) b.classList.add("has-problem");
        const selected = seg.id === data.selectedId;
        if (selected) { b.classList.add("is-selected"); b.setAttribute("aria-current", "true"); }
        b.tabIndex = seg.id === tabbable ? 0 : -1;
        li.style.left = pct(seg.start);
        li.style.width = pct(Math.max(seg.end - seg.start, 0.4));
        li.style.setProperty("--lane", lanes[seg.id]);
        const warning = problem && opts.warning ? opts.warning(seg.id) : "";
        b.setAttribute("aria-label", E.segmentLabel(seg, i, sorted.length) +
          (warning ? `. ${warning}` : problem ? ". Té un avís." : ""));
        const mark = document.createElement("span");
        mark.setAttribute("aria-hidden", "true");
        mark.textContent = `${seg.mode === "pause" ? "P" : ""}${i + 1}${problem ? "!" : ""}`;
        b.append(mark);
        li.append(b);
        return li;
      }));
      renderRuler();
      renderSpeech();
      if (hadFocus) focusSeg(hadFocus);
    }

    function focusSeg(id) {
      const el = adLane.querySelector(`[data-id="${CSS.escape(id)}"]`);
      if (!el) return;
      adLane.querySelectorAll(".tl-seg").forEach((b) => { b.tabIndex = b === el ? 0 : -1; });
      el.focus();
    }

    function setPlayhead(t) {
      playhead.style.left = pct(t);
    }

    function setZoom(z) {
      zoom = Math.min(16, Math.max(1, z));
      render({});
      const frac = parseFloat(playhead.style.left) / 100 || 0;
      scroll.scrollLeft = Math.max(0, frac * inner.scrollWidth - scroll.clientWidth / 2);
      return zoom;
    }

    adLane.addEventListener("keydown", (e) => {
      const btn = e.target.closest(".tl-seg");
      if (!btn) return;
      const id = btn.dataset.id;
      const all = [...adLane.querySelectorAll(".tl-seg")];
      const i = all.indexOf(btn);
      const left = e.key === "ArrowLeft";
      if (e.altKey && (left || e.key === "ArrowRight")) {
        e.preventDefault();
        opts.onNudge(id, (e.shiftKey ? E.CONFIG.NUDGE_BIG : E.CONFIG.NUDGE) * (left ? -1 : 1));
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key.toLowerCase() === "p" && !e.shiftKey) { e.preventDefault(); opts.onPlayhead(); return; }
      let target = null;
      if (left) target = all[Math.max(0, i - 1)];
      else if (e.key === "ArrowRight") target = all[Math.min(all.length - 1, i + 1)];
      else if (e.key === "Home") target = all[0];
      else if (e.key === "End") target = all[all.length - 1];
      if (target) { e.preventDefault(); focusSeg(target.dataset.id); return; }
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); opts.onSelect(id, true); }
      else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); opts.onDelete(id); }
    });
    adLane.addEventListener("click", (e) => {
      const btn = e.target.closest(".tl-seg");
      if (btn) opts.onSelect(btn.dataset.id, false);
    });
    // Clic en una zona buida de la regla o dels carrils: busca aquest instant al vídeo.
    inner.addEventListener("click", (e) => {
      if (e.target.closest(".tl-seg")) return;
      const r = inner.getBoundingClientRect();
      opts.onSeek(Math.min(Math.max(0, (e.clientX - r.left) / r.width), 1) * opts.duration());
    });

    return { render, setPlayhead, setZoom, focusSeg, get zoom() { return zoom; } };
  }

  window.DescriuTimeline = { create };
})();
