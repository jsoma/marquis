"""Chromium E2E for links in chat replies: in-app `#` links are marked, `javascript:` links are dropped."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_CHAT_LINKS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const consoleErrors = [], pageErrors = [], badResponses = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    await page.fill("#prompt-input", "Show me the motion clip and page 2");
    await page.click("#prompt-submit");
    await page.waitForFunction(() =>
      Boolean(document.querySelector('#chat-log .chat-turn[data-status="done"] .chat-reply')),
      null, { timeout: 15000 });

    const replySnap = await page.evaluate(() => {
      const turns = document.querySelectorAll("#chat-log .chat-turn");
      const turn = turns[turns.length - 1];
      const reply = turn?.querySelector(".chat-reply");
      const linkedAnchors = Array.from(document.querySelectorAll("#chat-log a[href]")).map((a) => ({
        cls: a.className,
        href: a.getAttribute("href"),
        text: a.textContent,
      }));
      return {
        turnCount: turns.length,
        prompt: turn?.querySelector(".chat-user")?.textContent || "",
        replyVisible: Boolean(reply && reply.offsetParent !== null),
        replyText: reply?.textContent || "",
        xssText: Array.from(reply?.querySelectorAll("a") || []).filter((a) => a.textContent === "xss").map((a) => a.getAttribute("href")),
        javascriptHrefs: Array.from(document.querySelectorAll("#chat-log [href], #chat-log [src]"))
          .map((n) => n.getAttribute("href") || n.getAttribute("src") || "")
          .filter((h) => /^\s*javascript:/i.test(h)),
        linkedAnchors,
      };
    });
    console.log(JSON.stringify({ ok: true, replySnap, consoleErrors, pageErrors, badResponses }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_chat_reply_links_are_marked_and_javascript_links_dropped(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:

        async def _agent_handler(turn: dict[str, Any]) -> None:
            rt.complete_turn(
                turn["id"],
                (
                    "Found the relevant evidence: see [Page 2](#browse?file=report.pdf&page=2), "
                    "listen to [Motion clip](#browse?file=meeting.wav&t0=0.4&t1=1.2), "
                    "and ignore [xss](javascript:alert(1))."
                ),
            )

        rt.agent_handler = _agent_handler
        with ShellServer(rt) as srv:
            out = _run_pw(_CHAT_LINKS_JS, {"url": srv.url})

    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    snap = out["replySnap"]
    assert snap["turnCount"] == 1
    assert snap["prompt"] == "Show me the motion clip and page 2"
    assert snap["replyVisible"] is True
    assert "Page 2" in snap["replyText"] and "Motion clip" in snap["replyText"]
    assert "#browse?" not in snap["replyText"]
    assert "xss" in snap["replyText"]
    assert snap["xssText"] in ([], [None])
    assert snap["javascriptHrefs"] == []
    assert snap["linkedAnchors"] == [
        {"cls": "reply-deep-link", "href": "#browse?file=report.pdf&page=2", "text": "Page 2"},
        {"cls": "reply-deep-link", "href": "#browse?file=meeting.wav&t0=0.4&t1=1.2", "text": "Motion clip"},
    ]
