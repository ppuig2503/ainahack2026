/* Compartido por el worker, el content script y el popup. */
const Descriu = (() => {
  const defaults = Object.freeze({
    mode: "duck", output: "voice", duckLevel: 25,
    // Ganancia extra de la descripción sobre el volumen del reproductor (la voz ya sale a -16 LUFS).
    adBoost: 1.0,
    backend: "http://localhost:8000", showText: false, wait: true
  });
  const label = (id, substitutions) => chrome.i18n.getMessage(id, substitutions);
  function backendURL(value) {
    try {
      const url = new URL(value);
      if (["http:", "https:"].includes(url.protocol) &&
          !url.username && !url.password && url.pathname === "/" && !url.search && !url.hash) return url.origin;
    } catch { /* La URL todavía puede estar incompleta en el formulario. */ }
    return null;
  }

  const seconds = value => Number.isFinite(value) && value >= 0;
  function serverMessage(m) {
    if (!m || typeof m !== "object") return false;
    switch (m.type) {
      case "segment": {
        const s = m.segment;
        return s && s.kind === "ad" && typeof s.id === "string" && s.id.length > 0 &&
          seconds(s.start) && seconds(s.end) && s.end > s.start && typeof s.text?.ca === "string" &&
          typeof s.audio_url === "string" && s.audio_url.startsWith("/media/") && ["duck", "pause"].includes(s.mode);
      }
      case "ready": return m.protocol === 1 && typeof m.video_id === "string" && seconds(m.duration);
      case "status": return ["fetching", "buffering", "processing", "ready", "complete"].includes(m.state) &&
        seconds(m.buffer_ahead) && Array.isArray(m.ready_ranges) && typeof m.message === "string";
      case "error": return typeof m.code === "string" && typeof m.message === "string" && typeof m.retryable === "boolean";
      case "complete": return Number.isInteger(m.segments) && m.segments >= 0;
      default: return false;
    }
  }
  return { defaults, label, backendURL, serverMessage };
})();
