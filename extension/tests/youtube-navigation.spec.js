const { test, expect, chromium } = require("@playwright/test");
const path = require("node:path");

test("activa i desactiva després de navegar des de la portada de YouTube", async () => {
  const dir = path.resolve(__dirname, "..");
  const ctx = await chromium.launchPersistentContext("", {
    headless: true, channel: "chromium",
    args: ["--disable-extensions-except=" + dir, "--load-extension=" + dir]
  });
  try {
    const worker = ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker");
    const page = ctx.pages()[0];
    await page.route("https://www.youtube.com/**", route => route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><html><body><main></main></body></html>"
    }));
    await page.goto("https://www.youtube.com/");
    await page.evaluate(() => {
      history.pushState({}, "", "/watch?v=TESTVIDEO01");
      document.querySelector("main").innerHTML = '<div id="movie_player"><video></video></div>';
      document.dispatchEvent(new Event("yt-navigate-finish"));
    });
    await expect(page.locator("#descriu-extension audio")).toBeAttached();

    const tabId = await worker.evaluate(async () => (await chrome.tabs.query({}))[0].id);
    const popup = await ctx.newPage();
    await popup.addInitScript(id => { chrome.tabs.query = async () => [{ id }]; }, tabId);
    await popup.goto(`chrome-extension://${new URL(worker.url()).host}/src/popup.html`);
    const button = popup.getByRole("button", { name: "Audiodescripció" });
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "false");
  } finally {
    await ctx.close();
  }
});
