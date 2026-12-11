/*
 * Descriu: reproductor web amb audiodescripció (T15).
 *
 * Reprodueix un vídeo i, a l'inici de cada segment del manifest (contracte
 * Manifest/Segment de backend/app/schemas.py), locuta la descripció:
 *   - mode "duck":  baixa el volum del vídeo al 25 % (rampa de ~200 ms) i el restaura.
 *   - mode "pause": pausa el vídeo, locuta la descripció i el reprèn sol (mode estès).
 * El commutador «Mode estès» força el mode "pause" per a tots els segments.
 *
 * Sense framework ni claus: només parla amb el backend propi (POST /process).
 */
(() => {
  "use strict";

  // --- Configuració ---------------------------------------------------------
  const DUCK_VOLUME = 0.25;        // fracció del volum de l'usuari durant una descripció
  const RAMP_MS = 200;             // durada de la transició de volum
  const START_WINDOW = 0.6;        // s: marge per disparar un segment després del seu start
  const MOCK_MANIFEST_URL = "/mock/manifest.json";
  const PROCESS_URL = "/process";
  // Un sol lloc per canviar d'on surt el vídeo quan T14 el serveixi per /media.
  const videoUrl = (id) => `/demo-videos/${encodeURIComponent(id)}.mp4`;

  // --- Elements -------------------------------------------------------------
  const $ = (id) => document.getElementById(id);
  const video = $("video");
  const adAudio = $("ad-audio");
  const caption = $("ad-caption");
  const videoSelect = $("video-select");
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
  const timeline = $("timeline");
  const timelineProgress = $("timeline-progress");

  // --- Estat ----------------------------------------------------------------
  const state = {
    manifest: null,
    segments: [],
    played: new Set(),     // índexs ja locutats (o saltats per un seek)
    active: null,          // {index, mode, cancel()} de la descripció en curs
    lastIndex: null,       // última descripció locutada (per a la tecla R)
    adEnabled: true,
    extended: false,
    userVolume: 1,         // volum que ha triat l'usuari (no el de la rampa)
    ramping: false,
    rampFrame: 0,
    trackUrl: null,
    rafId: 0,
  };

  // --- Utilitats ------------------------------------------------------------
  const fmt = (s) => {
    const m = Math.floor(s / 60);
    const sec = (s % 60).toFixed(1).padStart(4, "0");
    return `${m}:${sec}`;
  };
  const announce = (msg) => {
    // Es buida primer perquè el lector de pantalla torni a llegir missatges iguals.
    playerStatus.textContent = "";
    requestAnimationFrame(() => { playerStatus.textContent = msg; });
  };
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
    state.played.add(index);
    state.lastIndex = index;

    const mode = effectiveMode(seg);
    const voice = speak(seg);
    const active = { index, mode, voice, autoPaused: false };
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
      if (state.played.has(i)) continue;
      if (t >= seg.start && t < Math.min(seg.end, seg.start + START_WINDOW)) {
        playSegment(i);
        return;
      }
      // Un segment que hem deixat enrere sense locutar (p. ex. per una altra
      // descripció llarga) es dona per perdut: no es reprodueix tard.
      if (t >= seg.end) state.played.add(i);
    }
  }

  function loop() {
    tick();
    updateTimeline();
    state.rafId = video.paused ? 0 : requestAnimationFrame(loop);
  }

  video.addEventListener("timeupdate", () => { tick(); updateTimeline(); });
  video.addEventListener("play", () => {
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
    const a = state.active;
    if (a && a.mode !== "pause") a.voice.pause();   // l'usuari pausa durant un duck
  });
  video.addEventListener("seeking", () => endActive());
  video.addEventListener("seeked", () => {
    // Els segments anteriors al punt nou es donen per vistos; els posteriors, no.
    const t = video.currentTime;
    state.played = new Set();
    state.segments.forEach((seg, i) => {
      if (t > seg.start + START_WINDOW || t >= seg.end) state.played.add(i);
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

  // --- Interfície: subtítol, llista, línia de temps -----------------------
  function showCaption(seg) {
    caption.textContent = segText(seg);
    caption.classList.toggle("review", !!seg.review);
    caption.hidden = false;
  }
  function hideCaption() { caption.hidden = true; }

  function highlight(index) {
    list.querySelectorAll("li").forEach((li) =>
      li.classList.toggle("speaking", Number(li.dataset.index) === index));
    timeline.querySelectorAll(".marker").forEach((m) =>
      m.classList.toggle("speaking", Number(m.dataset.index) === index));
  }

  function renderSegments() {
    const segs = state.segments;
    list.innerHTML = "";
    timeline.querySelectorAll(".marker").forEach((m) => m.remove());
    listEmpty.hidden = segs.length > 0;
    count.textContent = segs.length ? `(${segs.length})` : "";
    const duration = (state.manifest && state.manifest.duration) || video.duration || 1;

    segs.forEach((seg, i) => {
      const li = document.createElement("li");
      li.dataset.index = i;
      if (seg.review) li.classList.add("review");

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "segment-btn";
      btn.setAttribute("aria-label",
        `Vés a ${fmt(seg.start)}: ${segText(seg)}${seg.review ? ". Pendent de revisió" : ""}`);
      btn.innerHTML = `
        <span class="seg-time">${fmt(seg.start)}–${fmt(seg.end)}</span>
        <span class="seg-text"></span>
        <span class="seg-meta">
          <span class="badge mode">${seg.mode === "pause" ? "pausa" : "atenua"}</span>
          <span class="badge conf" title="Confiança">${Math.round(seg.confidence * 100)} %</span>
          ${seg.review ? '<span class="badge review">⚠ Revisar</span>' : ""}
        </span>`;
      btn.querySelector(".seg-text").textContent = segText(seg);
      btn.addEventListener("click", () => {
        video.currentTime = seg.start;
        video.play().catch(() => {});
      });
      li.appendChild(btn);
      list.appendChild(li);

      const marker = document.createElement("div");
      marker.className = "marker" + (seg.review ? " review" : "");
      marker.dataset.index = i;
      marker.style.left = `${(seg.start / duration) * 100}%`;
      marker.style.width = `${((seg.end - seg.start) / duration) * 100}%`;
      timeline.appendChild(marker);
    });
  }

  function updateTimeline() {
    const d = video.duration || (state.manifest && state.manifest.duration) || 1;
    timelineProgress.style.width = `${(video.currentTime / d) * 100}%`;
  }

  // --- Càrrega de vídeo i manifest ----------------------------------------
  function resetPlayback() {
    endActive();
    state.played = new Set();
    state.lastIndex = null;
  }

  function loadVideo(id) {
    resetPlayback();
    state.manifest = null;
    state.segments = [];
    video.querySelectorAll("track").forEach((t) => t.remove());
    video.src = videoUrl(id);
    video.load();
    renderSegments();
  }

  function loadManifest(manifest) {
    resetPlayback();
    state.manifest = manifest;
    state.segments = [...(manifest.segments || [])].sort((a, b) => a.start - b.start);
    attachTrack(state.segments);
    renderSegments();
    // Si el vídeo ja ha avançat, els segments passats es donen per vistos.
    const t = video.currentTime;
    state.segments.forEach((seg, i) => { if (t > seg.start + START_WINDOW) state.played.add(i); });
  }

  async function processVideo() {
    const id = videoSelect.value;
    processBtn.disabled = true;
    processBtn.setAttribute("aria-busy", "true");
    processStatus.hidden = false;
    processStatus.querySelector("progress").hidden = false;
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
        ? `Manifest de prova carregat: ${n} descripcions.`
        : `Fet en ${secs} s: ${n} descripcions.`;
      processText.textContent = msg;
      announce(msg);
    } catch (err) {
      processText.textContent = `Error: ${err.message}`;
      announce(`Error en processar el vídeo: ${err.message}`);
    } finally {
      clearInterval(timer);
      processBtn.disabled = false;
      processBtn.removeAttribute("aria-busy");
      processStatus.querySelector("progress").hidden = true;
    }
  }

  // --- Controls -----------------------------------------------------------
  function setAdEnabled(on) {
    state.adEnabled = on;
    adToggle.setAttribute("aria-pressed", String(on));
    if (!on) endActive({ resume: true });
    else {
      // En reactivar, no es reprodueixen descripcions que ja han passat.
      const t = video.currentTime;
      state.segments.forEach((seg, i) => { if (t > seg.start + START_WINDOW) state.played.add(i); });
    }
    announce(on ? "Audiodescripció activada" : "Audiodescripció desactivada");
  }

  function setExtended(on) {
    state.extended = on;
    extendedToggle.setAttribute("aria-pressed", String(on));
    announce(on ? "Mode estès activat: el vídeo es pausarà en cada descripció"
                : "Mode estès desactivat");
  }

  function replayLast() {
    if (state.lastIndex == null) return announce("Encara no hi ha cap descripció per repetir");
    const i = state.lastIndex;
    endActive();
    state.played.delete(i);
    playSegment(i);
  }

  adToggle.addEventListener("click", () => setAdEnabled(!state.adEnabled));
  extendedToggle.addEventListener("click", () => setExtended(!state.extended));
  adVolume.addEventListener("input", () => { adAudio.volume = Number(adVolume.value); });
  processBtn.addEventListener("click", processVideo);
  videoSelect.addEventListener("change", () => loadVideo(videoSelect.value));

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea" || e.target.isContentEditable) return;
    switch (e.key.toLowerCase()) {
      case "d": setAdEnabled(!state.adEnabled); break;
      case "e": setExtended(!state.extended); break;
      case "r": replayLast(); break;
      case "k": video.paused ? video.play().catch(() => {}) : video.pause(); break;
      case "j": video.currentTime = Math.max(0, video.currentTime - 5); break;
      case "l": video.currentTime = Math.min(video.duration || Infinity, video.currentTime + 5); break;
      default: return;
    }
    e.preventDefault();
  });

  // Les veus del navegador es carreguen de manera asíncrona.
  if ("speechSynthesis" in window) speechSynthesis.getVoices();

  // Exposat per a proves i per a T16/T17.
  window.descriu = { state, loadManifest, loadVideo, processVideo, buildVtt };

  loadVideo(videoSelect.value);
})();
