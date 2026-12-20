"""Chromium E2E for the chat panel's missing-key card: a retry with another provider answers it, before and after reload."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pyarrow as pa
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from conftest import fake_action
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_FIXTURE_GEOCODE = '''
PARAMS = [
    {"name": "table", "type": "table", "label": "Table"},
    {"name": "provider", "type": "text", "label": "Provider"},
]

def run(bucket, params):
    if params.get("provider") != "photon":
        return {"missing_secret": {"env_var": "GEOCODIO_API_KEY", "provider": "geocodio",
                                   "alternatives": [{"provider": "photon", "label": "Photon (no API key)", "needs_key": False}]}}
    return {"table": "countries", "rows": 2, "matched": 1, "missing": 1, "missing_col": "capital"}
'''

_RETRY_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [], consoleErrors = [], retryPosts = [], exportUrls = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/api/actions/geocode")) retryPosts.push(r.url());
  });
  const turnSel = `#chat-log .chat-turn[data-turn-id="${cfg.turnId}"]`;
  const snap = () => page.evaluate((sel) => {
    const turn = document.querySelector(sel);
    const secret = turn?.querySelector(".chat-secret");
    return {
      answered: Boolean(secret?.classList.contains("is-answered")),
      secretText: secret?.textContent.trim() || "",
      buttons: [...(turn?.querySelectorAll(".chat-secret .chat-btn") || [])].map((b) => b.textContent.trim()),
      jobs: [...(turn?.querySelectorAll(".chat-job") || [])].map((j) => j.dataset.status),
      lastJobButtons: [...(turn?.querySelectorAll(".chat-job:last-child .chat-btn, .chat-turn > .chat-job:last-of-type .chat-btn") || [])].map((b) => b.textContent.trim()),
      order: [...(turn?.children || [])].map((c) => c.className.split(" ")[0]),
    };
  }, turnSel);
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForSelector(`${turnSel} .chat-secret .chat-btn`, { timeout: 10000 });
  const before = await snap();

  const photon = page.locator(`${turnSel} .chat-secret .chat-btn`, { hasText: "Photon" });
  await photon.click();
  await photon.click({ timeout: 1000 }).catch(() => {});
  await page.waitForSelector(`${turnSel} .chat-secret.is-answered`, { timeout: 15000 });
  await page.waitForFunction((sel) => [...document.querySelectorAll(`${sel} .chat-job`)].some((j) => j.dataset.status === "done"), turnSel, { timeout: 15000 });
  const after = await snap();

  await page.reload();
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForSelector(`${turnSel} .chat-secret.is-answered`, { timeout: 10000 });
  const reloaded = await snap();

  await page.locator(`${turnSel} .chat-job[data-status="done"] .chat-btn`, { hasText: "Show 1 missing" }).click();
  await page.waitForSelector(".pane #missing-banner", { timeout: 10000 });
  await page.waitForFunction(() => {
    const pane = [...document.querySelectorAll(".pane")].find((p) => p.querySelector("#missing-banner"));
    return (pane?.querySelector("#row-count")?.textContent || "").startsWith("1 ");
  }, null, { timeout: 10000 });
  const missingPane = page.locator(".pane", { has: page.locator("#missing-banner") });
  const download = page.waitForEvent("download", { timeout: 10000 }).catch(() => null);
  await missingPane.locator("#table-export-csv-btn").click();
  const dl = await download;
  if (dl) exportUrls.push(dl.url());

  console.log(JSON.stringify({ before, after, reloaded, retryPosts, exportUrls, pageErrors, consoleErrors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_key_card_retry_answers_request_and_survives_reload(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    calls = []

    def model(messages, info):
        calls.append(1)
        if len(calls) > 1:
            return ModelResponse(parts=[TextPart("Stopped")])
        args = {"name": "geocode", "wait": True, "params": {"table": "countries"}}
        return ModelResponse(parts=[TextPart("Geocoding countries."), ToolCallPart("run_action", args)])

    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("countries", pa.table({"Country": ["Malta", "India"], "capital": [None, "Delhi"]}), key="Country")
        fake_action(rt, "geocode", _FIXTURE_GEOCODE)
        turn = rt.store.create_turn("put the countries on a map")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        assert rt.store.get_turn(turn["id"])["status"] == "done"
        with ShellServer(rt) as srv:
            out = _run_pw(_RETRY_JS, {"url": srv.url, "turnId": turn["id"]})

    assert out["pageErrors"] == [] and out["consoleErrors"] == []
    before = out["before"]
    assert not before["answered"]
    assert before["buttons"] == ["Add key", "Retry", "Use Photon (no API key) instead"]
    assert before["jobs"] == ["needs_input"]

    # One click starts one retry, linked to the original turn; the second click lands on a disabled or answered card.
    assert len(out["retryPosts"]) == 1 and f"turn_id={turn['id']}" in out["retryPosts"][0]

    for state in (out["after"], out["reloaded"]):
        assert state["answered"], state
        assert state["buttons"] == [], state
        assert "Retried as" in state["secretText"]
        # The old attempt stays as history; the retry's job card comes last, after the reply.
        assert state["jobs"] == ["superseded", "done"], state
        assert state["order"][-1] == "chat-job", state
        assert state["order"].index("chat-reply") < state["order"].index("chat-job")

    assert len(out["exportUrls"]) == 1 and "missing=capital" in out["exportUrls"][0]


_STILL_MISSING_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  const turnSel = `#chat-log .chat-turn[data-turn-id="${cfg.turnId}"]`;
  const snap = () => page.evaluate((sel) => {
    const turn = document.querySelector(sel);
    return {
      answered: Boolean(turn?.querySelector(".chat-secret.is-answered")),
      buttons: [...(turn?.querySelectorAll(".chat-secret .chat-btn") || [])].map((b) => b.textContent.trim()),
      jobs: [...(turn?.querySelectorAll(".chat-job") || [])].map((j) => j.dataset.status),
    };
  }, turnSel);
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForSelector(`${turnSel} .chat-secret .chat-btn`, { timeout: 10000 });
  await page.locator(`${turnSel} .chat-secret .chat-btn`, { hasText: "Retry" }).click();
  await page.waitForFunction((sel) => {
    const jobs = [...document.querySelectorAll(`${sel} .chat-job`)];
    return jobs.length === 2 && jobs.every((j) => j.dataset.status !== "running");
  }, turnSel, { timeout: 15000 });
  const after = await snap();
  await page.reload();
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.waitForFunction((sel) => document.querySelectorAll(`${sel} .chat-job`).length === 2, turnSel, { timeout: 10000 });
  const reloaded = await snap();
  console.log(JSON.stringify({ after, reloaded, pageErrors }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_retry_still_missing_key_keeps_one_waiting_job(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    calls = []

    def model(messages, info):
        calls.append(1)
        if len(calls) > 1:
            return ModelResponse(parts=[TextPart("Stopped")])
        return ModelResponse(parts=[ToolCallPart("run_action", {"name": "geocode", "wait": True, "params": {"table": "countries"}})])

    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("countries", pa.table({"Country": ["Malta"]}), key="Country")
        fake_action(rt, "geocode", _FIXTURE_GEOCODE)
        turn = rt.store.create_turn("put the countries on a map")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        with ShellServer(rt) as srv:
            out = _run_pw(_STILL_MISSING_JS, {"url": srv.url, "turnId": turn["id"]})

    assert out["pageErrors"] == []
    for state in (out["after"], out["reloaded"]):
        # The retry asked again: the first attempt is history, the retry is the one waiting, and the card stays live.
        assert state["jobs"] == ["superseded", "needs_input"], state
        assert not state["answered"], state
        assert state["buttons"] == ["Add key", "Retry", "Use Photon (no API key) instead"], state
