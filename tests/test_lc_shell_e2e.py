"""Chromium E2E for the lighter shell: job cards and the Steps disclosure carry no coloured left bar (status shows in
text), and Search video fills its pane."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from conftest import fake_action
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _make_mp4, _run_pw

SHOT_DIR = os.environ.get("LC_SHOT_DIR", "")


def _shot(name: str) -> str:
    return str(Path(SHOT_DIR) / name) if SHOT_DIR else ""


_HEADER = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
async function open() {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  return { browser, page, errors };
}
const chatOpen = (page) => page.evaluate(() => !document.querySelector("#shell-app").classList.contains("chat-collapsed"));
"""

_CHAT_JS = _HEADER + r"""
(async () => {
  const { browser, page, errors } = await open();
  if (!(await chatOpen(page))) await page.click("#chat-toggle");
  const start = (name) => page.evaluate(([n, tid]) => fetch(`/api/actions/${n}?background=1&turn_id=${tid}`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: {} }) }), [name, cfg.turnId]);
  await start("quick_job");
  await page.waitForSelector('.chat-job[data-status="done"]', { timeout: 15000 });
  await start("bad_job");
  await page.waitForSelector('.chat-job[data-status="error"]', { timeout: 15000 });
  await start("slow_job");
  await page.waitForSelector('.chat-job[data-status="running"]', { timeout: 15000 });
  await page.click(".chat-activity > summary");
  await page.waitForTimeout(200);
  const style = (sel) => page.$eval(sel, (e) => {
    const cs = getComputedStyle(e);
    const detail = e.querySelector(".chat-job-detail");
    return { left: parseFloat(cs.borderLeftWidth), padLeft: parseFloat(cs.paddingLeft),
             detail: detail?.textContent.trim() || "", detailColor: detail ? getComputedStyle(detail).color : "" };
  });
  const cards = {
    running: await style('.chat-job[data-status="running"]'),
    done: await style('.chat-job[data-status="done"]'),
    error: await style('.chat-job[data-status="error"]'),
    steps: await style(".chat-activity"),
  };
  const buttons = await page.$$eval(".chat-job .chat-btn", (els) => els.map((b) => b.textContent.trim()));
  if (cfg.shot) await page.screenshot({ path: cfg.shot });
  await page.click('.chat-job[data-status="running"] .chat-btn');
  await page.waitForSelector('.chat-job[data-status="stopped"], .chat-job[data-status="error"]:nth-of-type(2)', { timeout: 15000 }).catch(() => {});
  console.log(JSON.stringify({ cards, buttons, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_job_cards_and_steps_have_no_left_bar(tmp_path: Path) -> None:
    calls = []

    def model(messages, info):
        calls.append(1)
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("list_actions", {})])
        return ModelResponse(parts=[TextPart("Started the jobs.")])

    with ShellRuntime(tmp_path / "proj") as rt:
        fake_action(rt, "quick_job", "def run(bucket, params):\n    return {'rows': 2, 'table': 'quick'}\n")
        fake_action(rt, "bad_job", "def run(bucket, params):\n    raise RuntimeError('geocoder refused the key')\n")
        fake_action(rt, "slow_job", "import time\n\ndef run(bucket, params):\n    time.sleep(60)\n    return {}\n")
        turn = rt.store.create_turn("run the jobs")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        with ShellServer(rt) as srv:
            out = _run_pw(_CHAT_JS, {"url": srv.url, "turnId": turn["id"], "shot": _shot("chat-jobs.png")})

    assert out["errors"] == []
    cards = out["cards"]
    for state in ("running", "done", "error", "steps"):
        assert cards[state]["left"] <= 1, (state, cards[state])
    assert cards["steps"]["padLeft"] <= 4, cards["steps"]
    # Error stays visibly red through the status text alone.
    assert cards["error"]["detail"].startswith("geocoder refused") or "geocoder" in cards["error"]["detail"], cards["error"]
    r, g, b = (int(x) for x in cards["error"]["detailColor"].strip("rgba()").split(",")[:3])
    assert r > 120 and r > g * 2 and r > b * 2, cards["error"]["detailColor"]
    assert cards["done"]["detail"] == "Done: quick"
    assert "Stop" in out["buttons"] and "Open quick" in out["buttons"]


_VIDEO_JS = _HEADER + r"""
(async () => {
  const { browser, page, errors } = await open();
  if (await chatOpen(page)) await page.click("#chat-toggle");
  await page.evaluate(() => window.marquis.openPanes([{ kind: "search", q: "remarks" }]));
  await page.waitForFunction(() => {
    const v = document.querySelector("#search-player video");
    return v && v.readyState >= 1 && v.getBoundingClientRect().width > 0;
  }, null, { timeout: 15000 });
  await page.waitForTimeout(300);
  const search = await page.$eval("#search-player", (p) => {
    const v = p.querySelector("video").getBoundingClientRect();
    const lane = p.querySelector(".tp-lane, .tp-bar")?.getBoundingClientRect();
    return { width: Math.round(v.width), height: Math.round(v.height), player: Math.round(p.getBoundingClientRect().width),
             laneWidth: lane ? Math.round(lane.width) : 0, vh: window.innerHeight };
  });
  if (cfg.searchShot) await page.screenshot({ path: cfg.searchShot });
  console.log(JSON.stringify({ search, errors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_search_video_fills_the_pane(tmp_path: Path) -> None:
    import laceleaf_tools as lt

    lt.register_transcriber("lc_shell_asr", lambda path: [{"text": "Opening remarks", "t0": 0.0, "t1": 2.0}], version="1")
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([_make_mp4(tmp_path / "clip.mp4", duration_s=3)])
        rt.bucket["files"].run(lt.transcribe_audio(engine="lc_shell_asr"), into="transcripts")
        with ShellServer(rt) as srv:
            out = _run_pw(_VIDEO_JS, {"url": srv.url.rstrip("/") + "/", "searchShot": _shot("search-video.png")})
    assert out["errors"] == []
    v = out["search"]
    assert v["width"] > 400, v
    # The video keeps its aspect and leaves room for the timeline below it.
    assert v["height"] <= v["vh"] * 0.62, v
    assert v["laneWidth"] > 400, v
