(async () => {
  const { defaults, label } = Descriu;
  const settings = await chrome.storage.sync.get(defaults);
  // El estado activado/desactivado es por pestaña y lo guarda el service worker (storage.session).
  const initial = await chrome.runtime.sendMessage({ type: "contentReady" }).catch(() => null);
  settings.enabled = initial?.enabled === true;
  const host = document.createElement("div");
  host.id = "descriu-extension";
  host.lang = "ca";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<style>
    :host { all: initial; }
    [role=status] { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
    p { position: fixed; inset: auto 5% 12%; margin: 0 auto; padding: .45em .8em; width: fit-content;
      max-width: 88%; font: 600 clamp(20px,3vw,36px)/1.4 system-ui; color: white; background: #152119;
      border-radius: .3em; z-index: 2147483647; text-align: center; pointer-events: none; }
    p:empty, audio { display: none; }
    @media (prefers-reduced-motion: reduce) { * { animation: none; transition: none; } }
  </style><div role="status" aria-live="polite" aria-atomic="true"></div><p aria-hidden="true"></p><audio preload="auto"></audio>`;
  const live = root.querySelector("[role=status]");
  const audio = root.querySelector("audio");
  const caption = root.querySelector("p");
  const announced = new Map();
  let player, video, id, source, port, retry, events, tick, ranges = [];
  // Espera: si la posición llega a un tramo sin descripciones preparadas, el vídeo se pausa y
  // continúa solo cuando hay WAIT_AHEAD s listos por delante (o hasta el final).
  const WAIT_AHEAD = 10;
  let waiting = false, resuming = false, override = false, complete = false, live_ = false, duration = 0;
  let announcementTimer;
  let streamStatus = "";

  function reportStatus(text) {
    streamStatus = text;
    void chrome.runtime.sendMessage({ type: "streamStatus", text }).catch(() => {});
  }

  function announce(text, automatic = false) {
    if (automatic && Date.now() - (announced.get(text) || 0) < 10000) return;
    if (automatic) announced.set(text, Date.now());
    clearTimeout(announcementTimer);
    if (live.textContent !== text) live.textContent = text;
    else {
      live.textContent = "";
      announcementTimer = setTimeout(() => { live.textContent = text; }, 25);
    }
  }

  function coverage() {
    const t = video.currentTime;
    const r = ranges.find(([a, b]) => a <= t + 0.05 && t < b);
    return r ? { ahead: r[1] - t, end: duration > 0 && r[1] >= duration - 0.5 } : { ahead: 0, end: false };
  }

  function release() {
    if (!waiting) return;
    waiting = false;
    if (video?.paused) {
      resuming = true;
      announce(label("resuming"));
      video.play().catch(() => {}).finally(() => { resuming = false; });
    }
  }

  function buffer() {
    if (!player) return;
    if (!settings.enabled || !settings.wait || !live_ || complete || player.inAd()) return release();
    const c = coverage();
    if (waiting) {
      if (c.ahead >= WAIT_AHEAD || c.end) release();
    } else if (!video.paused && !override && !video.seeking && c.ahead < 0.5 && !c.end) {
      waiting = true;
      player.finish(false, false);
      player.ownPause = true;
      video.pause();
      announce(label("waiting"), true);
    }
  }

  function sendPosition(reason) {
    if (port) port.postMessage({ type: "position", t: video.currentTime, playing: !video.paused,
                                 rate: video.playbackRate, reason });
  }

  function connect() {
    const current = chrome.runtime.connect({ name: "descriu-stream" });
    port = current;
    current.onMessage.addListener(m => {
      if (port !== current) return;
      switch (m.type) {
        case "ready":
          duration = m.duration;
          live_ = true;
          buffer();
          break;
        case "requestHello":
          for (const s of player.segments.values()) s.pending = false;
          current.postMessage({ type: "hello", protocol: 1, video: { source, id },
                                position: video.currentTime, playing: !video.paused, rate: video.playbackRate });
          break;
        case "segment":
          player.add(m.segment, key => current.postMessage({ type: "getAudio", id: key }));
          break;
        case "audio": player.supply(m.id, m.data, m.mime); break;
        case "audioFailed":
          if (player.segments.has(m.id)) player.segments.get(m.id).pending = false;
          announce(label("audioError"), true);
          break;
        case "status":
          ranges = m.ready_ranges;
          if (m.state === "complete") complete = true;
          reportStatus(m.message);
          // Mantén l'avís d'espera fins que el vídeo pugui continuar.
          if (!waiting) announce(m.message, true);
          buffer();
          break;
        case "complete":
          complete = true;
          reportStatus(label("ready"));
          if (live.textContent !== label("resuming")) announce(label("ready"), true);
          buffer();
          break;
        case "reconnecting":
          live_ = false;
          reportStatus(label("retry"));
          buffer();
          announce(label("retry"), true);
          break;
        case "error":
          reportStatus(m.message);
          announce(m.message, true);
          if (!m.retryable) {
            live_ = false;
            buffer();
            disconnect();
          }
          break;
      }
    });
    current.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      if (port !== current) return;
      port = null;
      live_ = false;
      buffer();
      announce(label("retry"), true);
      retry = setTimeout(connect, 1000);
    });
    live_ = true;
    current.postMessage({ type: "open", backend: settings.backend });
  }

  function disconnect() {
    clearTimeout(retry);
    live_ = false;
    release();
    const old = port;
    port = null;
    if (old) {
      old.postMessage({ type: "bye" });
      old.disconnect();
    }
  }

  function detach() {
    disconnect();
    clearInterval(tick);
    events?.abort();
    player?.destroy();
    player = video = id = source = null;
    ranges = [];
    waiting = override = complete = live_ = false;
    duration = 0;
    announced.clear();
    host.remove();
  }

  function sync() {
    const url = new URL(location.href);
    // En YouTube, ?v=<id de 11 caracteres>. En la página de prueba, ?local=<id> usa un vídeo de data/videos/.
    const local = location.hostname !== "www.youtube.com" && url.searchParams.get("local");
    const nextSource = local ? "local" : "youtube";
    const nextId = url.pathname === "/watch" && (local || url.searchParams.get("v"));
    const nextVideo = document.querySelector("#movie_player video.html5-main-video, #movie_player video") ||
                      document.querySelector("video");
    if (video === nextVideo && id === nextId && source === nextSource) return;
    if (player) detach();
    const valid = nextSource === "local" ? /^[\w.-]{1,64}$/.test(nextId) && !nextId.includes("..")
                                         : /^[\w-]{11}$/.test(nextId || "");
    if (!valid || !nextVideo) return;
    id = nextId;
    source = nextSource;
    video = nextVideo;
    document.documentElement.append(host);
    live.textContent = "";
    player = new DescriptionPlayer(video, audio, caption, settings, announce);
    player.beforePlay = cutPrompt;
    events = new AbortController();
    const on = (name, fn) => video.addEventListener(name, fn, { signal: events.signal });
    on("seeking", () => {
      player.finish(false, false);
      player.rewind();
    });
    on("seeked", () => {
      override = false;
      sendPosition("seek");
      buffer();
    });
    on("timeupdate", buffer);
    on("play", () => {
      if (waiting && !resuming) {
        // El usuario quiere seguir sin esperar: se respeta hasta el próximo salto.
        waiting = false;
        override = true;
      }
      if (player.active?.pause) player.finish(false, false);
      sendPosition("play");
    });
    on("pause", () => {
      if (player.ownPause) player.ownPause = false;
      else player.finish(false, false);
      sendPosition("pause");
    });
    on("ratechange", () => {
      if (player.active && !player.active.pause) audio.playbackRate = video.playbackRate;
      sendPosition("rate");
    });
    tick = setInterval(() => { if (!video.paused) sendPosition("tick"); }, 1000);
    if (settings.enabled) connect();
  }

  function command(name) {
    if (!player) return;
    switch (name) {
      case "toggle": void chrome.runtime.sendMessage({ type: "toggle" }).catch(() => {}); break;
      case "mode": void chrome.storage.sync.set({ mode: settings.mode === "duck" ? "pause" : "duck" }); break;
      case "repeat":
        if (!settings.enabled || !player.last) {
          announce(label(settings.enabled ? "noLast" : "off"));
          break;
        }
        const resume = player.active?.resume;
        player.finish(false, false);
        announce(label("repeating"));
        player.play(player.last, true, resume);
        break;
      case "status": {
        const t = video.currentTime;
        const range = ranges.find(([start, end]) => start <= t && t < end);
        announce(label("stateMessage", [label(settings.enabled ? "on" : "off"), label(settings.mode),
                                       String(range ? Math.floor(range[1] - t) : 0)]));
        break;
      }
    }
  }

  // Activa o desactiva la descripción en esta pestaña; responde si hay vídeo donde describir.
  function setEnabled(value) {
    if (value && !player) sync();
    if (value && !player) return false;
    if (settings.enabled === value) return true;
    player?.finish(true, false);
    settings.enabled = value;
    if (value) player?.resume();
    reportStatus(value ? label("preparingDots") : "");
    if (value) connect();
    else disconnect();
    announce(label(value ? "on" : "off"));
    buffer();
    return true;
  }

  // Confirmación hablada (Matxa): volumen fijo, independiente del vídeo.
  let prompting = false, promptCount = 0;
  const promptAudio = new Audio();
  promptAudio.onended = promptAudio.onerror = () => { prompting = false; };
  // Una descripción a tiempo manda: la confirmación se corta con un fundido de ~50 ms.
  function cutPrompt() {
    if (!prompting) return;
    prompting = false;
    const fading = promptAudio;
    const step = fading.volume / 5;
    const timer = setInterval(() => {
      fading.volume = Math.max(0, fading.volume - step);
      if (fading.volume <= 0.001 || fading.paused) { clearInterval(timer); fading.pause(); }
    }, 10);
    document.documentElement.dataset.descriuPromptCut = String(Number(document.documentElement.dataset.descriuPromptCut || 0) + 1);
  }
  function playPrompt(name, volume) {
    if (!/^\w+$/.test(name)) return Promise.resolve(false);
    player?.finish(true, false);
    prompting = true;
    promptAudio.src = chrome.runtime.getURL(`audio/${name}.mp3`);
    promptAudio.volume = Math.min(1, Math.max(0, Number(volume) || 1));
    return promptAudio.play().then(() => {
      document.documentElement.dataset.descriuPrompt = name;
      document.documentElement.dataset.descriuPromptCount = String(++promptCount);
      return true;
    }, () => { prompting = false; return false; });
  }

  chrome.runtime.onMessage.addListener((m, _sender, reply) => {
    if (m.command === "playPrompt") {
      playPrompt(m.name, m.volume).then(ok => reply({ ok }));
      return true;
    }
    if (m.command === "setEnabled") reply({ ok: setEnabled(m.enabled === true) });
    else if (m.command === "getStreamStatus") reply({ text: streamStatus });
    else if (m.command) command(m.command);
  });
  document.addEventListener("keydown", e => {
    if (!player || !e.altKey || !e.shiftKey || e.ctrlKey || e.metaKey || e.repeat) return;
    const name = { KeyD: "toggle", KeyP: "mode", KeyR: "repeat", KeyS: "status" }[e.code];
    if (name) {
      e.preventDefault();
      e.stopImmediatePropagation();
      command(name);
    }
  }, true);

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "sync") return;
    if (player && (changes.mode || changes.output)) player.finish(true, false);
    for (const [k, change] of Object.entries(changes)) settings[k] = change.newValue ?? defaults[k];
    if (!player) return;
    if (changes.backend) {
      detach();
      sync();
    }
    if (changes.mode) announce(label(settings.mode));
    if (changes.wait) buffer();
    if (player.active && changes.showText) caption.textContent = settings.showText ? player.active.segment.text.ca : "";
    if (player.active && !player.active.pause && changes.duckLevel && settings.output !== "reader") {
      player.fade(player.active.volume * settings.duckLevel / 100);
    }
  });

  // YouTube cambia la URL y puede sustituir el elemento de vídeo por separado.
  const observer = new MutationObserver(sync);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener("yt-navigate-finish", sync);
  window.addEventListener("popstate", sync);
  window.addEventListener("pagehide", detach);
  window.addEventListener("pageshow", sync);
  sync();
})();
