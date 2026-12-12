/* Una instancia por vídeo. El elemento audio pertenece al shadow DOM. */
class DescriptionPlayer {
  constructor(video, audio, caption, settings, announce) {
    Object.assign(this, { video, audio, caption, settings, announce });
    this.segments = new Map();
    this.played = new Set();
    this.ramp = null;
    this.timer = setInterval(() => this.check(), 40);
    audio.onended = () => this.finish(true);
    audio.onerror = () => {
      if (!this.active) return;
      this.announce(Descriu.label("audioError"));
      this.finish(true);
    };
    // Volumen que eligió la persona (no el que la extensión baja para atenuar). La descripción
    // suena a ese nivel; si el vídeo está silenciado, no suena.
    this.userVolume = video.volume;
    this.initAudioGraph();
    this.userLevel = this.readLevel();
    this.applyGain();
    this.volumeChange = () => {
      if (Math.abs(video.volume - this.written) < 0.0001) { this.applyGain(); return; }
      this.userVolume = video.volume;
      this.userLevel = this.readLevel();
      this.applyGain();
      this.stopRamp();
      if (this.active?.duck) {
        this.active.volume = video.volume;
        this.setVolume(video.volume * settings.duckLevel / 100);
      }
    };
    video.addEventListener("volumechange", this.volumeChange);
  }

  // La descripción pasa por Web Audio (MediaElementSource -> GainNode) para poder superar 1.
  initAudioGraph() {
    try {
      const ctx = new AudioContext();
      this.gainNode = ctx.createGain();
      ctx.createMediaElementSource(this.audio).connect(this.gainNode).connect(ctx.destination);
      this.ctx = ctx;
    } catch {
      this.ctx = this.gainNode = null;
    }
  }

  // Hay que reanudar el contexto tras un gesto de la persona (política de autoplay).
  resume() {
    if (this.ctx?.state === "suspended") this.ctx.resume().catch(() => {});
  }

  // Volumen que ve la persona: en YouTube, el control del reproductor (el del <video> lo normaliza
  // YouTube y suele ser mucho menor); en otros sitios, el del vídeo.
  readLevel() {
    const slider = document.querySelector(".ytp-volume-panel[aria-valuenow]");
    if (slider && slider !== this.slider) {
      this.sliderObserver?.disconnect();
      this.slider = slider;
      this.sliderObserver = new MutationObserver(() => this.volumeChange?.());
      this.sliderObserver.observe(slider, { attributes: true, attributeFilter: ["aria-valuenow"] });
    }
    const percent = Number(slider?.getAttribute("aria-valuenow"));
    return slider && Number.isFinite(percent) ? Math.min(1, Math.max(0, percent / 100)) : this.video.volume;
  }

  applyGain() {
    const level = this.video.muted ? 0 : this.userLevel;
    const gain = level * (this.settings.adBoost ?? Descriu.defaults.adBoost);
    this.audio.dataset.gain = String(gain);
    if (this.gainNode) {
      this.audio.volume = 1;
      this.gainNode.gain.value = gain;
    } else {
      this.audio.volume = Math.min(1, gain);
    }
  }

  setVolume(value) {
    this.written = value;
    this.video.volume = value;
  }

  stopRamp() {
    clearInterval(this.ramp?.timer);
    this.ramp = null;
  }

  fade(to) {
    this.stopRamp();
    const from = this.video.volume;
    const start = performance.now();
    const ramp = { to };
    this.ramp = ramp;
    ramp.timer = setInterval(() => {
      const fraction = Math.min(1, (performance.now() - start) / 200);
      this.setVolume(from + (to - from) * fraction);
      if (fraction === 1) this.stopRamp();
    }, 16);
  }

  add(segment, request) {
    const known = this.segments.get(segment.id);
    if (!known) {
      this.segments.set(segment.id, segment);
      // Durante un anuncio de YouTube, currentTime es el del anuncio, no el del vídeo.
      if (!this.inAd() && this.video.currentTime > segment.start + 1) this.played.add(segment.id);
    }
    const entry = known || segment;
    if (!entry.url && !entry.pending) {
      entry.pending = true;
      request(entry.id);
    }
    this.check();
  }

  // Al saltar hacia atrás, los segmentos que empiezan en la nueva posición o después vuelven
  // a poder sonar (también los que llegaron tarde tras un salto hacia delante).
  rewind() {
    const t = this.video.currentTime;
    if (this.lastTime == null || t >= this.lastTime - 0.5) return;
    for (const s of this.segments.values()) if (s.start >= t - 0.25) this.played.delete(s.id);
    this.lastTime = t;
  }

  supply(id, data, mime) {
    const s = this.segments.get(id);
    if (!s || s.url) return;
    const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
    s.url = URL.createObjectURL(new Blob([bytes], { type: mime || "audio/wav" }));
    this.check();
  }

  inAd() {
    return document.getElementById("movie_player")?.classList.contains("ad-showing");
  }

  check() {
    if (this.inAd()) {
      if (this.active) this.finish(true, false);
      return;
    }
    const t = this.video.currentTime;
    if (!this.video.seeking) this.lastTime = t;
    if (this.active && !this.active.pause && !this.active.replay && t >= this.active.segment.end) this.finish(false);
    if (this.active || !this.settings.enabled) return;
    let next;
    for (const s of this.segments.values()) {
      if (this.played.has(s.id) || t >= s.end) continue;
      if (!this.video.paused && !this.video.seeking && t >= s.start && (s.url || this.settings.output === "reader")) {
        this.play(s);
        return;
      }
      if (s.url && (!next || s.start < next.start)) next = s;
    }
    if (next && this.settings.output !== "reader" && this.audio.src !== next.url) this.audio.src = next.url;
  }

  play(segment, replay = false, resumeAfterReplay = false) {
    if (!this.settings.enabled || this.inAd()) return;
    this.beforePlay?.();
    const { audio, video, settings } = this;
    this.played.add(segment.id);
    this.last = segment;
    const readerOnly = settings.output === "reader";
    const pause = !readerOnly && (settings.mode === "pause" || segment.mode === "pause");
    const volume = this.ramp?.to ?? video.volume;
    this.stopRamp();
    const active = { segment, pause, replay, volume, duck: !readerOnly && !pause,
                     resume: pause && (!video.paused || resumeAfterReplay) };
    this.active = active;
    this.caption.textContent = settings.showText ? segment.text.ca : "";
    if (settings.output !== "voice") this.announce(segment.text.ca);
    if (readerOnly) {
      active.timer = setTimeout(() => this.finish(false), (segment.end - segment.start) * 1000 / video.playbackRate);
      return;
    }
    if (!segment.url) {
      this.announce(Descriu.label("audioError"));
      this.finish(false);
      return;
    }
    if (active.resume && !video.paused) {
      this.ownPause = true;
      video.pause();
    } else if (!pause) {
      this.fade(volume * settings.duckLevel / 100);
    }
    if (audio.src !== segment.url) audio.src = segment.url;
    else if (audio.currentTime !== 0) audio.currentTime = 0;
    this.resume();
    this.applyGain();
    audio.playbackRate = pause ? 1 : video.playbackRate;
    audio.play().catch(() => {
      if (this.active !== active) return;
      this.announce(Descriu.label("audioError"));
      this.finish(true);
    });
  }

  finish(resume, smooth = true) {
    const active = this.active;
    if (!active) {
      if (!smooth && this.ramp) {
        const { to } = this.ramp;
        this.stopRamp();
        this.setVolume(to);
      }
      return;
    }
    this.active = null;
    clearTimeout(active.timer);
    this.audio.pause();
    this.caption.textContent = "";
    this.stopRamp();
    if (active.duck) {
      if (smooth) this.fade(active.volume);
      else this.setVolume(active.volume);
    }
    if (resume && active.resume && this.video.paused && !this.video.seeking) {
      this.video.play().catch(() => {});
    }
  }

  destroy() {
    clearInterval(this.timer);
    this.finish(false, false);
    this.stopRamp();
    this.video.removeEventListener("volumechange", this.volumeChange);
    this.sliderObserver?.disconnect();
    this.ctx?.close().catch(() => {});
    this.audio.onended = this.audio.onerror = null;
    this.audio.removeAttribute("src");
    this.audio.load();
    for (const s of this.segments.values()) if (s.url) URL.revokeObjectURL(s.url);
  }
}
