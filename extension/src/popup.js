(async () => {
  const { defaults, label, backendURL } = Descriu;
  document.title = label("name");
  for (const el of document.querySelectorAll("[data-msg]")) el.textContent = label(el.dataset.msg);

  function render(key, value) {
    const field = document.getElementById(key);
    if (field.type === "checkbox") field.checked = value;
    else field.value = value;
    if (field.type === "range") {
      document.getElementById(key + "Value").textContent = value + " %";
      field.setAttribute("aria-valuetext", value + " %");
    }
  }

  for (const [key, value] of Object.entries(await chrome.storage.sync.get(defaults))) {
    render(key, value);
    const field = document.getElementById(key);
    if (field.type === "range") field.oninput = () => render(key, field.value);
    field.onchange = () => {
      let next = field.value;
      if (field.type === "checkbox") next = field.checked;
      if (field.type === "range") next = Number(next);
      if (key === "backend") {
        next = backendURL(next);
        field.setAttribute("aria-invalid", String(!next));
        document.getElementById("backendError").textContent = next ? "" : label("badBackend");
        if (!next) return;
      }
      void chrome.storage.sync.set({ [key]: next });
    };
  }
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "sync") return;
    for (const [key, change] of Object.entries(changes)) {
      if (key in defaults) render(key, change.newValue ?? defaults[key]);
    }
  });
})();
