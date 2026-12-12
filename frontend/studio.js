/*
 * Descriu: estudi de creadors. Tres vistes en una pàgina: començar (pujar + context + estil),
 * treballant (progrés) i editor. El procés reaprofita el WS /ws/stream: el servidor va processant per
 * trossos i el progrés és el que ja té llest; quan acaba, es desa com a primera versió i s'obre l'editor.
 */
(() => {
  "use strict";
  const Api = window.DescriuApi;
  const E = window.DescriuEdit;
  const $ = (id) => document.getElementById(id);
  const views = { start: $("view-start"), working: $("view-working"), editor: $("view-editor") };
  const ALLOWED_EXT = [".mp4", ".mov", ".webm"];
  const PROGRESS_ANNOUNCE_STEP = 0.2;

  let cfg = { max_upload_mb: 500, max_upload_seconds: 900, context_max_chars: 2000 };
  let pickedFile = null;
  let currentUpload = null;
  let stream = null;

  function show(name) {
    Object.entries(views).forEach(([k, v]) => { v.hidden = k !== name; });
    const heading = views[name].querySelector("h1, h2");
    if (heading) { heading.tabIndex = -1; heading.focus({ preventScroll: false }); }
  }

  const fmtMB = (bytes) => `${(bytes / 1048576).toFixed(bytes > 10485760 ? 0 : 1).replace(".", ",")} MB`;
  const fmtMin = (s) => `${Math.round(s / 60)} min`;

  // --- Vista 1: començar --------------------------------------------------------------------
  const form = $("upload-form");
  const fileInput = $("file");
  const drop = $("drop");
  const formError = $("form-error");

  function setError(message) {
    formError.textContent = message;
    formError.hidden = !message;
  }

  function validateFile(file) {
    const ext = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    if (!ALLOWED_EXT.includes(ext)) return "Aquest format no es pot pujar. Fes servir un vídeo MP4, MOV o WebM.";
    if (file.size > cfg.max_upload_mb * 1048576) return `El vídeo pesa ${fmtMB(file.size)} i el límit és de ${cfg.max_upload_mb} MB.`;
    if (file.size === 0) return "El fitxer és buit.";
    return "";
  }

  function pick(file) {
    const err = file ? validateFile(file) : "";
    setError(err);
    pickedFile = err ? null : file;
    $("file-name").textContent = pickedFile ? `${pickedFile.name} · ${fmtMB(pickedFile.size)}` : "Cap fitxer triat.";
    $("go").disabled = !pickedFile;
    if (err) fileInput.value = "";
  }

  fileInput.addEventListener("change", () => pick(fileInput.files[0] || null));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("is-over"); }));
  drop.addEventListener("drop", (e) => {
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (file) pick(file);
  });
  $("context").addEventListener("input", () => {
    const left = cfg.context_max_chars - $("context").value.length;
    $("context-count").textContent = left < 200 ? `${left} caràcters restants` : "";
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!pickedFile) { setError("Tria primer un vídeo."); return fileInput.focus(); }
    setError("");
    const profile = form.querySelector('input[name="profile"]:checked').value;
    startWorking("Pujant el vídeo", { upload: true });
    currentUpload = Api.upload(pickedFile, {
      context: $("context").value, profile,
      onProgress: (f) => setProgress(f, `Pujant el vídeo: ${Math.round(f * 100)} %`, `Pujant el vídeo`),
      onSent: () => setProgress(null, "Preparant el vídeo al servidor…", "Preparant el vídeo"),
    });
    try {
      const project = await currentUpload.promise;
      history.replaceState(null, "", `/estudi?v=${encodeURIComponent(project.video_id)}`);
      await process(project);
    } catch (err) {
      if (err.aborted) return show("start");
      show("start");
      setError(err.message);
      $("form-error").focus();
    }
  });

  // --- Vista 2: treballant ---------------------------------------------------------------------
  let lastAnnounced = -1;
  function startWorking(title) {
    show("working");
    $("work-title").textContent = title;
    lastAnnounced = -1;
    $("work-retry").hidden = true;
    $("work-cancel").hidden = false;
    $("work-error").hidden = true;
    setProgress(0, "Començant…", title);
  }

  function setProgress(fraction, text, announceText) {
    const bar = $("work-bar");
    if (fraction == null) bar.removeAttribute("value"); else bar.value = fraction;
    $("work-text").textContent = text;
    if (announceText && (fraction == null || fraction === 0 || fraction - lastAnnounced >= PROGRESS_ANNOUNCE_STEP || fraction >= 1)) {
      lastAnnounced = fraction == null ? lastAnnounced : fraction;
      $("work-live").textContent = announceText + (fraction != null ? `: ${Math.round(fraction * 100)} %` : "…");
    }
  }

  function workError(message) {
    $("work-error").textContent = message;
    $("work-error").hidden = false;
    $("work-retry").hidden = false;
    $("work-cancel").hidden = true;
    $("work-live").textContent = message;
  }

  $("work-cancel").addEventListener("click", () => {
    if (currentUpload) currentUpload.abort();
    closeStream();
    history.replaceState(null, "", "/estudi");
    show("start");
  });

  function closeStream() {
    if (stream) { stream.client.close(); stream = null; }
  }

  /** Processa el vídeo pel WS i, en acabar, desa la primera versió i obre l'editor. */
  function process(project) {
    startWorking("Descrivint el vídeo");
    $("work-retry").onclick = () => process(project);
    setProgress(0, "Connectant amb el servidor…", "Descrivint el vídeo");
    closeStream();
    return new Promise((resolve) => {
      const segments = new Map();
      let failedChunks = 0;
      const s = { client: null };
      stream = s;
      const finish = async () => {
        closeStream();
        setProgress(1, "Desant les descripcions…", "Desant les descripcions");
        try {
          await Api.saveManifest(project.video_id, E.toPayload([...segments.values()], true));
          await openEditor(project.video_id, failedChunks);
        } catch (err) {
          workError(`No s'han pogut desar les descripcions: ${err.message}`);
        }
        resolve();
      };
      s.client = window.DescriuStream.connect({
        videoId: project.video_id,
        getPlayback: () => ({ t: 0, playing: false, rate: 1 }),
        onSegment: (seg) => segments.set(seg.id, seg),
        onStatus: (m) => {
          const done = (m.ready_ranges || []).reduce((sum, [a, b]) => sum + (b - a), 0);
          const f = Math.min(1, done / Math.max(project.duration, 1));
          setProgress(f, `Descrivint: ${Math.floor(done)} s de ${Math.ceil(project.duration)} s llestos · ${segments.size} descripcions`,
                      "Descrivint el vídeo");
        },
        onError: (m) => { if (m.code === "chunk_failed") failedChunks += 1; else if (!m.retryable) { closeStream(); workError(m.message); resolve(); } },
        onComplete: finish,
        onFailed: () => { closeStream(); workError("S'ha perdut la connexió amb el servidor. Pots tornar-ho a provar: el que ja estava fet es conserva."); resolve(); },
      });
    });
  }

  // --- Vista 3: editor ---------------------------------------------------------------------------
  async function openEditor(videoId, failedChunks = 0) {
    const [state, manifest] = await Promise.all([Api.project(videoId), Api.manifest(videoId)]);
    show("editor");
    window.DescriuEditor.open(state.project, manifest, state.speech, state.can_restore);
    if (failedChunks) {
      $("editor-status").textContent = `Atenció: ${failedChunks} trams del vídeo no s'han pogut descriure. Hi pots afegir descripcions a mà.`;
    }
  }

  async function openProject(id) {
    try {
      const state = await Api.project(id);
      if (state.has_manifest) return await openEditor(id);
      await process(state.project);
    } catch (err) {
      show("start");
      setError(err.message);
    }
  }

  // --- Els teus vídeos ---------------------------------------------------------------------------------
  async function loadProjects() {
    try {
      const list = await Api.projects();
      $("projects").hidden = list.length === 0;
      $("projects-list").replaceChildren(...list.map((p) => {
        const li = document.createElement("li");
        const a = document.createElement("a");
        a.href = `/estudi?v=${encodeURIComponent(p.video_id)}`;
        a.textContent = p.filename.replace(/\.mp4$/i, "");
        const meta = document.createElement("span");
        meta.className = "mono muted";
        meta.textContent = ` · ${E.fmtClock(p.duration)} · ${p.profile === "brief" ? "breu" : "extensa"}`;
        li.append(a, meta);
        return li;
      }));
    } catch { /* la llista és un extra */ }
  }

  async function init() {
    try {
      cfg = await Api.config();
      $("limits").textContent = `MP4, MOV o WebM, fins a ${cfg.max_upload_mb} MB i ${fmtMin(cfg.max_upload_seconds)}.`;
      for (const p of cfg.profiles) {
        const desc = document.querySelector(`[data-profile-desc="${p.id}"]`);
        if (desc) desc.textContent = p.description;
      }
    } catch { $("limits").textContent = "MP4, MOV o WebM."; }
    const id = new URLSearchParams(location.search).get("v");
    if (id) return openProject(id);
    loadProjects();
  }

  init();
})();
