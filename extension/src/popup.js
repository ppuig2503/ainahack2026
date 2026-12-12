(async () => {
  const { label } = Descriu;
  const button = document.getElementById("toggle");
  const status = document.getElementById("status");
  document.title = label("name");
  document.getElementById("name").textContent = label("toggleName");
  document.getElementById("shortcutHelp").textContent = label("shortcutChange");

  function render(enabled) {
    button.setAttribute("aria-pressed", String(enabled));
    document.getElementById("state").textContent = label(enabled ? "stateOn" : "stateOff");
  }
  const say = key => { status.textContent = key ? label(key) : ""; };

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const ask = type => chrome.runtime.sendMessage({ type, tabId: tab?.id })
    .catch(() => ({ enabled: false, status: "genericError" }));
  chrome.runtime.onMessage.addListener((message, sender) => {
    if (message.type === "streamStatus" && sender.tab?.id === tab?.id) status.textContent = message.text;
  });
  const initial = await ask("getState");
  render(initial.enabled);
  if (initial.enabled && tab?.id != null) {
    const stream = await chrome.tabs.sendMessage(tab.id, { command: "getStreamStatus" }).catch(() => null);
    if (stream) status.textContent = stream.text;
  }
  button.focus();

  button.onclick = async () => {
    const result = await ask("toggle");
    render(result.enabled);
    say(result.status);
  };

  const commands = await chrome.commands.getAll();
  const shortcut = commands.find(c => c.name === "toggle")?.shortcut;
  document.getElementById("shortcut").textContent = shortcut
    ? label("shortcut", [shortcut.replace(/Shift/g, "Maj")]) : label("shortcutNone");
})();
