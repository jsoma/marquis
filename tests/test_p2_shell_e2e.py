"""Chromium E2E for Phase 2 shell fixes: chat markdown tables keep readable widths and a zero-row job card explains
itself without an Open button."""
from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from conftest import fake_action
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_CHAT_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForSelector(".chat-reply table td", { timeout: 10000 });
  const cellWidths = await page.$$eval(".chat-reply table tr td", (els) => els.slice(0, 3).map((e) => Math.round(e.getBoundingClientRect().width)));

  await page.evaluate((tid) => fetch(`/api/actions/empty_extract?background=1&turn_id=${tid}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: {} }) }), cfg.turnId);
  await page.waitForSelector('.chat-job[data-status="done"]', { timeout: 15000 });
  const empty = await page.$eval('.chat-job[data-status="done"]', (e) => ({
    detail: e.querySelector(".chat-job-detail")?.textContent.trim(),
    note: e.querySelector(".chat-job-note")?.textContent.trim() || "",
    buttons: [...e.querySelectorAll(".chat-btn")].map((b) => b.textContent.trim()),
  }));
  console.log(JSON.stringify({ cellWidths, empty, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_chat_tables_and_empty_job_note(tmp_path: Path) -> None:
    reply = "| file | vendor | amount |\n|---|---|---|\n| check-19.jpg | LEXISNEXIS RISK DATA MGT | $871.65 |"

    def model(messages, info):
        return ModelResponse(parts=[TextPart(reply)])

    with ShellRuntime(tmp_path / "proj") as rt:
        fake_action(rt, "empty_extract", "def run(bucket, params):\n"
                    "    return {'rows': 0, 'table': 'x', 'message': 'No matching document text. Run OCR first.'}\n")
        turn = rt.store.create_turn("show me the checks")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        assert rt.store.get_turn(turn["id"])["status"] == "done"
        with ShellServer(rt) as srv:
            out = _run_pw(_CHAT_JS, {"url": srv.url, "turnId": turn["id"]})

    assert out["errors"] == []
    # Markdown table cells keep readable widths instead of one letter per line.
    assert min(out["cellWidths"]) > 60, out["cellWidths"]
    # A finished job with no rows says why and offers no Open button for an empty table.
    assert out["empty"]["detail"] == "Done: no rows"
    assert "Run OCR first" in out["empty"]["note"] and out["empty"]["buttons"] == []
