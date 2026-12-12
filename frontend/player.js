/*
 * Descriu: reproductor web amb audiodescripció (T15).
 *
 * Reprodueix un vídeo i, a l'inici de cada segment del manifest (contracte
 * Manifest/Segment de backend/app/schemas.py), locuta la descripció:
 *   - mode "duck":  baixa el volum del vídeo al 25 % (rampa de ~200 ms) i el restaura.
 *   - mode "pause": pausa el vídeo, locuta la descripció i el reprèn sol (mode estès).
 * El commutador «Mode estès» força el mode "pause" per a tots els segments.
 *
 * Arrencada progressiva: WS /ws/stream (stream.js, startbuffer.js); POST /process de reserva.
 * Sense framework ni claus: només parla amb el backend propi.
 */
(() => {
  "use strict";

  // --- Configuració ---------------------------------------------------------
  const DUCK_VOLUME = 0.25;        // fracció del volum de l'usuari durant una descripció
  const RAMP_MS = 200;             // durada de la transició de volum
  const START_WINDOW = 0.6;        // s: marge per disparar un segment després del seu start
  const MOCK_MANIFEST_URL = "/mock/manifest.json";
  const PROCESS_URL = "/process";
  // Un sol lloc per canviar d'on surt el vídeo: el backend (T14) el serveix per /media.
  const videoUrl = (id) => `/media/${encodeURIComponent(id)}/video.mp4`;

  // --- Elements -------------------------------------------------------------
  // Elements que falten (l'estudi no té menú de vídeos ni llista pròpia) es converteixen en nodes
  // solts: el reproductor els pot escriure sense comprovar res.
  const $ = (id) => document.getElementById(id) || document.createElement("div");
  const has = (id) => !!document.getElementById(id);
  const video = $("video");
  const adAudio = $("ad-audio");
  const caption = $("ad-caption");
  const videoChoices = $("video-choices");
  const processBtn = $("process-btn");
  const processStatus = $("process-status");
  const processText = $("process-text");
  const adToggle = $("ad-toggle");
  const extendedToggle = $("extended-toggle");
  const adVolume = $("ad-volume");
  const playerStatus = $("player-status");
  const list = $("segments-list");
  const listEmpty = $("segments-empty");
  const count = $("segments-count");
  const player = $("player");
  const adChip = $("ad-chip");
  const adChipText = $("ad-chip-text");
  const centerFlash = $("center-flash");
  const spinner = $("process-progress");
  const seek = $("seek");
  const seekFill = $("seek-fill");
  const seekBuffer = $("seek-buffer");
  const seekThumb = $("seek-thumb");
  const seekMarkers = $("seek-markers");
  const seekTip = $("seek-tip");
  const seekTipTitle = $("seek-tip-title");
  const seekTipTime = $("seek-tip-time");
  const playBtn = $("play-btn");
  const prevAd = $("prev-ad");
  const nextAd = $("next-ad");
  const muteBtn = $("mute-btn");
  const volumeInput = $("volume");
  const timeCur = $("time-cur");
  const timeDur = $("time-dur");
  const chapter = $("chapter");
  const replayBtn = $("replay-btn");
  const fullBtn = $("full-btn");
  const videoTitle = $("video-title");
  const videoDesc = $("video-desc");
  const videoMeta = $("video-meta");
  const chipMode = $("chip-mode");
  const chipCount = $("chip-count");
  const prep = $("prep");
  const prepBar = $("prep-bar");
  const prepText = $("prep-text");
  const startNowBtn = $("start-now");

  // --- Estat ----------------------------------------------------------------
  const state = {
    manifest: null,
    segments: [],
    played: new Set(),     // ids dels segments ja locutats (o saltats per un seek)
    active: null,          // {index, mode, cancel()} de la descripció en curs
    lastId: null,          // id de l'última descripció locutada (per a la tecla R)
    stream: null,          // sessió de WS /ws/stream (arrencada progressiva), vegeu més avall
    adEnabled: true,
    extended: false,
    userVolume: 1,         // volum que ha triat l'usuari (no el de la rampa)
    ramping: false,
    rampFrame: 0,
    trackUrl: null,
    rafId: 0,
  };

  // --- Utilitats ------------------------------------------------------------
  const fmtClock = (s) => {
    s = Math.max(0, Math.floor(s || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  };
  const A11y = window.DescriuA11y;
  // Text visible sota el reproductor (no és una regió en viu) i, a part, l'única regió polida de la pàgina.
  // Els errors van a la regió assertiva. La veu de l'AD NO passa mai per aquí: no es doblega amb el lector.
  const announce = (msg, { assertive = false } = {}) => {
    playerStatus.textContent = msg;
    A11y.say(msg, { assertive });
  };
  const adLive = $("ad-live");
  const srDescriptions = $("sr-descriptions");
  const SR_KEY = "descriu.srDescriptions";
  try { srDescriptions.checked = localStorage.getItem(SR_KEY) === "1"; } catch { /* sense emmagatzematge */ }
  srDescriptions.addEventListener("change", () => {
    try { localStorage.setItem(SR_KEY, srDescriptions.checked ? "1" : "0"); } catch { /* idem */ }
    announce(srDescriptions.checked ? "Les descripcions també es llegiran amb el lector de pantalla"
                                    : "Les descripcions ja no es llegiran amb el lector de pantalla");
  });
  const baseTitle = document.title;
  const setTitleState = (state) => { document.title = state ? `${state} · ${baseTitle}` : baseTitle; };
  // Un botó que s'ocupa no pot passar a disabled mentre té el focus (es perdria): aria-disabled + guarda.
  const setBusy = (btn, busy) => {
    if (busy) { btn.setAttribute("aria-disabled", "true"); btn.setAttribute("aria-busy", "true"); }
    else { btn.removeAttribute("aria-disabled"); btn.removeAttribute("aria-busy"); }
  };
  const isBusy = (btn) => btn.getAttribute("aria-disabled") === "true";
  const segText = (seg) => (seg.text && (seg.text.ca || Object.values(seg.text)[0])) || "";
  const effectiveMode = (seg) => (state.extended ? "pause" : seg.mode || "duck");

  // --- Volum: ducking amb rampa -------------------------------------------
  // setInterval y no requestAnimationFrame: rAF se congela si la pestaña no es visible
  // y el vídeo se quedaría atenuado.
  function rampVolume(target, ms = RAMP_MS) {
    clearInterval(state.rampFrame);
    const from = video.volume;
    const t0 = performance.now();
    state.ramping = true;
    return new Promise((resolve) => {
      const step = () => {
        const k = Math.min(1, (performance.now() - t0) / ms);
        video.volume = Math.min(1, Math.max(0, from + (target - from) * k));
        if (k >= 1) {
          clearInterval(state.rampFrame);
          state.ramping = false;
          resolve();
        }
      };
      state.rampFrame = setInterval(step, 16);
      step();
    });
  }

  video.addEventListener("volumechange", () => {
    // Només guardem els canvis que fa l'usuari, no els de la rampa.
    if (!state.ramping && !state.active) state.userVolume = video.volume;
  });

  // --- Locució d'un segment ------------------------------------------------
  // Intenta l'àudio del backend; si falla (p. ex. el manifest de prova no té
  // fitxers), fa servir la síntesi de veu del navegador en català.
  function speak(seg) {
    let cancelled = false;
    let onCancel = () => {};
    const done = new Promise((resolve) => {
      const finish = () => { cleanup(); resolve(); };
      const cleanup = () => {
        adAudio.onended = adAudio.onerror = null;
      };

      // Sense veu: mostra el text (subtítol i pista) el temps del segment.
      const silent = () => {
        const t = setTimeout(finish, Math.max(1000, (seg.end - seg.start) * 1000));
        onCancel = () => { clearTimeout(t); finish(); };
      };

      const fallbackTTS = () => {
        if (cancelled) return finish();
        const text = segText(seg);
        if (!("speechSynthesis" in window) || !text) return silent();
        const u = new SpeechSynthesisUtterance(text);
        u.lang = "ca-ES";
        const voice = speechSynthesis.getVoices().find((v) => v.lang && v.lang.toLowerCase().startsWith("ca"));
        if (voice) u.voice = voice;
        u.volume = Number(adVolume.value);
        u.rate = 1.05;
        // Vigilant: alguns navegadors no disparen mai onend (sense veus instal·lades).
        const words = text.split(/\s+/).length;
        const watchdog = setTimeout(() => { speechSynthesis.cancel(); finish(); },
          Math.max(3000, (words / 2.77) * 1500 + 2000));
        u.onend = () => { clearTimeout(watchdog); finish(); };
        u.onerror = (ev) => {
          clearTimeout(watchdog);
          if (cancelled || ev.error === "interrupted" || ev.error === "canceled") return finish();
          console.warn("Síntesi de veu no disponible:", ev.error);
          silent();
        };
        speechSynthesis.cancel();
        speechSynthesis.speak(u);
        onCancel = () => { clearTimeout(watchdog); speechSynthesis.cancel(); finish(); };
      };

      if (!seg.audio_url) return fallbackTTS();
      adAudio.src = seg.audio_url;
      adAudio.volume = Number(adVolume.value);
      adAudio.onended = finish;
      adAudio.onerror = () => { cleanup(); fallbackTTS(); };
      onCancel = () => { adAudio.pause(); finish(); };
      adAudio.play().catch(() => { if (!cancelled) { cleanup(); fallbackTTS(); } });
    });
    return {
      done,
      cancel: () => { cancelled = true; onCancel(); },
      pause: () => { adAudio.pause(); if ("speechSynthesis" in window) speechSynthesis.pause(); },
      resume: () => {
        if (adAudio.src && !adAudio.ended && adAudio.currentTime > 0) adAudio.play().catch(() => {});
        if ("speechSynthesis" in window) speechSynthesis.resume();
      },
    };
  }

  async function playSegment(index) {
    const seg = state.segments[index];
    if (!seg || state.active) return;   // mai dues descripcions alhora
    state.played.add(seg.id);
    state.lastId = seg.id;

    const mode = effectiveMode(seg);
    const voice = speak(seg);
    const active = { index, id: seg.id, mode, voice, autoPaused: false };
    state.active = active;

    showCaption(seg);
    highlight(index);

    if (mode === "pause") {
      active.autoPaused = true;
      video.pause();
    } else {
      rampVolume(state.userVolume * DUCK_VOLUME);
    }

    await voice.done;
    if (state.active !== active) return;   // ja s'ha netejat (seek, D, canvi de vídeo)
    endActive({ resume: true });
  }

  // Acaba la descripció en curs i deixa el vídeo com estava.
  function endActive({ resume = false } = {}) {
    const active = state.active;
    if (!active) return;
    state.active = null;
    active.voice.cancel();
    hideCaption();
    highlight(null);
    if (active.mode === "pause") {
      if (resume && active.autoPaused) video.play().catch(() => {});
    } else {
      rampVolume(state.userVolume);
    }
  }

  // --- Sincronització amb el vídeo ----------------------------------------
  function tick() {
    if (!state.adEnabled || state.active || !state.segments.length) return;
    const t = video.currentTime;
    for (let i = 0; i < state.segments.length; i++) {
      const seg = state.segments[i];
      if (state.played.has(seg.id)) continue;
      if (t >= seg.start && t < Math.min(seg.end, seg.start + START_WINDOW)) {
        playSegment(i);
        return;
      }
      // Un segment que hem deixat enrere sense locutar (p. ex. per una altra
      // descripció llarga) es dona per perdut: no es reprodueix tard.
      if (t >= seg.end) state.played.add(seg.id);
    }
  }

  function loop() {
    tick();
    updateTimeline();
    state.rafId = video.paused ? 0 : requestAnimationFrame(loop);
  }

  video.addEventListener("timeupdate", () => { tick(); updateTimeline(); evaluateGate(); });
  video.addEventListener("play", () => {
    if (interceptPlay()) return;
    notifyPosition("play");
    const a = state.active;
    if (a) {
      if (a.mode === "pause" && a.autoPaused) {
        // L'usuari ha tornat a reproduir durant una pausa estesa: talla la descripció.
        endActive();
      } else {
        a.voice.resume();
      }
    }
    if (!state.rafId) state.rafId = requestAnimationFrame(loop);
  });
  video.addEventListener("pause", () => {
    notifyPosition("pause");
    const a = state.active;
    if (a && a.mode !== "pause") a.voice.pause();   // l'usuari pausa durant un duck
  });
  video.addEventListener("seeking", () => endActive());
  video.addEventListener("seeked", () => {
    updateSeekAria(true);
    if (state.stream) state.stream.override = false;
    notifyPosition("seek");
    // Els segments anteriors al punt nou es donen per vistos; els posteriors, no.
    const t = video.currentTime;
    state.played = new Set();
    state.segments.forEach((seg) => {
      if (t > seg.start + START_WINDOW || t >= seg.end) state.played.add(seg.id);
    });
    tick();
    updateTimeline();
  });
  video.addEventListener("ended", () => endActive());

  // --- Pista WebVTT kind="descriptions" -----------------------------------
  function buildVtt(segments) {
    const ts = (s) => {
      const h = String(Math.floor(s / 3600)).padStart(2, "0");
      const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
      const sec = (s % 60).toFixed(3).padStart(6, "0");
      return `${h}:${m}:${sec}`;
    };
    const cues = segments.map((seg, i) =>
      `${i + 1}\n${ts(seg.start)} --> ${ts(seg.end)}\n${segText(seg).replace(/-->/g, "→")}`);
    return `WEBVTT\n\n${cues.join("\n\n")}\n`;
  }

  function attachTrack(segments) {
    video.querySelectorAll("track").forEach((t) => t.remove());
    if (state.trackUrl) URL.revokeObjectURL(state.trackUrl);
    state.trackUrl = URL.createObjectURL(new Blob([buildVtt(segments)], { type: "text/vtt" }));
    const track = document.createElement("track");
    track.kind = "descriptions";
    track.label = "Audiodescripció (català)";
    track.srclang = "ca";
    track.src = state.trackUrl;
    track.default = true;
    video.appendChild(track);
    // "hidden": la pista està disponible per a tecnologies d'assistència i
    // per a l'API de cues sense pintar-se sobre el vídeo.
    track.track.mode = "hidden";
  }

  // --- Interfície: subtítol, llista, barra de progrés ---------------------
  const VIDEOS = {
    plats_bruts: { title: "Plats Bruts: el dia de Nadal", desc: "Escena de la sèrie de TV3 amb molta acció visual mentre en David i en Lopes paren la taula de Nadal." },
    minut_felic_1: { title: "Minut feliç: «Infeliç» (cap. 1)", desc: "Websèrie en català amb Martina Tresserra i Edu Buch. Vídeo: Minut feliç, llicència CC BY." },
    minut_felic_2: { title: "Minut feliç: «Lennon» (cap. 2)", desc: "Websèrie en català de Minut feliç. Vídeo: Minut feliç, llicència CC BY." },
    minut_felic_3: { title: "Minut feliç: «Llàgrimes» (cap. 3)", desc: "Websèrie en català amb Martina Tresserra, Laura Aubert i Pau Vinyals. Vídeo: Minut feliç, llicència CC BY." },
    merli: { title: "Merlí: «Pensau per vosaltres mateixos»", desc: "Escena gairebé tota de diàleg. L'únic silenci útil és al final: serveix per provar el mode estès." },
  };

  const MAX_TITLE = 50;
  // Id de fitxer -> títol llegible: treu el soroll de descàrrega, canvia -/_ per espais.
  function prettifyId(id) {
    let s = String(id).replace(/[-_.]*(ytmp4|savetube)[\w.-]*$/i, "");
    s = s.replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim() || String(id);
    s = s.charAt(0).toUpperCase() + s.slice(1);
    return s.length > MAX_TITLE ? s.slice(0, MAX_TITLE - 1).trimEnd() + "…" : s;
  }
  
  // El menú es construeix a partir del backend (GET /videos): un grup de ràdios, un per vídeo.
  const selectedVideo = () => {
    const on = videoChoices.querySelector("input:checked");
    return on ? on.value : "";
  };

  async function loadVideoMenu() {
    try {
      const res = await fetch("/videos");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const videos = await res.json();
      if (!Array.isArray(videos) || videos.length === 0) throw new Error("No hi ha cap vídeo disponible");
      videoChoices.replaceChildren(...videos.map((v, i) => {
        const info = VIDEOS[v.id] || { title: prettifyId(v.id), desc: "" };
        const wrap = document.createElement("div");
        wrap.className = "choice";
        const input = document.createElement("input");
        input.type = "radio";
        input.id = `video-opt-${i}`;
        input.name = "video";
        input.value = v.id;
        input.checked = i === 0;
        input.addEventListener("change", () => loadVideo(input.value));
        const label = document.createElement("label");
        label.htmlFor = input.id;
        label.textContent = info.title + (v.processed ? " (ja processat)" : "");
        wrap.append(input, label);
        if (info.desc) {
          const desc = document.createElement("span");
          desc.className = "choice-desc";
          desc.id = `video-opt-${i}-desc`;
          desc.textContent = info.desc;
          input.setAttribute("aria-describedby", desc.id);
          wrap.append(desc);
        }
        return wrap;
      }));
      loadVideo(videos[0].id);
    } catch (err) {
      setBusy(processBtn, true);
      processStatus.hidden = false;
      spinner.hidden = true;
      processText.textContent = `Error: no s'ha pogut carregar la llista de vídeos: ${err.message}`;
      announce(processText.textContent, { assertive: true });
    }
  }

  function showCaption(seg) {
    if (srDescriptions.checked) {
      adLive.textContent = "";
      setTimeout(() => { adLive.textContent = `${segText(seg)}${seg.review ? " (per revisar)" : ""}`; }, 50);
    }
    caption.textContent = segText(seg);
    caption.classList.toggle("review", !!seg.review);
    caption.hidden = false;
    adChip.classList.toggle("review", !!seg.review);
    adChipText.textContent = seg.review ? "Audiodescripció · per revisar" : "Audiodescripció";
    adChip.hidden = false;
  }
  function hideCaption() { caption.hidden = true; adChip.hidden = true; }

  function highlight(index) {
    list.querySelectorAll("li").forEach((li) =>
      li.classList.toggle("speaking", Number(li.dataset.index) === index));
    seekMarkers.querySelectorAll(".seek-marker").forEach((m) =>
      m.classList.toggle("speaking", Number(m.dataset.index) === index));
  }

  const duration = () => video.duration || (state.manifest && state.manifest.duration) || 0;

  function renderMarkers() {
    seekMarkers.innerHTML = "";
    const d = duration();
    if (!d) return;
    state.segments.forEach((seg, i) => {
      const m = document.createElement("div");
      m.className = "seek-marker" + (seg.review ? " review" : "");
      m.dataset.index = i;
      m.style.left = `${(seg.start / d) * 100}%`;
      m.style.width = `${((seg.end - seg.start) / d) * 100}%`;
      seekMarkers.appendChild(m);
    });
  }

  function renderSegments() {
    const segs = state.segments;
    list.innerHTML = "";
    listEmpty.hidden = segs.length > 0;
    count.textContent = segs.length ? `· ${segs.length}` : "";
    chipCount.textContent = segs.length ? `${segs.length} descripcions` : "Sense descripcions";

    segs.forEach((seg, i) => {
      const li = document.createElement("li");
      li.dataset.index = i;
      if (seg.review) li.classList.add("review");

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "segment-btn";
      const modeText = seg.mode === "pause" ? "pausa el vídeo" : "atenua el vídeo";
      btn.setAttribute("aria-label",
        `Vés a ${A11y.spoken(seg.start)}, ${modeText}: ${segText(seg)}${seg.review ? ". Pendent de revisió" : ""}`);
      btn.innerHTML = `
        <span class="seg-time" aria-hidden="true">[${fmtClock(seg.start)}]</span>
        <span class="seg-body" aria-hidden="true">
          <span class="seg-text"></span>
          <span class="seg-meta">
            <span>${(seg.end - seg.start).toFixed(1)} s</span>
            <span>${modeText}</span>
            ${seg.review ? '<span class="badge">per revisar</span>' : ""}
          </span>
        </span>`;
      btn.querySelector(".seg-text").textContent = segText(seg);
      btn.addEventListener("click", () => {
        video.currentTime = seg.start;
        video.play().catch(() => {});
      });
      li.appendChild(btn);
      list.appendChild(li);
    });
    renderMarkers();
  }

  function segmentAt(t) {
    return state.segments.findIndex((s) => t >= s.start && t < s.end);
  }

  // Mentre el lliscador té el focus no s'actualitza en reproduir (el lector el llegiria cada segon):
  // només després d'un salt de l'usuari (force).
  function updateSeekAria(force) {
    const d = duration();
    if (!force && document.activeElement === seek) return;
    seek.setAttribute("aria-valuemax", String(Math.round(d)));
    seek.setAttribute("aria-valuenow", String(Math.round(video.currentTime)));
    seek.setAttribute("aria-valuetext", A11y.positionText(video.currentTime, d));
  }

  function updateTimeline() {
    const d = duration();
    const t = video.currentTime;
    const pct = d ? (t / d) * 100 : 0;
    seekFill.style.width = `${pct}%`;
    seekThumb.style.left = `${pct}%`;
    if (video.buffered.length && d) {
      seekBuffer.style.width = `${(video.buffered.end(video.buffered.length - 1) / d) * 100}%`;
    }
    timeCur.textContent = fmtClock(t);
    updateSeekAria(false);
    // Com un capítol: mostra la descripció del tram on som.
    const i = segmentAt(t);
    chapter.textContent = i >= 0 ? segText(state.segments[i]) : "";
  }

  // --- Càrrega de vídeo i manifest ----------------------------------------
  function resetPlayback() {
    endActive();
    state.played = new Set();
    state.lastId = null;
  }

  function loadVideo(id) {
    stopStreaming();
    resetPlayback();
    state.manifest = null;
    state.segments = [];
    video.querySelectorAll("track").forEach((t) => t.remove());
    video.src = videoUrl(id);
    video.setAttribute("aria-label", `Vídeo: ${(VIDEOS[id] || { title: prettifyId(id) }).title}`);
    video.load();
    const info = VIDEOS[id] || { title: prettifyId(id), desc: "" };
    videoTitle.textContent = info.title;
    videoDesc.textContent = info.desc;
    processStatus.hidden = true;
    renderSegments();
    updateTimeline();
  }

  function loadManifest(manifest) {
    resetPlayback();
    state.manifest = manifest;
    state.segments = [...(manifest.segments || [])].sort((a, b) => a.start - b.start);
    attachTrack(state.segments);
    renderSegments();
    // Si el vídeo ja ha avançat, els segments passats es donen per vistos.
    const t = video.currentTime;
    state.segments.forEach((seg) => { if (t > seg.start + START_WINDOW) state.played.add(seg.id); });
  }

  async function processVideo() {
    const id = selectedVideo();
    setBusy(processBtn, true);
    processStatus.hidden = false;
    spinner.hidden = false;
    const t0 = performance.now();
    const timer = setInterval(() => {
      processText.textContent = `Processant… ${Math.round((performance.now() - t0) / 1000)} s`;
    }, 1000);
    processText.textContent = "Processant…";

    try {
      let manifest;
      let source = "backend";
      try {
        const res = await fetch(PROCESS_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ video_id: id }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        manifest = await res.json();
      } catch (err) {
        // Fins que T14 no publiqui POST /process, es treballa amb el manifest de prova.
        console.warn("POST /process no disponible, faig servir el manifest de prova:", err);
        const res = await fetch(MOCK_MANIFEST_URL);
        if (!res.ok) throw new Error(`No s'ha pogut carregar el manifest de prova (HTTP ${res.status})`);
        manifest = await res.json();
        source = "prova";
      }
      loadManifest(manifest);
      const n = state.segments.length;
      const secs = ((performance.now() - t0) / 1000).toFixed(1);
      const msg = source === "prova"
        ? `Manifest de prova: ${n} descripcions`
        : `Fet en ${secs} s: ${n} descripcions`;
      processText.textContent = msg;
      announce(`${msg}.`);
    } catch (err) {
      processText.textContent = `Error: ${err.message}`;
      announce(`Error en processar el vídeo: ${err.message}`, { assertive: true });
    } finally {
      clearInterval(timer);
      setBusy(processBtn, false);
      spinner.hidden = true;
    }
  }

  // --- Arrencada progressiva (WS /ws/stream) -------------------------------
  // El backend processa per trossos mentre es mira el vídeo. Fases de state.stream.phase:
  //   "preparing": el vídeo no arrenca fins que hi ha el coixí de startBuffer (o «Reprodueix ara»).
  //   "playing":   reproducció normal; si la posició arriba a un tram no llest, passa a "waiting".
  //   "waiting":   vídeo en pausa pròpia fins que hi ha prou descripcions llestes per davant.
  const SC = window.DescriuStart;
  const FALLBACK_MSG = "No s'ha pogut connectar en continu; es processa tot el vídeo…";
  const TRACK_DEBOUNCE_MS = 250;
  let trackTimer = 0;

  const getPlayback = () => ({ t: video.currentTime, playing: !video.paused, rate: video.playbackRate });
  function notifyPosition(reason) { if (state.stream) state.stream.client.notify(reason); }

  function addSegment(seg) {
    if (state.segments.some((s) => s.id === seg.id)) return;   // el contracte: es descarta per id
    state.segments = [...state.segments, seg].sort((a, b) => a.start - b.start);
    // Un segment que arriba quan la posició ja l'ha passat no es locuta tard.
    if (video.currentTime > seg.start + START_WINDOW) state.played.add(seg.id);
    renderSegments();
    if (state.active) highlight(state.segments.findIndex((s) => s.id === state.active.id));
    clearTimeout(trackTimer);
    trackTimer = setTimeout(() => attachTrack(state.segments), TRACK_DEBOUNCE_MS);
  }

  function streamNeeds(s) {
    const pos = video.currentTime;
    const rate = SC.estimateRate(s.samples, s.connectedAt);
    const cov = SC.coverageAhead(s.ranges, pos, s.duration);
    const end = cov.end || s.complete;
    return { cov, end, rate, needed: SC.startBuffer({ duration: s.duration, position: pos, rate }) };
  }

  // El text i la barra es mouen a cada tick, però el lector només sent l'inici, cada 25 % i el final.
  const prepAnnouncer = A11y.progressAnnouncer({ step: 0.25 });
  function showPrep(text, ahead, needed) {
    prep.hidden = false;
    prepText.textContent = text;
    prepBar.max = Math.max(1, needed);
    prepBar.value = Math.min(ahead, Math.max(1, needed));
    const pct = prepAnnouncer.next(prepBar.value / prepBar.max);
    if (pct !== null && pct > 0 && pct < 100) {
      prepBar.setAttribute("aria-valuetext", `${pct} %: ${text}`);
      announce(`Preparant les descripcions: ${pct} %`);
    }
  }
  const hidePrep = () => { prep.hidden = true; prepAnnouncer.reset(); };

  function evaluateGate() {
    const s = state.stream;
    if (!s || !s.ready) return;
    const { cov, end, rate, needed } = streamNeeds(s);
    const ready = end || cov.ahead >= needed - SC.CONFIG.EPS;
    const eta = SC.etaSeconds(needed, cov.ahead, rate);
    if (s.phase === "preparing") {
      if (!ready) return showPrep(SC.progressText({ ahead: cov.ahead, needed, eta }), cov.ahead, needed);
      setTitleState("");
      beginPlayback(s, "Llest per reproduir");
    } else if (s.phase === "playing") {
      const stalled = !video.paused && !s.override && !video.seeking && !state.active && s.live &&
        !end && cov.ahead < SC.CONFIG.STALL_AHEAD;
      if (!stalled) return;
      s.phase = "waiting";
      s.ownPause = true;
      video.pause();
      announce("Esperant les descripcions… el vídeo continuarà sol");
      showPrep(SC.progressText({ ahead: cov.ahead, needed, eta, verb: "Esperant", tail: "continua" }), cov.ahead, needed);
    } else if (s.phase === "waiting") {
      if (!ready && s.live) {
        return showPrep(SC.progressText({ ahead: cov.ahead, needed, eta, verb: "Esperant", tail: "continua" }), cov.ahead, needed);
      }
      s.phase = "playing";
      hidePrep();
      announce("Descripcions a punt, es reprèn la reproducció");
      resumeVideo(s);
    }
  }

  function resumeVideo(s) {
    s.resuming = true;
    video.play().catch(() => announce("Prem reprodueix per continuar"))
      .finally(() => { s.resuming = false; s.ownPause = false; });
  }

  function beginPlayback(s, message) {
    s.phase = "playing";
    hidePrep();
    announce(message);
    if (s.autoStart) resumeVideo(s);
  }

  // L'usuari prem play abans del coixí: s'aplaça i arrenca sol (retorna true si ho intercepta).
  function interceptPlay() {
    const s = state.stream;
    if (!s) return false;
    if (s.phase === "preparing") {
      video.pause();
      s.autoStart = true;
      announce("Preparant les descripcions… el vídeo començarà sol quan estigui a punt");
      return true;
    }
    if (s.phase === "waiting" && !s.resuming) {
      // L'usuari vol seguir sense esperar: es respecta fins al proper salt.
      s.phase = "playing";
      s.override = true;
      hidePrep();
    }
    return false;
  }

  function startNow() {
    const s = state.stream;
    if (!s || s.phase === "playing") return;
    s.override = true;
    s.autoStart = true;
    s.phase = "playing";
    hidePrep();
    announce("Es reprodueix sense esperar més");
    resumeVideo(s);
  }

  function onStreamStatus(m) {
    const s = state.stream;
    if (!s) return;
    s.ranges = m.ready_ranges || [];
    s.complete = s.complete || m.state === "complete";
    s.samples = [...s.samples, { t: performance.now(), ready: SC.readyTotal(s.ranges) }];
    if (m.state !== s.lastState) {
      s.lastState = m.state;
      if (m.state === "complete" || m.state === "ready") announce(m.message);
    }
    evaluateGate();
  }

  function onStreamComplete(m) {
    const s = state.stream;
    if (!s) return;
    s.complete = true;
    processText.textContent = `Fet: ${state.segments.length} descripcions`;
    spinner.hidden = true;
    setBusy(processBtn, false);
    evaluateGate();
  }

  function onStreamFailed(beforeReady) {
    const s = state.stream;
    if (!s) return;
    if (beforeReady) {
      stopStreaming();
      announce(FALLBACK_MSG, { assertive: true });
      processVideo();
      return;
    }
    // Sense connexió després d'haver arrencat: es manté el que ja hi ha, sense esperar més.
    s.live = false;
    s.complete = true;
    evaluateGate();
    announce("S'ha perdut la connexió amb el servidor; només hi haurà les descripcions ja rebudes", { assertive: true });
  }

  function startStreaming(id) {
    stopStreaming();
    resetPlayback();
    state.segments = [];
    state.manifest = null;
    renderSegments();
    attachTrack([]);
    setBusy(processBtn, true);
    processStatus.hidden = false;
    spinner.hidden = false;
    processText.textContent = "Processant en continu…";
    prepAnnouncer.reset();
    setTitleState("Preparant les descripcions…");
    announce("Preparant les descripcions…");
    const s = {
      phase: "preparing", ready: false, live: true, complete: false, override: false, autoStart: true,
      ownPause: false, resuming: false, duration: 0, ranges: [], samples: [], lastState: null,
      connectedAt: performance.now(), client: null,
    };
    state.stream = s;
    video.pause();
    showPrep("Preparant: connectant amb el servidor…", 0, 1);
    s.client = window.DescriuStream.connect({
      videoId: id,
      getPlayback,
      onReady: (m) => { s.ready = true; s.duration = m.duration || video.duration || 0; evaluateGate(); },
      onSegment: addSegment,
      onStatus: onStreamStatus,
      onComplete: onStreamComplete,
      onError: (m) => { announce(m.message, { assertive: !m.retryable }); if (!m.retryable && !s.ready) onStreamFailed(true); },
      onLive: (live) => { s.live = live; if (!live) evaluateGate(); },
      onFailed: onStreamFailed,
    });
  }

  function stopStreaming() {
    const s = state.stream;
    if (!s) return;
    state.stream = null;
    clearTimeout(trackTimer);
    s.client && s.client.close();
    hidePrep();
    spinner.hidden = true;
    setBusy(processBtn, false);
    setTitleState("");
  }

  // --- Controls de l'audiodescripció --------------------------------------
  function setAdEnabled(on) {
    state.adEnabled = on;
    adToggle.setAttribute("aria-pressed", String(on));
    if (!on) endActive({ resume: true });
    else {
      // En reactivar, no es reprodueixen descripcions que ja han passat.
      const t = video.currentTime;
      state.segments.forEach((seg) => { if (t > seg.start + START_WINDOW) state.played.add(seg.id); });
    }
    announce(on ? "Audiodescripció activada" : "Audiodescripció desactivada");
  }

  function setExtended(on) {
    state.extended = on;
    extendedToggle.setAttribute("aria-pressed", String(on));
    chipMode.textContent = on ? "Mode estès: pausa" : "Atenuació automàtica";
    announce(on ? "Mode estès activat: el vídeo es pausarà en cada descripció"
                : "Mode estès desactivat");
  }

  function replayLast() {
    const i = state.segments.findIndex((seg) => seg.id === state.lastId);
    if (i < 0) return announce("Encara no hi ha cap descripció per repetir");
    endActive();
    state.played.delete(state.lastId);
    playSegment(i);
  }

  function jumpAd(dir) {
    const t = video.currentTime;
    const segs = state.segments;
    if (!segs.length) return announce("Encara no hi ha descripcions");
    let target;
    if (dir > 0) target = segs.find((s) => s.start > t + 0.25);
    else target = [...segs].reverse().find((s) => s.start < t - 1.5);
    if (!target) return announce(dir > 0 ? "No hi ha més descripcions" : "No hi ha descripcions anteriors");
    video.currentTime = target.start;
  }

  // --- Controls del reproductor (propis, accessibles) ---------------------
  function setIcon(btn, id) { btn.querySelector("use").setAttribute("href", `#${id}`); }

  function togglePlay() { video.paused ? video.play().catch(() => {}) : video.pause(); }

  function flash(icon) {
    setIcon(centerFlash, icon);
    centerFlash.classList.remove("show");
    void centerFlash.offsetWidth;   // reinicia l'animació
    centerFlash.classList.add("show");
  }

  function syncPlayState() {
    const paused = video.paused;
    player.classList.toggle("paused", paused);
    setIcon(playBtn, paused ? "i-play" : "i-pause");
    const name = paused ? "Reprodueix" : "Pausa";
    playBtn.setAttribute("aria-label", name);
    playBtn.title = `${name} (K)`;
  }

  function syncVolume() {
    const muted = video.muted || state.userVolume === 0;
    setIcon(muteBtn, muted ? "i-mute" : "i-vol");
    muteBtn.setAttribute("aria-pressed", String(muted));
    volumeInput.setAttribute("aria-valuetext", `${Math.round((video.muted ? 0 : state.userVolume) * 100)} %`);
    if (!state.ramping && !state.active) volumeInput.value = video.muted ? 0 : state.userVolume;
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) document.exitFullscreen();
    else player.requestFullscreen && player.requestFullscreen().catch(() => {});
  }
  document.addEventListener("fullscreenchange", () => {
    const fs = document.fullscreenElement === player;
    setIcon(fullBtn, fs ? "i-exitfull" : "i-full");
    fullBtn.setAttribute("aria-pressed", String(fs));
  });

  // Controls que s'amaguen quan el ratolí no es mou mentre es reprodueix.
  let idleTimer = 0;
  function wake() {
    player.classList.remove("idle");
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => { if (!video.paused) player.classList.add("idle"); }, 2500);
  }
  player.addEventListener("mousemove", wake);
  player.addEventListener("mouseleave", () => { if (!video.paused) player.classList.add("idle"); });
  player.addEventListener("focusin", wake);

  // Barra de progrés: clic, arrossegar, teclat i tooltip amb la descripció.
  function timeFromEvent(e) {
    const r = seek.getBoundingClientRect();
    const x = Math.min(Math.max(0, e.clientX - r.left), r.width);
    return { t: (x / r.width) * duration(), x };
  }
  function showTip(e) {
    const { t, x } = timeFromEvent(e);
    const i = segmentAt(t);
    seekTipTitle.textContent = i >= 0 ? segText(state.segments[i]) : "";
    seekTipTime.textContent = fmtClock(t);
    const r = seek.getBoundingClientRect();
    seekTip.hidden = false;
    const half = seekTip.offsetWidth / 2;
    seekTip.style.left = `${Math.min(Math.max(half, x), r.width - half)}px`;
  }
  seek.addEventListener("pointermove", showTip);
  seek.addEventListener("pointerleave", () => { seekTip.hidden = true; });
  seek.addEventListener("pointerdown", (e) => {
    if (!duration()) return;
    seek.setPointerCapture(e.pointerId);
    seek.classList.add("dragging");
    video.currentTime = timeFromEvent(e).t;
    const move = (ev) => { video.currentTime = timeFromEvent(ev).t; showTip(ev); };
    const up = () => {
      seek.classList.remove("dragging");
      seek.removeEventListener("pointermove", move);
      seek.removeEventListener("pointerup", up);
    };
    seek.addEventListener("pointermove", move);
    seek.addEventListener("pointerup", up);
  });
  seek.addEventListener("keydown", (e) => {
    const d = duration();
    let t = video.currentTime;
    switch (e.key) {
      case "ArrowLeft": t -= 5; break;
      case "ArrowRight": t += 5; break;
      case "PageDown": t -= 10; break;
      case "PageUp": t += 10; break;
      case "Home": t = 0; break;
      case "End": t = d; break;
      default: return;
    }
    e.preventDefault();
    e.stopPropagation();
    video.currentTime = Math.min(Math.max(0, t), d);
  });

  video.addEventListener("click", () => { togglePlay(); flash(video.paused ? "i-pause" : "i-play"); });
  video.addEventListener("dblclick", toggleFullscreen);
  video.addEventListener("play", () => { syncPlayState(); wake(); });
  video.addEventListener("pause", syncPlayState);
  video.addEventListener("volumechange", syncVolume);
  video.addEventListener("progress", updateTimeline);
  video.addEventListener("loadedmetadata", () => {
    timeDur.textContent = fmtClock(video.duration);
    videoMeta.textContent = fmtClock(video.duration);
    updateSeekAria(true);
    renderMarkers();
    updateTimeline();
  });

  playBtn.addEventListener("click", togglePlay);
  prevAd.addEventListener("click", () => jumpAd(-1));
  nextAd.addEventListener("click", () => jumpAd(1));
  muteBtn.addEventListener("click", () => {
    if (video.muted || state.userVolume === 0) {
      video.muted = false;
      if (state.userVolume === 0) { state.userVolume = 1; video.volume = 1; }
    } else video.muted = true;
    syncVolume();
  });
  volumeInput.addEventListener("input", () => {
    const v = Number(volumeInput.value);
    state.userVolume = v;
    video.muted = v === 0;
    // Durant una descripció en mode duck, el vídeo continua atenuat respecte del volum nou.
    const a = state.active;
    if (!(a && a.mode !== "pause")) video.volume = v;
    else video.volume = v * DUCK_VOLUME;
    syncVolume();
  });
  fullBtn.addEventListener("click", toggleFullscreen);
  replayBtn.addEventListener("click", replayLast);
  startNowBtn.addEventListener("click", startNow);
  adToggle.addEventListener("click", () => setAdEnabled(!state.adEnabled));
  extendedToggle.addEventListener("click", () => setExtended(!state.extended));
  adVolume.addEventListener("input", () => {
    adAudio.volume = Number(adVolume.value);
    adVolume.setAttribute("aria-valuetext", `${Math.round(adAudio.volume * 100)} %`);
  });
  processBtn.addEventListener("click", () => { if (!isBusy(processBtn)) startStreaming(selectedVideo()); });

  // Dreceres d'una sola lletra: només amb el focus dins del reproductor o a la pàgina sense res enfocat
  // (body), mai en camps de text, i sense Maj (els lectors de pantalla fan servir Maj+lletra per navegar).
  const shortcutsApply = (target) =>
    target === document.body || target === document.documentElement || (player.contains && player.contains(target));
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || e.defaultPrevented) return;
    if (A11y.isTextEntry(e.target) || !shortcutsApply(e.target)) return;
    const tag = (e.target.tagName || "").toLowerCase();
    const key = e.key.toLowerCase();
    // Espai sobre un botó l'activa; només fa play/pausa fora dels botons.
    if (key === " " && tag === "button") return;
    switch (key) {
      case "d": setAdEnabled(!state.adEnabled); break;
      case "e": if (!has("extended-toggle")) return; setExtended(!state.extended); break;
      case "r": replayLast(); break;
      case "k": case " ": togglePlay(); flash(video.paused ? "i-pause" : "i-play"); break;
      case "j": video.currentTime = Math.max(0, video.currentTime - 5); break;
      case "l": video.currentTime = Math.min(duration() || Infinity, video.currentTime + 5); break;
      case "m": muteBtn.click(); break;
      case "f": toggleFullscreen(); break;
      default: return;
    }
    wake();
    e.preventDefault();
  });

  // Les veus del navegador es carreguen de manera asíncrona.
  if ("speechSynthesis" in window) speechSynthesis.getVoices();

  // --- API per a l'editor de l'estudi ---------------------------------------
  // L'editor manté la llista de segments i la hi dona al reproductor, que només els locuta.
  function setSegments(segments) {
    const sorted = [...segments].sort((a, b) => a.start - b.start);
    state.manifest = { segments: sorted };
    state.segments = sorted;
    attachTrack(sorted);
    renderSegments();
    const t = video.currentTime;
    state.played = new Set();
    sorted.forEach((seg) => { if (t > seg.start + START_WINDOW || t >= seg.end) state.played.add(seg.id); });
    if (state.active && !sorted.some((s) => s.id === state.active.id)) endActive({ resume: true });
  }

  // Només la veu d'una descripció (sense moure el vídeo); una altra provarda o un seek la talla.
  let previewing = null;
  function previewVoice(seg) {
    stopPreview();
    previewing = speak(seg);
    previewing.done.then(() => { previewing = null; });
    return previewing.done;
  }
  function stopPreview() {
    if (previewing) previewing.cancel();
    previewing = null;
  }

  // La descripció en context: el vídeo comença uns segons abans i la hi locuta el reproductor.
  function previewInContext(seg, lead = 3) {
    endActive();
    stopPreview();
    state.adEnabled = true;
    adToggle.setAttribute("aria-pressed", "true");
    video.currentTime = Math.max(0, seg.start - lead);
    video.play().catch(() => {});
  }

  // Exposat per a proves i per a l'editor.
  window.descriu = { state, loadManifest, loadVideo, processVideo, startStreaming, buildVtt, setSegments,
                     previewVoice, stopPreview, previewInContext, fmtClock };

  syncPlayState();
  if (has("video-choices")) loadVideoMenu();
})();
