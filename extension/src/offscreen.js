// Documento offscreen: reproduce la confirmación hablada cuando la pestaña no tiene script de contenido.
const audio = new Audio();
chrome.runtime.onMessage.addListener((m, _sender, reply) => {
  if (m.target !== "offscreen" || m.type !== "playPrompt" || !/^\w+$/.test(m.name)) return;
  audio.src = chrome.runtime.getURL(`audio/${m.name}.mp3`);
  audio.volume = Math.min(1, Math.max(0, Number(m.volume) || 1));
  audio.play().then(() => reply({ ok: true }), () => reply({ ok: false }));
  return true;
});
