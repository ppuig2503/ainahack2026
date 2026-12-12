/*
 * Descriu: client de WS /ws/stream per al reproductor web (contracte: docs/fase-2-contrato.md).
 *
 * Envia hello i la posició; entrega `ready`, `segment`, `status`, `complete` i `error` als
 * callbacks. Si cau la connexió després de `ready`, reintenta amb espera exponencial i torna a
 * enviar hello amb la posició actual. Si falla abans de `ready`, avisa amb `onFailed` perquè el
 * reproductor passi a POST /process.
 */
(() => {
  "use strict";

  const PROTOCOL = 1;
  const STREAM_PATH = "/ws/stream";
  const POSITION_EVERY_MS = 1000;
  const BACKOFF_MS = [1000, 2000, 4000, 8000, 16000, 30000];

  const wsUrl = () => `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}${STREAM_PATH}`;

  /**
   * @param {{videoId: string, getPlayback: () => {t: number, playing: boolean, rate: number},
   *   onReady?: Function, onSegment?: Function, onStatus?: Function, onComplete?: Function,
   *   onError?: Function, onLive?: (live: boolean) => void, onFailed?: (beforeReady: boolean) => void}} opts
   */
  function connect(opts) {
    let ws = null;
    let closed = false;
    let everReady = false;
    let attempt = 0;
    let retryTimer = 0;
    let tickTimer = 0;
    const call = (name, ...args) => { if (opts[name]) opts[name](...args); };

    function send(msg) {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
    }

    function position(reason) {
      const p = opts.getPlayback();
      send({ type: "position", t: p.t, playing: p.playing, rate: p.rate, reason });
    }

    function onMessage(ev) {
      let m;
      try { m = JSON.parse(ev.data); } catch { return; }
      switch (m && m.type) {
        case "ready": everReady = true; attempt = 0; call("onLive", true); call("onReady", m); break;
        case "segment": if (m.segment) call("onSegment", m.segment); break;
        case "status": call("onStatus", m); break;
        case "complete": call("onComplete", m); break;
        case "error": call("onError", m); break;
        default: break;
      }
    }

    function open() {
      ws = new WebSocket(wsUrl());
      const mine = ws;
      mine.onopen = () => {
        const p = opts.getPlayback();
        send({ type: "hello", protocol: PROTOCOL, video: { source: "local", id: opts.videoId },
               position: p.t, playing: p.playing, rate: p.rate });
      };
      mine.onmessage = onMessage;
      mine.onclose = () => {
        if (closed || ws !== mine) return;
        call("onLive", false);
        if (!everReady) return fail(true);
        if (attempt >= BACKOFF_MS.length) return fail(false);
        retryTimer = setTimeout(open, BACKOFF_MS[attempt++]);
      };
      mine.onerror = () => { /* onclose en tot cas */ };
    }

    function fail(beforeReady) {
      closed = true;
      clearInterval(tickTimer);
      call("onFailed", beforeReady);
    }

    tickTimer = setInterval(() => { if (opts.getPlayback().playing) position("tick"); }, POSITION_EVERY_MS);
    open();

    return {
      notify: position,
      close() {
        closed = true;
        clearTimeout(retryTimer);
        clearInterval(tickTimer);
        if (ws) { send({ type: "bye" }); ws.close(); }
      },
    };
  }

  window.DescriuStream = { connect };
})();
