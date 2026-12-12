/*
 * Descriu: editor de l'estudi. Vídeo + línia de temps + llista de descripcions editables.
 *
 * L'estat (llista de segments) viu aquí; el reproductor (player.js) només els locuta. Cada canvi:
 *   desfer (instantània) -> estat nou -> reproductor + llista + línia de temps -> desat al servidor (debounce).
 * Els textos canviats es tornen a sintetitzar amb Matxa (POST /studio/<id>/synthesize).
 */
(() => {
  "use strict";
  const E = window.DescriuEdit;
  const Api = window.DescriuApi;
  const $ = (id) => document.getElementById(id);
  const SAVE_DELAY_MS = 700;

  const S = {
    project: null, segments: [], speech: [], selectedId: null, drafts: new Map(), busy: new Map(),
    history: E.createHistory(), saveTimer: 0, saveState: "saved", saving: null, token: 0, timeline: null,
  };
  const video = $("video");
  const duration = () => video.duration || (S.project && S.project.duration) || 0;
  const find = (id) => S.segments.find((s) => s.id === id);
  const fmt1 = (s) => String(Math.round(s * 10) / 10).replace(".", ",");

  // --- Missatges per a lectors de pantalla ---------------------------------------------------
  // Una sola regió polida per pàgina (a11y.js); els errors, a l'assertiva.
  const A11y = window.DescriuA11y;
  const say = (message, opts) => A11y.say(message, opts);

  // --- Estat i canvis -------------------------------------------------------------------------
  function problemsOf() {
    return new Set(S.segments.filter((s) => E.problemFor(s, S.segments, S.speech)).map((s) => s.id));
  }

  function setSegments(next) {
    S.segments = E.sorted(next);
    window.descriu.setSegments(S.segments);
    renderAll();
  }

  function commit(next, label, message) {
    S.history.push(S.segments, label);
    setSegments(next);
    scheduleSave();
    if (message) say(message);
  }

  function undo() {
    const last = S.history.pop();
    if (!last) return say("No hi ha res per desfer.");
    const before = new Set(S.segments.map((s) => s.id));
    const restored = last.snapshot.find((s) => !before.has(s.id));
    S.drafts.clear();
    if (restored) S.selectedId = restored.id;
    setSegments(last.snapshot);
    scheduleSave();
    say(`Desfet: ${last.label || "últim canvi"}.${restored ? ` Descripció recuperada a ${A11y.spoken(restored.start)}.` : ""}`);
    // Si ha tornat una descripció, el focus hi va; si no, es queda al botó «Desfés» (que no es desactiva de veritat).
    if (restored) focusItem(restored.id);
  }

  // --- Desat ---------------------------------------------------------------------------------
  function setSaveState(state, detail = "") {
    S.saveState = state;
    const el = $("save-state");
    el.dataset.state = state;
    el.textContent = { saved: "Desat", pending: "Canvis sense desar…", saving: "Desant…",
                       error: `No s'ha pogut desar: ${detail}` }[state];
  }

  function scheduleSave() {
    setSaveState("pending");
    clearTimeout(S.saveTimer);
    S.saveTimer = setTimeout(save, SAVE_DELAY_MS);
  }

  async function save() {
    clearTimeout(S.saveTimer);
    if (S.saving) await S.saving.catch(() => {});
    if (S.saveState === "saved") return;
    setSaveState("saving");
    const sent = S.segments;
    S.saving = Api.saveManifest(S.project.video_id, E.toPayload(sent));
    try {
      await S.saving;
      if (S.segments === sent) setSaveState("saved");
    } catch (err) {
      setSaveState("error", err.message);
      say(`No s'han pogut desar els canvis: ${err.message}`, { assertive: true });
    } finally {
      S.saving = null;
    }
  }

  // --- Accions sobre les descripcions ---------------------------------------------------------
  function replace(id, patch) {
    return S.segments.map((s) => (s.id === id ? { ...s, ...patch } : s));
  }

  function moveSegment(id, start, label) {
    const seg = find(id);
    if (!seg) return;
    const moved = E.moveTo(seg, start, duration());
    if (moved.start === seg.start) return say(`La descripció ja és a ${E.fmtPrecise(seg.start)}.`);
    commit(replace(id, moved), label, `Descripció a ${E.fmtPrecise(moved.start)}.`);
    announceProblem(moved.id);
  }

  function nudge(id, delta, fromTimeline = false) {
    const seg = find(id);
    if (seg) moveSegment(id, seg.start + delta, `Moure ${E.fmtPrecise(seg.start)}`);
    if (fromTimeline && S.timeline) S.timeline.focusSeg(id);   // des dels botons del panell, el focus no es mou
  }

  function announceProblem(id) {
    const seg = find(id);
    const p = seg && E.problemFor(seg, S.segments, S.speech);
    if (p && p.code === "dialogue") say(`Atenció: trepitja ${fmt1(p.overlap)} s de diàleg. Prova el mode pausa.`);
    else if (p) say("Atenció: se superposa amb la descripció següent.");
  }

  function setMode(id, mode) {
    const seg = find(id);
    if (!seg || seg.mode === mode) return;
    commit(replace(id, { mode, edited: true }), "Canvi de mode", `Mode: ${E.modeName(mode)}.`);
    announceProblem(id);
  }

  async function applyText(id, raw) {
    const seg = find(id);
    const text = raw.replace(/\s+/g, " ").trim();
    if (!seg || text === seg.text.ca) { S.drafts.delete(id); return updateItem(id); }
    if (!text) { S.drafts.delete(id); updateItem(id); return say("El text no pot quedar buit; s'ha recuperat l'anterior."); }
    const token = ++S.token;
    S.busy.set(id, token);
    S.drafts.set(id, text);
    updateItem(id);
    say("Sintetitzant la veu…");
    try {
      const r = await Api.synthesize(S.project.video_id, { text, start: seg.start, mode: seg.mode });
      if (S.busy.get(id) !== token) return;
      S.busy.delete(id);
      S.drafts.delete(id);
      const cur = find(id);
      if (!cur) return;
      const end = cur.mode === "pause" ? cur.start + r.duration : Math.min(cur.start + r.duration, duration());
      commit(replace(id, { text: { ca: r.text }, audio_url: r.audio_url, end: Math.round(end * 1000) / 1000,
                           edited: true, review: false }), "Canvi de text",
             r.fits ? "Veu actualitzada. Encaixa bé." : "Veu actualitzada, però trepitja el diàleg. Prova el mode pausa.");
    } catch (err) {
      if (S.busy.get(id) === token) S.busy.delete(id);
      updateItem(id);
      say(`No s'ha pogut sintetitzar: ${err.message} El text no s'ha aplicat.`, { assertive: true });
    }
  }

  function remove(id) {
    const i = E.sorted(S.segments).findIndex((s) => s.id === id);
    if (i < 0) return;
    commit(S.segments.filter((s) => s.id !== id), "Esborrar descripció",
           "Descripció esborrada. Prem Desfés o Control Z per recuperar-la.");
    if (S.selectedId === id) S.selectedId = null;
    const next = E.sorted(S.segments)[Math.min(i, S.segments.length - 1)];
    if (next) focusItem(next.id); else $("new-text").focus();
  }

  async function addSegment(event) {
    event.preventDefault();
    const text = $("new-text").value.replace(/\s+/g, " ").trim();
    const mode = document.querySelector('input[name="new-mode"]:checked').value;
    const err = $("new-error");
    const field = $("new-text");
    const button = $("new-add");
    if (button.getAttribute("aria-busy") === "true") return;
    err.textContent = "";
    field.removeAttribute("aria-invalid");
    if (!text) {
      err.textContent = "Error: escriu el text de la descripció.";
      field.setAttribute("aria-invalid", "true");
      return field.focus();
    }
    const start = video.currentTime;
    button.setAttribute("aria-busy", "true");
    button.setAttribute("aria-disabled", "true");
    say("Sintetitzant la veu…");
    try {
      const r = await Api.synthesize(S.project.video_id, { text, start, mode });
      const seg = E.newSegment(S.segments, { start, text: r.text, mode, audio_url: r.audio_url, duration: r.duration }, duration());
      commit([...S.segments, seg], "Afegir descripció",
             `Descripció afegida a ${E.fmtPrecise(seg.start)}.${r.fits ? "" : " Atenció: trepitja el diàleg; prova el mode pausa."}`);
      $("new-text").value = "";
      select(seg.id, { seek: false });
      focusItem(seg.id);
    } catch (e) {
      err.textContent = `Error: ${e.message}`;
    } finally {
      button.removeAttribute("aria-busy");
      button.removeAttribute("aria-disabled");
    }
  }

  function select(id, { seek = true, edit = false } = {}) {
    S.selectedId = id;
    const seg = find(id);
    if (seg && seek) video.currentTime = seg.start;
    renderAll();
    if (edit && seg) {
      // Amb teclat, obrir una descripció porta el focus al seu text i ho diu.
      const i = E.sorted(S.segments).findIndex((s) => s.id === id);
      const ta = list.querySelector(`[data-id="${CSS.escape(id)}"] textarea`);
      if (ta) ta.focus();
      say(`Editant la descripció ${i + 1} de ${S.segments.length}, a ${A11y.spoken(seg.start)}. Esc torna a la línia de temps.`);
    }
  }

  // --- Llista de descripcions ------------------------------------------------------------------
  const list = $("seg-list");
  const el = (tag, attrs = {}, ...kids) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else node.setAttribute(k, v);
    }
    node.append(...kids);
    return node;
  };

  const choice = (name, value, labelText, hintText, onChange) => {
    const id = `${name}-${value}`;
    const input = el("input", { type: "radio", id, name, value, "aria-describedby": `${id}-d` });
    input.addEventListener("change", onChange);
    return el("div", { class: "choice mini" }, input, el("label", { for: id, text: labelText }),
              el("span", { id: `${id}-d`, class: "choice-desc", text: hintText }));
  };

  function buildItem(seg) {
    const id = seg.id;
    const uid = `s-${id.replace(/[^\w-]/g, "_")}`;
    const head = el("button", { type: "button", class: "seg-head", id: `${uid}-head`, "aria-controls": `${uid}-body` });
    // El nom del botó surt del seu contingut (text sencer i el que es veu): ordre, instant, text, mode.
    head.append(el("span", { class: "visually-hidden seg-order" }), el("span", { class: "tc seg-tc", "aria-hidden": "true" }),
                el("span", { class: "seg-excerpt" }), el("span", { class: "seg-chips" }));
    head.addEventListener("click", () => select(id, { seek: true, edit: true }));

    const time = el("input", { type: "text", id: `${uid}-t`, class: "mono-input seg-time", inputmode: "decimal", autocomplete: "off",
                               size: "7", "aria-describedby": `${uid}-t-h ${uid}-t-e` });
    time.addEventListener("change", () => {
      const t = E.parseTime(time.value);
      const cur = find(id);
      const err = body.querySelector(".seg-time-error");
      if (t == null) {
        err.textContent = "Error: no entenc el temps. Escriu-lo com 1:23.4 o 83,4.";
        time.setAttribute("aria-invalid", "true");
        say(err.textContent, { assertive: true });
        return;
      }
      err.textContent = "";
      time.removeAttribute("aria-invalid");
      if (cur) moveSegment(id, t, `Moure ${E.fmtPrecise(cur.start)}`);
      updateItem(id);
    });
    // Text visible curt; el nom accessible diu «segons» sencer (i conté el text visible).
    const nudgeBtn = (act, word, delta) => {
      const b = el("button", { type: "button", class: "btn btn-small", "data-act": act, "aria-label": `${word} 0,1 segons` },
                   `${word} 0,1 s`);
      b.addEventListener("click", () => nudge(id, delta));
      return b;
    };
    const minus = nudgeBtn("back", "Endarrereix", -E.CONFIG.NUDGE);
    const plus = nudgeBtn("fwd", "Avança", E.CONFIG.NUDGE);

    const text = el("textarea", { id: `${uid}-x`, rows: "3", maxlength: "400", "aria-describedby": `${uid}-x-h` });
    text.addEventListener("change", () => applyText(id, text.value));
    text.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); applyText(id, text.value); }
    });

    const modes = el("fieldset", { class: "seg-mode" }, el("legend", { class: "label", text: "Com s'insereix" }));
    modes.append(choice(`${uid}-m`, "duck", "Atenuació", "el so del vídeo baixa", () => setMode(id, "duck")),
                 choice(`${uid}-m`, "pause", "Pausa", "el vídeo s'atura", () => setMode(id, "pause")));

    const state = el("p", { class: "seg-state" });
    const toPause = el("button", { type: "button", class: "btn btn-small", "data-act": "to-pause", text: "Canvia a pausa" });
    toPause.addEventListener("click", () => setMode(id, "pause"));
    const listen = el("button", { type: "button", class: "btn btn-small", "data-act": "listen", text: "Escolta la veu", "aria-describedby": `${uid}-l-h` });
    listen.addEventListener("click", () => { const s = find(id); if (s) window.descriu.previewVoice(s); });
    const inVideo = el("button", { type: "button", class: "btn btn-small", "data-act": "context", text: "Mira-ho al vídeo", "aria-describedby": `${uid}-l-h` });
    inVideo.addEventListener("click", () => { const s = find(id); if (s) window.descriu.previewInContext(s); });
    const del = el("button", { type: "button", class: "btn btn-small btn-danger", "data-act": "delete", text: "Esborra", "aria-describedby": `${uid}-d-h` });
    del.addEventListener("click", () => remove(id));

    const body = el("div", { class: "seg-body", id: `${uid}-body`, role: "group" },
      el("div", { class: "field" }, el("label", { for: `${uid}-x`, text: "Text de la descripció" }), text,
         el("p", { id: `${uid}-x-h`, class: "hint", text: "S'aplica en sortir del camp o amb Control + Intro, i la veu es torna a sintetitzar." })),
      el("div", { class: "seg-timing" }, el("label", { for: `${uid}-t`, text: "Inici" }), time, minus, plus,
         el("p", { id: `${uid}-t-h`, class: "hint seg-time-hint", text: "Format minuts:segons, per exemple 1:23.4, o només segons, com 83,4." }),
         el("p", { id: `${uid}-t-e`, class: "form-error seg-time-error" })),
      modes, state, toPause,
      el("div", { class: "seg-actions" }, listen, inVideo, del),
      el("p", { id: `${uid}-l-h`, class: "visually-hidden", text: "Escolta la veu només reprodueix la descripció, sense vídeo. Mira-ho al vídeo comença tres segons abans." }),
      el("p", { id: `${uid}-d-h`, class: "visually-hidden", text: "Es pot desfer amb el botó Desfés." }));
    body.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.defaultPrevented) { e.preventDefault(); if (S.timeline) S.timeline.focusSeg(id); }
    });
    return el("li", { class: "seg", "data-id": id }, head, body);
  }

  function describeState(seg) {
    if (S.busy.has(seg.id)) return { text: "Sintetitzant la veu amb Matxa…", warn: false };
    const p = E.problemFor(seg, S.segments, S.speech);
    if (!p) return { text: seg.mode === "pause" ? "Pausa: el vídeo s'atura mentre sona la veu." : "Encaixa: no trepitja cap diàleg.", warn: false };
    if (p.code === "dialogue") return { text: `Avís: trepitja ${fmt1(p.overlap)} s de diàleg. Una pausa no el tapa.`, warn: true, pause: true };
    return { text: "Avís: se superposa amb la descripció següent. Mou-la o escurça el text.", warn: true };
  }

  function updateItem(idOrLi) {
    const li = typeof idOrLi === "string" ? list.querySelector(`[data-id="${CSS.escape(idOrLi)}"]`) : idOrLi;
    if (!li) return;
    const seg = find(li.dataset.id);
    if (!seg) return;
    const i = E.sorted(S.segments).findIndex((s) => s.id === seg.id);
    const open = S.selectedId === seg.id;
    const head = li.querySelector(".seg-head");
    const body = li.querySelector(".seg-body");
    const draft = S.drafts.get(seg.id);
    head.setAttribute("aria-expanded", String(open));
    head.querySelector(".seg-order").textContent = `Descripció ${i + 1} de ${S.segments.length}, a ${A11y.spoken(seg.start)}. `;
    body.setAttribute("aria-label", `Edició de la descripció ${i + 1} de ${S.segments.length}`);
    head.querySelector(".seg-tc").textContent = `[${E.fmtClock(seg.start)}]`;
    head.querySelector(".seg-excerpt").textContent = draft || seg.text.ca;
    const state = describeState(seg);
    head.querySelector(".seg-chips").textContent = `${E.modeName(seg.mode)}${state.warn ? " · avís" : ""}`;
    li.classList.toggle("is-open", open);
    li.classList.toggle("has-problem", state.warn);
    body.hidden = !open;
    const ta = body.querySelector("textarea");
    if (document.activeElement !== ta) ta.value = draft || seg.text.ca;
    const time = body.querySelector(".seg-time");
    if (document.activeElement !== time) time.value = E.fmtPrecise(seg.start);
    body.querySelectorAll(".seg-mode input").forEach((r) => { r.checked = r.value === seg.mode; });
    const st = body.querySelector(".seg-state");
    st.textContent = state.text;
    st.classList.toggle("is-warn", state.warn);
    body.querySelector('[data-act="to-pause"]').hidden = !state.pause;
  }

  function focusItem(id) {
    const head = list.querySelector(`[data-id="${CSS.escape(id)}"] .seg-head`);
    if (head) head.focus();
  }

  function renderList() {
    const active = document.activeElement;
    const sorted = E.sorted(S.segments);
    const existing = new Map([...list.children].map((li) => [li.dataset.id, li]));
    sorted.forEach((seg, i) => {
      const li = existing.get(seg.id) || buildItem(seg);
      existing.delete(seg.id);
      updateItem(li);
      if (list.children[i] !== li) list.insertBefore(li, list.children[i] || null);
    });
    existing.forEach((li) => li.remove());
    $("seg-empty").hidden = sorted.length > 0;
    $("seg-count").textContent = sorted.length ? String(sorted.length) : "";
    if (active && active !== document.activeElement && document.contains(active)) active.focus();
  }

  function renderAll() {
    renderList();
    S.timeline.render({ segments: S.segments, speech: S.speech, selectedId: S.selectedId, problems: problemsOf() });
    $("undo-btn").setAttribute("aria-disabled", String(S.history.size === 0));
    $("new-add").textContent = `Afegeix a ${E.fmtClock(video.currentTime)}`;
    const warnings = problemsOf().size;
    $("warn-summary").textContent = warnings ? `· ${warnings} ${warnings === 1 ? "descripció amb avís" : "descripcions amb avís"}` : "";
  }

  // --- Reproductor, línia de temps i teclat ----------------------------------------------------
  function bindPlayback() {
    const tick = () => {
      S.timeline.setPlayhead(video.currentTime);
      $("new-add").textContent = `Afegeix a ${E.fmtClock(video.currentTime)}`;
    };
    video.addEventListener("timeupdate", tick);
    video.addEventListener("seeked", tick);
    video.addEventListener("loadedmetadata", () => { renderAll(); tick(); });
    let raf = 0;
    const loop = () => { tick(); raf = video.paused ? 0 : requestAnimationFrame(loop); };
    video.addEventListener("play", () => { if (!raf) raf = requestAnimationFrame(loop); });
  }

  // «P» a la línia de temps: porta el focus a la descripció més propera al cursor del vídeo.
  function goToPlayhead() {
    const sorted = E.sorted(S.segments);
    if (!sorted.length) return say("Encara no hi ha cap descripció.");
    const t = video.currentTime;
    const before = sorted.filter((s) => s.start <= t);
    const seg = before.length ? before[before.length - 1] : sorted[0];
    const i = sorted.indexOf(seg);
    S.timeline.focusSeg(seg.id);
    say(`Cursor del vídeo a ${A11y.spoken(t)}. Descripció més propera: ${i + 1} de ${sorted.length}, a ${A11y.spoken(seg.start)}.`);
  }

  document.addEventListener("keydown", (e) => {
    if (!S.project || $("view-editor").hidden) return;
    const tag = (e.target.tagName || "").toLowerCase();
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z" && !["input", "textarea"].includes(tag)) {
      e.preventDefault();
      undo();
    }
  });
  window.addEventListener("beforeunload", (e) => {
    if (S.saveState === "pending" || S.saveState === "saving" || S.saveState === "error") { e.preventDefault(); e.returnValue = ""; }
  });

  // --- Descàrregues ------------------------------------------------------------------------------
  const KINDS = {
    mp4: { busy: "Preparant l'MP4 amb la veu mesclada. Pot trigar uns minuts.", label: "MP4 amb audiodescripció" },
    vtt: { busy: "Preparant el WebVTT…", label: "WebVTT" },
    audio: { busy: "Preparant la pista de veu…", label: "Pista de veu" },
    json: { busy: "Preparant el manifest…", label: "Manifest JSON" },
  };
  const humanSize = (n) => (n > 1048576 ? `${(n / 1048576).toFixed(1).replace(".", ",")} MB` : `${Math.max(1, Math.round(n / 1024))} kB`);

  async function runExport(kind, button) {
    if (button.getAttribute("aria-busy") === "true") return;
    const out = $(`dl-${kind}-out`);
    const fmt = kind === "audio" ? document.querySelector('input[name="audio-format"]:checked').value : "wav";
    // aria-disabled (no disabled): el botó té el focus i no s'ha de perdre mentre es genera.
    button.setAttribute("aria-busy", "true");
    button.setAttribute("aria-disabled", "true");
    out.textContent = KINDS[kind].busy;
    say(KINDS[kind].busy);
    try {
      await save();
      if (S.saveState === "error") throw new Error("Primer cal poder desar els canvis.");
      const info = await Api.exportAs(S.project.video_id, kind, fmt);
      const link = el("a", { href: info.url, download: info.filename, text: `Descarrega ${info.filename} (${humanSize(info.size)})` });
      out.replaceChildren(link);
      say(`${KINDS[kind].label} a punt: ${info.filename}, ${humanSize(info.size)}. El focus és a l'enllaç de descàrrega: prem Intro per descarregar-lo.`);
      link.focus();   // no es descarrega sol: l'usuari decideix, amb el focus ja a l'enllaç
    } catch (err) {
      out.textContent = `Error: ${err.message}`;
      say(`No s'ha pogut generar: ${err.message}`, { assertive: true });
    } finally {
      button.removeAttribute("aria-busy");
      button.removeAttribute("aria-disabled");
    }
  }

  // --- Entrada ---------------------------------------------------------------------------------------
  async function restoreOriginal() {
    if (!window.confirm("Es descartaran totes les teves edicions i es tornarà a la versió que va generar Descriu. Vols continuar?")) return;
    try {
      const m = await Api.restore(S.project.video_id);
      S.history.push(S.segments, "Restaurar l'original");
      S.drafts.clear();
      setSegments(m.segments);
      setSaveState("saved");
      say("S'ha restaurat la versió original.");
    } catch (err) {
      say(`No s'ha pogut restaurar: ${err.message}`);
    }
  }

  function open(project, manifest, speech, canRestore) {
    S.project = project;
    S.speech = speech || [];
    S.history.clear();
    S.drafts.clear();
    S.selectedId = null;
    $("editor-title").textContent = project.filename.replace(/\.mp4$/i, "");
    $("editor-profile").textContent = project.profile === "brief" ? "Breu" : "Extensa";
    $("restore-btn").hidden = !canRestore;
    window.descriu.loadVideo(project.video_id);
    document.title = `Editor: ${project.filename.replace(/\.mp4$/i, "")} · Descriu`;
    S.segments = E.sorted(manifest.segments);
    window.descriu.setSegments(S.segments);
    setSaveState("saved");
    renderAll();
  }

  function init() {
    S.timeline = window.DescriuTimeline.create($("timeline"), {
      duration, onSelect: (id, edit) => select(id, { seek: true, edit }), onNudge: (id, d) => nudge(id, d, true),
      onDelete: remove, onPlayhead: goToPlayhead,
      warning: (id) => { const seg = find(id); return seg ? describeState(seg).text : ""; },
      onSeek: (t) => { video.currentTime = t; },
    });
    bindPlayback();
    $("undo-btn").addEventListener("click", undo);
    $("restore-btn").addEventListener("click", restoreOriginal);
    $("new-form").addEventListener("submit", addSegment);
    $("new-text").addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); $("new-form").requestSubmit(); }
    });
    $("zoom-in").addEventListener("click", () => say(`Línia de temps apropada: zoom ${S.timeline.setZoom(S.timeline.zoom * 2)} vegades.`));
    $("zoom-out").addEventListener("click", () => say(`Línia de temps allunyada: zoom ${S.timeline.setZoom(S.timeline.zoom / 2)} vegades.`));
    document.querySelectorAll("[data-export]").forEach((b) => b.addEventListener("click", () => runExport(b.dataset.export, b)));
  }

  init();
  window.DescriuEditor = { open, state: S, save };
})();
