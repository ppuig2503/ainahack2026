/*
 * Descriu: marcatge del reproductor, compartit per la landing i l'estudi.
 *
 * Es munta dins de <div data-player-mount> abans que carregui player.js (que busca els elements per id).
 * Opció `data-extended-toggle="true"`: afegeix el botó «Mode estès» (E), que força la pausa en totes
 * les descripcions; l'estudi no el mostra perquè allà el mode és una dada de cada descripció.
 */
(() => {
  "use strict";
  const mount = document.querySelector("[data-player-mount]");
  if (!mount) return;
  const extended = mount.dataset.extendedToggle === "true";

  const icon = (id) => `<svg aria-hidden="true" focusable="false"><use href="#${id}"/></svg>`;
  const iconBtn = (id, label, symbol, extra = "") =>
    `<button id="${id}" type="button" class="icon-btn" aria-label="${label}"${extra}>${icon(symbol)}</button>`;

  mount.innerHTML = `
  <svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false">
    <symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4.5v15l13-7.5z"/></symbol>
    <symbol id="i-pause" viewBox="0 0 24 24"><rect x="6" y="5" width="4" height="14"/><rect x="14" y="5" width="4" height="14"/></symbol>
    <symbol id="i-vol" viewBox="0 0 24 24"><path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" fill="none" stroke="currentColor" stroke-width="2"/></symbol>
    <symbol id="i-mute" viewBox="0 0 24 24"><path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M16.5 9.5l5 5m0-5l-5 5" fill="none" stroke="currentColor" stroke-width="2"/></symbol>
    <symbol id="i-prev" viewBox="0 0 24 24"><path d="M6 6h2v12H6zM9.5 12l9 6V6z"/></symbol>
    <symbol id="i-next" viewBox="0 0 24 24"><path d="M16 6h2v12h-2zM14.5 12l-9 6V6z"/></symbol>
    <symbol id="i-ext" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"/><rect x="8.5" y="8" width="2.5" height="8"/><rect x="13" y="8" width="2.5" height="8"/></symbol>
    <symbol id="i-full" viewBox="0 0 24 24"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" fill="none" stroke="currentColor" stroke-width="2.2"/></symbol>
    <symbol id="i-exitfull" viewBox="0 0 24 24"><path d="M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5" fill="none" stroke="currentColor" stroke-width="2.2"/></symbol>
    <symbol id="i-replay" viewBox="0 0 24 24"><path d="M12 5V2L7 6l5 4V7a5 5 0 1 1-5 5H5a7 7 0 1 0 7-7z"/></symbol>
  </svg>

  <section id="player" class="player on-screen paused" aria-label="Reproductor de vídeo amb audiodescripció" tabindex="-1">
    <video id="video" preload="metadata" playsinline aria-describedby="shortcuts-help"></video>
    <div id="ad-caption" class="ad-caption" aria-hidden="true" hidden></div>
    <div id="ad-chip" class="ad-chip" aria-hidden="true" hidden>
      <span class="ad-chip-dot"></span><span id="ad-chip-text">Audiodescripció</span>
    </div>
    <div id="center-flash" class="center-flash" aria-hidden="true"><svg><use href="#i-play"/></svg></div>

    <div class="chrome" id="chrome">
      <div id="seek" class="seek" role="slider" tabindex="0" aria-label="Posició del vídeo"
           aria-valuemin="0" aria-valuemax="0" aria-valuenow="0" aria-valuetext="0:00">
        <div class="seek-track">
          <div id="seek-buffer" class="seek-buffer"></div>
          <div id="seek-markers" class="seek-markers"></div>
          <div id="seek-fill" class="seek-fill"></div>
        </div>
        <div id="seek-thumb" class="seek-thumb"></div>
        <div id="seek-tip" class="seek-tip" aria-hidden="true" hidden>
          <span id="seek-tip-title" class="seek-tip-title"></span>
          <span id="seek-tip-time"></span>
        </div>
      </div>
      <div class="bar">
        <div class="bar-left">
          ${iconBtn("play-btn", "Reprodueix (K)", "i-play")}
          ${iconBtn("prev-ad", "Descripció anterior", "i-prev")}
          ${iconBtn("next-ad", "Descripció següent", "i-next")}
          <div class="volume">
            ${iconBtn("mute-btn", "Silencia (M)", "i-vol")}
            <input id="volume" type="range" min="0" max="1" step="0.05" value="1" aria-label="Volum del vídeo">
          </div>
          <span class="time" aria-hidden="true"><span id="time-cur">0:00</span> / <span id="time-dur">0:00</span></span>
          <span id="chapter" class="chapter" aria-hidden="true"></span>
        </div>
        <div class="bar-right">
          ${iconBtn("replay-btn", "Repeteix l'última descripció (R)", "i-replay")}
          <button id="ad-toggle" type="button" class="icon-btn ad-btn" aria-pressed="true" aria-label="Audiodescripció (D)">
            <span class="ad-badge" aria-hidden="true">AD</span>
          </button>
          ${extended ? `<button id="extended-toggle" type="button" class="icon-btn toggle-btn" aria-pressed="false"
                  aria-label="Mode estès (E)" aria-describedby="extended-help">${icon("i-ext")}</button>` : ""}
          <label class="ad-vol">
            <span class="visually-hidden">Volum de la descripció</span>
            <span class="ad-vol-label" aria-hidden="true">Veu</span>
            <input id="ad-volume" type="range" min="0" max="1" step="0.05" value="1">
          </label>
          ${iconBtn("full-btn", "Pantalla completa (F)", "i-full")}
        </div>
      </div>
    </div>
    ${extended ? `<span id="extended-help" class="visually-hidden">Quan és actiu, el vídeo es pausa durant cada
      descripció i es reprèn sol. Quan no ho és, cada descripció fa servir el seu mode: atenuació o pausa.</span>` : ""}
  </section>
  <audio id="ad-audio" preload="auto"></audio>`;
})();
