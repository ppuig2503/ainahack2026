importScripts("protocol.js");

// Estado activado/desactivado por pestaña, en chrome.storage.session.
const { label } = Descriu;
const readTabs = async () => (await chrome.storage.session.get({ tabs: {} })).tabs;

async function writeTab(tabId, enabled) {
  const tabs = await readTabs();
  if (enabled) tabs[tabId] = true;
  else delete tabs[tabId];
  await chrome.storage.session.set({ tabs });
}

// Insignia y título de la barra: lo lee un lector de pantalla al recorrer la barra de herramientas.
function showState(tabId, enabled) {
  void chrome.action.setBadgeText({ tabId, text: enabled ? label("badgeOn") : "" }).catch(() => {});
  void chrome.action.setBadgeBackgroundColor({ tabId, color: "#0b5c3b" }).catch(() => {});
  void chrome.action.setBadgeTextColor?.({ tabId, color: "#ffffff" })?.catch?.(() => {});
  void chrome.action.setTitle({ tabId, title: label(enabled ? "titleOn" : "titleOff") }).catch(() => {});
}

// Confirmación hablada con la voz de Matxa (audio/<nombre>.mp3, a -16 LUFS), igual que las descripciones.
// 1) script de contenido de la pestaña; 2) documento offscreen; 3) chrome.tts como último recurso.
const PROMPT_VOLUME = 1;
const PHRASE_IDS = { on: "on", off: "off", noVideo: "noVideo" };

async function playInOffscreen(name) {
  if (!chrome.offscreen) return false;
  try {
    if (!(await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] })).length) {
      await chrome.offscreen.createDocument({
        url: "src/offscreen.html", reasons: ["AUDIO_PLAYBACK"], justification: "Confirmació parlada d'activar o desactivar"
      });
    }
    const reply = await chrome.runtime.sendMessage({ target: "offscreen", type: "playPrompt", name, volume: PROMPT_VOLUME });
    return reply?.ok === true;
  } catch { return false; }
}

function speakWithTts(text) {
  if (!chrome.tts) return;
  chrome.tts.stop();
  chrome.tts.speak(text, {
    lang: "ca-ES",
    onEvent: event => { if (event.type === "error") chrome.tts.speak(text, {}); }
  });
}

async function speak(tabId, name) {
  const reply = await chrome.tabs.sendMessage(tabId, { command: "playPrompt", name, volume: PROMPT_VOLUME }).catch(() => null);
  if (reply?.ok) return;
  if (await playInOffscreen(name)) return;
  speakWithTts(label(PHRASE_IDS[name]));
}

async function applyTab(tabId, enabled) {
  const reply = await chrome.tabs.sendMessage(tabId, { command: "setEnabled", enabled }).catch(() => null);
  if (enabled && !reply?.ok) {
    await writeTab(tabId, false);
    showState(tabId, false);
    return { enabled: false, status: "noVideo" };
  }
  await writeTab(tabId, enabled);
  showState(tabId, enabled);
  return { enabled, status: enabled ? "preparingDots" : "" };
}

async function toggleTab(tabId) {
  const current = (await readTabs())[tabId] === true;
  const result = await applyTab(tabId, !current);
  await speak(tabId, result.status === "noVideo" ? "noVideo" : result.enabled ? "on" : "off");
  return result;
}

async function activeTabId() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab?.id;
}

chrome.commands.onCommand.addListener(async (command, tab) => {
  const tabId = tab?.id ?? await activeTabId();
  if (tabId == null) return;
  if (command === "toggle") await toggleTab(tabId);
  else await chrome.tabs.sendMessage(tabId, { command }).catch(() => {});
});

chrome.runtime.onMessage.addListener((m, sender, reply) => {
  const tabId = m.tabId ?? sender.tab?.id;
  if (tabId == null) return;
  (async () => {
    if (m.type === "toggle") return toggleTab(tabId);
    const enabled = (await readTabs())[tabId] === true;
    if (m.type === "contentReady") showState(tabId, enabled);
    return { enabled, status: "" };
  })().then(reply, () => reply({ enabled: false, status: "genericError" }));
  return true;
});

chrome.tabs.onRemoved.addListener(tabId => { void writeTab(tabId, false); });

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "descriu-stream" || !port.sender.tab) return;
  let socket, timer, base, stopped = false, helloSent = false, delay = 1000;
  const controller = new AbortController();
  const segments = new Map();

  function stop() {
    stopped = true;
    clearTimeout(timer);
    controller.abort();
    if (helloSent && socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "bye" }));
    socket?.close();
  }

  function connect() {
    if (stopped) return;
    helloSent = false;
    socket = new WebSocket(base.replace(/^http/, "ws") + "/ws/stream");
    socket.onopen = () => port.postMessage({ type: "requestHello" });
    socket.onmessage = event => {
      let m;
      try { m = JSON.parse(event.data); } catch { return; }
      if (!Descriu.serverMessage(m)) return;
      if (m.type === "ready") delay = 1000;
      if (m.type === "error" && !m.retryable) stopped = true;
      if (m.type === "segment") segments.set(m.segment.id, m.segment.audio_url);
      port.postMessage(m);
    };
    socket.onclose = () => {
      if (stopped) return;
      port.postMessage({ type: "reconnecting" });
      timer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, 30000);
    };
  }

  async function sendAudio(id) {
    const path = segments.get(id);
    if (!path) return;
    try {
      const url = new URL(path, base);
      if (url.origin !== base || !url.pathname.startsWith("/media/")) throw Error();
      const response = await fetch(url, { signal: controller.signal, credentials: "omit", redirect: "error" });
      if (!response.ok) throw Error();
      const bytes = new Uint8Array(await response.arrayBuffer());
      // Los Ports de Chrome serializan como JSON, no admiten Blob ni ArrayBuffer.
      const chunks = [];
      for (let i = 0; i < bytes.length; i += 0x6000) {
        chunks.push(btoa(String.fromCharCode(...bytes.subarray(i, i + 0x6000))));
      }
      if (!controller.signal.aborted) port.postMessage({ type: "audio", id, data: chunks.join(""), mime: response.headers.get("content-type") });
    } catch {
      if (!controller.signal.aborted) port.postMessage({ type: "audioFailed", id });
    }
  }

  port.onMessage.addListener(m => {
    if (m.type === "open" && !socket) {
      base = Descriu.backendURL(m.backend);
      if (base) connect();
    } else if (m.type === "bye") {
      stop();
    } else if (m.type === "getAudio") {
      void sendAudio(m.id);
    } else if (socket?.readyState === WebSocket.OPEN &&
               (m.type === "hello" || (m.type === "position" && helloSent))) {
      socket.send(JSON.stringify(m));
      helloSent = true;
    }
  });
  port.onDisconnect.addListener(stop);
});
