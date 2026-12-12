/*
 * Descriu: estudi de creadors. Tres vistes en una pàgina: començar (pujar + context + estil),
 * treballant (progrés) i editor. El procés reaprofita el WS /ws/stream: el servidor va processant per
 * trossos i el progrés és el que ja té llest; quan acaba, es desa com a primera versió i s'obre l'editor.
 */
(() => {
  "use strict";
  const Api = window.DescriuApi;
  const E = window.DescriuEdit;
  const A11y = window.DescriuA11y;
  const $ = (id) => document.getElementById(id);
  const views = { start: $("view-start"), working: $("view-working"), editor: $("view-editor") };
  const ALLOWED_EXT = [".mp4", ".mov", ".webm"];
  const BASE_TITLE = "Estudi · Descriu";
  const CONTEXT_WARN_AT = [100, 50, 20, 0];   // caràcters restants en què s'avisa (no a cada tecla)
  const setTitle = (state) => { document.title = state ? `${state} · ${BASE_TITLE}` : BASE_TITLE; };

  let cfg = { max_upload_mb: 500, max_upload_seconds: 900, context_max_chars: 2000 };
  let pickedFile = null;
  let currentUpload = null;
  let stream = null;

  // Un sol h1 visible per vista; en canviar de vista el focus va al seu títol (el lector el llegeix) i el
  // títol de la pàgina canvia. L'editor fixa el seu propi títol (nom del vídeo).
  function show(name) {
    Object.entries(views).forEach(([k, v]) => { v.hidden = k !== name; });
    if (name === "start") setTitle("");
    const heading = views[name].querySelector("h1");
    if (heading) { heading.tabIndex = -1; heading.focus({ preventScroll: false }); }
  }

  const fmtMB = (bytes) => `${(bytes / 1048576).toFixed(bytes > 10485760 ? 0 : 1).replace(".", ",")} MB`;
  const fmtMin = (s) => `${Math.round(s / 60)} min`;

  // --- Vista 1: començar --------------------------------------------------------------------
  const form = $("upload-form");
  const fileInput = $("file");
  const drop = $("drop");
  const formError = $("form-error");
  const fileError = $("file-error");
  const go = $("go");

  // Errors de formulari: text real «Error: …» (no contingut CSS, que no tots els lectors diuen).
  function setError(message) {
    formError.textContent = message ? `Error: ${message}` : "";
    formError.hidden = !message;
  }
  // L'error del fitxer s'enllaça al camp (aria-describedby ja hi és) i el marca com a no vàlid.
  function setFileError(message) {
    fileError.textContent = message ? `Error: ${message}` : "";
    fileError.hidden = !message;
    if (message) fileInput.setAttribute("aria-invalid", "true"); else fileInput.removeAttribute("aria-invalid");
  }
  // El botó «Descriu» no es desactiva de veritat (no es podria enfocar ni sabríem per què): aria-disabled
  // amb el motiu escrit al costat.
  function setReady(ready) {
    go.setAttribute("aria-disabled", String(!ready));
    $("go-reason").textContent = ready ? "Llest. Prem Descriu per començar." : "Tria un vídeo per continuar.";
  }
  const spokenSize = (bytes) => fmtMB(bytes).replace("MB", "megabytes");

  /** Durada del vídeo triat, llegint-ne només les metadades (null si el navegador no pot). */
  function probeDuration(file) {
    return new Promise((resolve) => {
      const v = document.createElement("video");
      const url = URL.createObjectURL(file);
      let finished = false;
      const done = (d) => {
        if (finished) return;
        finished = true;
        URL.revokeObjectURL(url);
        v.removeAttribute("src");
        resolve(d);
      };
      v.preload = "metadata";
      v.onloadedmetadata = () => done(Number.isFinite(v.duration) ? v.duration : null);
      v.onerror = () => done(null);
      setTimeout(() => done(null), 4000);
      v.src = url;
    });
  }

  function validateFile(file) {
    const ext = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    if (!ALLOWED_EXT.includes(ext)) return "Aquest format no es pot pujar. Fes servir un vídeo MP4, MOV o WebM.";
    if (file.size > cfg.max_upload_mb * 1048576) return `El vídeo pesa ${fmtMB(file.size)} i el límit és de ${cfg.max_upload_mb} MB.`;
    if (file.size === 0) return "El fitxer és buit.";
    return "";
  }

  let pickToken = 0;
  async function pick(file) {
    const token = ++pickToken;
    const err = file ? validateFile(file) : "";
    setError("");
    setFileError(err);
    pickedFile = err ? null : file;
    $("file-name").textContent = pickedFile ? `${pickedFile.name} · ${fmtMB(pickedFile.size)}` : "Cap fitxer triat.";
    setReady(!!pickedFile);
    if (err) { fileInput.value = ""; return; }
    if (!file) return;
    const seconds = await probeDuration(file);
    if (token !== pickToken) return;   // s'ha triat un altre fitxer mentre es llegia
    if (seconds != null && seconds > cfg.max_upload_seconds) {
      pickedFile = null;
      setReady(false);
      fileInput.value = "";
      $("file-name").textContent = "Cap fitxer triat.";
      return setFileError(`El vídeo dura ${A11y.spoken(seconds)} i el límit és de ${A11y.spoken(cfg.max_upload_seconds)}.`);
    }
    const length = seconds != null ? ` · ${E.fmtClock(seconds)}` : "";
    $("file-name").textContent = `${file.name} · ${fmtMB(file.size)}${length}`;
    A11y.say(`Fitxer triat: ${file.name}, ${spokenSize(file.size)}${seconds != null ? `, durada ${A11y.spoken(seconds)}` : ""}. Ja pots prémer Descriu.`);
  }

  fileInput.addEventListener("change", () => pick(fileInput.files[0] || null));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("is-over"); }));
  drop.addEventListener("drop", (e) => {
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (file) pick(file);
  });
  let lastContextLeft = Infinity;
  $("context").addEventListener("input", () => {
    const left = cfg.context_max_chars - $("context").value.length;
    $("context-count").textContent = left < 200 ? `${left} caràcters restants` : "";
    // El recompte es veu a cada tecla, però només s'anuncia en creuar un llindar.
    const crossed = CONTEXT_WARN_AT.find((n) => lastContextLeft > n && left <= n);
    if (crossed !== undefined) A11y.say(crossed === 0 ? "Has arribat al límit de caràcters." : `Queden ${crossed} caràcters.`);
    lastContextLeft = left;
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!pickedFile) { setFileError("Tria primer un vídeo."); return fileInput.focus(); }
    setError("");
    setFileError("");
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
      setTitle("Error");
      setError(err.message);
      formError.focus();   // el focus al missatge el fa llegir: no cal regió assertiva
    }
  });

  // --- Vista 2: treballant ---------------------------------------------------------------------
  const workAnnouncer = A11y.progressAnnouncer({ step: 0.25 });
  let workPhase = "";
  function startWorking(title) {
    show("working");
    $("work-title").textContent = title;
    setTitle("Processant…");
    workPhase = "";
    $("work-retry").hidden = true;
    $("work-cancel").hidden = false;
    $("work-error").hidden = true;
    $("work-bar").removeAttribute("aria-valuetext");
    setProgress(0, "Començant…", title);
  }

  // El text i la barra es mouen sempre; el lector només sent l'inici de cada fase, cada 25 % i el final.
  function setProgress(fraction, text, phaseLabel) {
    const bar = $("work-bar");
    if (fraction == null) bar.removeAttribute("value"); else bar.value = fraction;
    $("work-text").textContent = text;
    if (!phaseLabel) return;
    if (phaseLabel !== workPhase) {
      workPhase = phaseLabel;
      workAnnouncer.reset();
      if (fraction == null) A11y.say(`${phaseLabel}…`);
    }
    const pct = workAnnouncer.next(fraction);
    if (pct !== null) {
      bar.setAttribute("aria-valuetext", `${phaseLabel}: ${pct} %`);
      A11y.say(`${phaseLabel}: ${pct} %`);
    }
  }

  function workError(message) {
    const el = $("work-error");
    el.textContent = `Error: ${message}`;
    el.hidden = false;
    $("work-retry").hidden = false;
    $("work-cancel").hidden = true;
    setTitle("Error");
    el.focus();   // el botó que tenia el focus (Cancel·la) s'ha amagat: el focus va al missatge, que es llegeix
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
    const n = manifest.segments.length;
    const note = failedChunks ? ` Atenció: ${failedChunks} trams del vídeo no s'han pogut descriure. Hi pots afegir descripcions a mà.` : "";
    $("editor-status").textContent = note.trim();
    A11y.say(`Llest. ${n === 1 ? "1 descripció" : `${n} descripcions`} per revisar.${note}`);
  }

  async function openProject(id) {
    try {
      const state = await Api.project(id);
      if (state.has_manifest) return await openEditor(id);
      await process(state.project);
    } catch (err) {
      show("start");
      setTitle("Error");
      setError(err.message);
      formError.focus();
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
        meta.textContent = ` · ${A11y.spoken(p.duration)} · perfil ${p.profile === "brief" ? "breu" : "extens"}`;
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
    setReady(false);
    const id = new URLSearchParams(location.search).get("v");
    if (id) return openProject(id);
    loadProjects();
  }

  init();
})();
