const { defineConfig } = require("@playwright/test");
const path = require("node:path");
const python = path.resolve(__dirname, process.platform === "win32" ? ".test-venv/Scripts/python.exe" : ".test-venv/bin/python");

module.exports = defineConfig({
  testDir: "./tests", workers: 1, timeout: 45000,
  webServer: {
    command: '"' + python + '" mock/mock_server.py --page',
    url: "http://127.0.0.1:8765/watch", reuseExistingServer: false
  }
});
