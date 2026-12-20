"""The chat turn sees the last drop, even when it took multiple HTTP requests."""
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw


def test_last_upload_context(tmp_path):
    script = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN, args: ["--no-sandbox"]});
  try {
    const page = await browser.newPage();
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__marquisSseReady);
    const chunks = [];
    await page.route("**/api/upload", route => {
      const names = chunks.shift();
      if (!names) return route.fulfill({status: 400, json: {error: "failed"}});
      return route.fulfill({json: {uploaded: names.length, filenames: names, tables_added: []}});
    });
    await page.route("**/api/ask", route => route.fulfill({json: {}}));
    async function drop(names, failLast = false) {
      for (let i = 0; i < names.length; i += 100) chunks.push(names.slice(i, i+100));
      if (failLast) chunks[chunks.length - 1] = null;
      await page.setInputFiles("#shell-file-picker", names.map((_,i) => ({
        name: "local" + i + ".pdf", mimeType: "application/pdf", buffer: Buffer.from("pdf")
      })));
      await page.waitForFunction(() => !document.querySelector("#shell-add-sources-btn").disabled);
      const ask = page.waitForRequest(req => req.url().endsWith("/api/ask"));
      await page.fill("#prompt-input", "run ocr on the pages i just uploaded");
      await page.click("#prompt-submit");
      return (await ask).postDataJSON().ui_context;
    }
    const batch = Array.from({length: 101}, (_,i) => i + ".pdf");
    const first = await drop(["b.pdf"]);
    const second = await drop(batch);
    const failed = await drop(batch, true);
    const large = await drop(batch.map(name => "a".repeat(200) + name));
    console.log(JSON.stringify({first, second, failed, large}));
  } finally { await browser.close(); }
})();
"""
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        data = _run_pw(script, {"url": srv.url})
    assert data["first"]["last_uploaded_files"] == ["b.pdf"]
    assert data["second"]["last_uploaded_files"] == [f"{i}.pdf" for i in range(101)]
    assert "last_uploaded_files" not in data["failed"]
    assert "last_uploaded_files" not in data["large"]
    assert data["large"]["last_upload_count"] == 101
