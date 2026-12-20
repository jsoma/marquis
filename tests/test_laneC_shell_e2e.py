"""Chromium E2E for the shell's chat attachments, agent question cards and self-clearing job toasts."""
from __future__ import annotations

from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from conftest import fake_action
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_HEADER = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
async function open() {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  return { browser, page, errors };
}
"""

_CHAT_JS = _HEADER + r"""
(async () => {
  const { browser, page, errors } = await open();
  const asks = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/api/ask")) asks.push(JSON.parse(r.postData() || "{}")); });

  // 1. Attach a file to the next message, then send it. Sending while the upload is in flight keeps the draft.
  await page.route("**/api/chat-attachments", async (route) => { await new Promise((r) => setTimeout(r, 1200)); await route.continue(); });
  await page.fill("#prompt-input", "extract vendor from batch.pdf");
  await page.setInputFiles("#chat-attach-input", { name: "sample.png", mimeType: "image/png", buffer: Buffer.from(cfg.png, "base64") });
  await page.waitForSelector("#chat-attachments .chat-attachment-chip.is-uploading");
  const submitDisabledWhileUploading = await page.$eval("#prompt-submit", (b) => b.disabled);
  await page.press("#prompt-input", "Enter");
  await page.waitForTimeout(150);
  const draftWhileUploading = await page.inputValue("#prompt-input");
  const asksWhileUploading = asks.length;
  await page.waitForFunction(() => {
    const chip = document.querySelector("#chat-attachments .chat-attachment-chip");
    return chip && !chip.classList.contains("is-uploading");
  }, null, { timeout: 10000 });
  const pendingChip = await page.textContent("#chat-attachments .chat-attachment-chip");
  await page.click("#prompt-submit");

  // 2. The agent asks a question; answer it with an option.
  await page.waitForSelector(".chat-question .chat-option", { timeout: 15000 });
  const options = await page.$$eval(".chat-question .chat-option-label", (els) => els.map((e) => e.textContent.trim()));
  const firstTurnChips = await page.$$eval(".chat-turn .chat-user .chat-attachment-chip", (els) => els.map((e) => e.textContent.trim()));
  await page.setInputFiles("#chat-attach-input", { name: "later.png", mimeType: "image/png", buffer: Buffer.from(cfg.png, "base64") });
  await page.waitForFunction(() => {
    const chip = document.querySelector("#chat-attachments .chat-attachment-chip");
    return chip && !chip.classList.contains("is-uploading");
  }, null, { timeout: 10000 });
  await page.click(".chat-question .chat-option >> text=PDF");
  await page.waitForSelector(".chat-question.is-answered", { timeout: 15000 });
  await page.waitForFunction(() => [...document.querySelectorAll(".chat-reply")].some((r) => r.textContent.includes("Using PDF")), null, { timeout: 15000 });
  const receipt = await page.textContent(".chat-question.is-answered");
  const composerAfterAnswer = await page.$$eval("#chat-attachments .chat-attachment-chip > span", (els) => els.map((e) => e.textContent.trim()));
  const askUserPills = await page.$$eval(".chat-tool .chat-tool-name", (els) => els.filter((e) => e.textContent.trim() === "ask_user").length);

  await page.reload();
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForSelector(".chat-question.is-answered", { timeout: 10000 });
  const reloaded = {
    receipt: await page.textContent(".chat-question.is-answered"),
    openOptions: await page.$$eval(".chat-question:not(.is-answered) .chat-option", (els) => els.length),
    chips: await page.$$eval(".chat-turn .chat-user .chat-attachment-chip", (els) => els.map((e) => e.textContent.trim())),
  };
  const files = await page.evaluate(async () => (await (await fetch("/api/state")).json()).files || []);
  console.log(JSON.stringify({ composerAfterAnswer, submitDisabledWhileUploading, draftWhileUploading, asksWhileUploading, askUserPills, pendingChip, options, firstTurnChips, receipt, reloaded, asks, fileCount: files.length, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

_TOASTS_JS = _HEADER + r"""
(async () => {
  const { browser, page, errors } = await open();
  // A finished job's toast clears itself. Dismissing the last toast while hovering it must not leave the stack "hovered".
  const runQuick = () => page.evaluate(() => fetch("/api/actions/quick?background=1", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: {} }) }));
  await runQuick();
  await page.waitForSelector('#job-toasts .job-toast[data-status="done"]', { timeout: 15000 });
  await page.click('#job-toasts .job-toast[data-status="done"] .job-dismiss-btn');
  await page.waitForFunction(() => !document.querySelector('#job-toasts .job-toast'), null, { timeout: 5000 });
  await page.mouse.move(400, 300);
  await runQuick();
  await page.waitForSelector('#job-toasts .job-toast[data-status="done"]', { timeout: 15000 });
  const t0 = Date.now();
  await page.waitForFunction(() => !document.querySelector('#job-toasts .job-toast[data-status="done"]'), null, { timeout: 12000 });
  const clearedAfterMs = Date.now() - t0;
  console.log(JSON.stringify({ clearedAfterMs, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

_PNG_1PX = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="


def test_chromium_chat_attachment_and_question_card(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    calls = []

    def model(messages, info):
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("ask_user", {
                "question": "Send the PDF pages or only their text?",
                "options": [{"id": "pdf", "label": "PDF", "description": "Costlier, with highlight boxes"},
                            {"id": "text", "label": "Text", "description": "Cheaper, may miss layout"}],
            })])
        return ModelResponse(parts=[TextPart("Using PDF")])

    with ShellRuntime(tmp_path / "proj") as rt:
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        with ShellServer(rt) as srv:
            out = _run_pw(_CHAT_JS, {"url": srv.url, "png": _PNG_1PX})

    assert out["errors"] == []
    assert out["askUserPills"] == 0
    assert out["submitDisabledWhileUploading"] is True
    assert out["draftWhileUploading"] == "extract vendor from batch.pdf" and out["asksWhileUploading"] == 0
    assert out["pendingChip"].startswith("sample.png")
    assert out["firstTurnChips"] == ["sample.png"]
    assert out["options"] == ["PDF", "Text"]
    first, answer = out["asks"]
    assert [a["name"] for a in first["attachments"]] == ["sample.png"] and first["attachments"][0]["id"]
    assert "question_id" not in first
    assert answer["prompt"] == "PDF" and answer["question_id"]
    # Answering a choice card does not send files waiting in the composer.
    assert "attachments" not in answer and out["composerAfterAnswer"] == ["later.png"]
    assert "Answered: PDF" in out["receipt"]
    assert "Answered: PDF" in out["reloaded"]["receipt"] and out["reloaded"]["openOptions"] == 0
    assert out["reloaded"]["chips"] == ["sample.png"]
    # Attachments are one-off: nothing was added to the project's files.
    assert out["fileCount"] == 0


def test_chromium_done_toasts_clear(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        fake_action(rt, "quick", "def run(bucket, params):\n    return {'ok': True}\n")
        with ShellServer(rt) as srv:
            out = _run_pw(_TOASTS_JS, {"url": srv.url})

    assert out["errors"] == []
    assert 3500 <= out["clearedAfterMs"] <= 9000
