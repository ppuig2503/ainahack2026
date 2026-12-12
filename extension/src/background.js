importScripts("protocol.js");

chrome.commands.onCommand.addListener(async (command, tab) => {
  if (tab?.id != null) await chrome.tabs.sendMessage(tab.id, { command }).catch(() => {});
});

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
