(async () => {
  const { defaults, label, backendURL } = Descriu;
  document.title = label("optionsTitle");
  for (const el of document.querySelectorAll("[data-msg]")) el.textContent = label(el.dataset.msg);
  const field = document.getElementById("backend");
  field.value = (await chrome.storage.sync.get({ backend: defaults.backend })).backend;
  field.onchange = () => {
    const next = backendURL(field.value);
    field.setAttribute("aria-invalid", String(!next));
    document.getElementById("backendError").textContent = next ? "" : label("badBackend");
    if (next) void chrome.storage.sync.set({ backend: next });
  };
})();
