/*
 * Descriu: client HTTP de l'estudi (/studio/...). Tots els errors surten com a `Error` amb el missatge
 * en català del servidor (camp `detail`) o un de genèric si no n'hi ha.
 */
(() => {
  "use strict";

  const GENERIC = "No s'ha pogut completar l'operació. Torna-ho a provar.";

  async function request(path, { method = "GET", json, body } = {}) {
    let res;
    try {
      res = await fetch(path, {
        method,
        headers: json === undefined ? undefined : { "Content-Type": "application/json" },
        body: json === undefined ? body : JSON.stringify(json),
      });
    } catch {
      throw new Error("No hi ha connexió amb el servidor.");
    }
    if (!res.ok) throw new Error(await errorText(res));
    return res.status === 204 ? null : res.json();
  }

  async function errorText(res) {
    try {
      const data = await res.json();
      if (typeof data.detail === "string") return data.detail;
      if (Array.isArray(data.detail) && data.detail[0]) return String(data.detail[0].msg || GENERIC).replace(/^Value error, /, "");
    } catch { /* no era JSON */ }
    return GENERIC;
  }

  const enc = encodeURIComponent;

  /** Puja amb XHR per poder mostrar el progrés d'enviament (fetch no en dona). */
  function upload(file, { context, profile, onProgress, onSent }) {
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("context", context);
    form.append("profile", profile);
    const xhr = new XMLHttpRequest();
    const done = new Promise((resolve, reject) => {
      xhr.open("POST", "/studio/upload");
      xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
      xhr.upload.onload = () => { if (onSent) onSent(); };
      xhr.onerror = () => reject(new Error("S'ha perdut la connexió durant la pujada."));
      xhr.onabort = () => reject(Object.assign(new Error("Pujada cancel·lada."), { aborted: true }));
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch { /* resposta no JSON */ }
        if (xhr.status >= 200 && xhr.status < 300 && data) return resolve(data);
        reject(new Error((data && typeof data.detail === "string" && data.detail) || GENERIC));
      };
      xhr.send(form);
    });
    return { promise: done, abort: () => xhr.abort() };
  }

  window.DescriuApi = {
    config: () => request("/studio/config"),
    projects: () => request("/studio/projects"),
    project: (id) => request(`/studio/${enc(id)}`),
    manifest: (id) => request(`/studio/${enc(id)}/manifest`),
    saveManifest: (id, payload) => request(`/studio/${enc(id)}/manifest`, { method: "PUT", json: payload }),
    restore: (id) => request(`/studio/${enc(id)}/manifest/restore`, { method: "POST" }),
    synthesize: (id, payload) => request(`/studio/${enc(id)}/synthesize`, { method: "POST", json: payload }),
    exportAs: (id, kind, audioFormat) =>
      request(`/studio/${enc(id)}/exports`, { method: "POST", json: { kind, audio_format: audioFormat || "wav" } }),
    upload,
  };
})();
