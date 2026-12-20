"""Chromium E2E for agent-started jobs waiting on a countdown in the chat panel.

Pending jobs are faked: /api/state is rewritten with page.route and later job updates are
dispatched on the shell's own EventSource, so the real app.js handlers and chat panel render them.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pyarrow as pa
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const pageErrors = [], consoleErrors = [], log = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("request", (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith("/api/jobs/") && r.method() === "POST") log.push(`POST ${u.pathname}`);
    if (u.pathname === "/api/actions/geocode" && r.method() === "GET") log.push(`GET ${u.pathname}`);
  });
  // Keep the shell's EventSource reachable so the test can deliver job updates through app.js's own listeners.
  await page.addInitScript(() => {
    const Real = window.EventSource;
    window.EventSource = function (...args) { const es = new Real(...args); window.__testEs = es; return es; };
    window.EventSource.prototype = Real.prototype;
    Object.assign(window.EventSource, { CONNECTING: 0, OPEN: 1, CLOSED: 2 });
  });

  const now = Date.now() / 1000;
  const pending = (id, extra = {}) => ({
    job_id: id, action: "geocode", title: "Geocode", status: "pending", turn_id: cfg.turnId,
    countdown_seconds: 20, run_at: now + 10, started_at: now,
    params: { table: "countries", provider: "photon", columns: ["Country", "capital"], note: "", extra: null,
              query: "a very long free-text value that should be cut short in the summary line" },
    ...extra,
  });
  const jobs = new Map(["j_run", "j_cancel", "j_change", "j_late", "j_fail"].map((id) => [id, pending(id)]));
  // Cancelled during its countdown just before this page loaded.
  jobs.set("j_prev", pending("j_prev", { status: "stopped", error: "Cancelled", finished_at: now - 2, run_at: null }));
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.jobs = [...(body.jobs || []), ...jobs.values()];
    await route.fulfill({ response: res, json: body });
  });
  await page.route("**/api/jobs", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.jobs = [...(body.jobs || []), ...jobs.values()];
    await route.fulfill({ response: res, json: body });
  });
  // j_late's countdown has already ended, so the server declines; j_fail's request errors.
  await page.route(/\/api\/jobs\/[^/]+\/(start|stop)$/, (route) => {
    const [, id, verb] = new URL(route.request().url()).pathname.match(/\/api\/jobs\/([^/]+)\/(start|stop)$/);
    if (id === "j_fail") return route.fulfill({ status: 500, json: { ok: false, error: "Server unavailable" } });
    const ok = id !== "j_late";
    return route.fulfill({ json: verb === "start" ? { ok: true, job_id: id, started: ok } : { ok: true, job_id: id, stopped: ok } });
  });
  const push = (job) => {
    jobs.set(job.job_id, job);
    return page.evaluate((j) => window.__testEs.dispatchEvent(new MessageEvent("job_updated", { data: JSON.stringify(j) })), job);
  };

  const turnSel = `#chat-log .chat-turn[data-turn-id="${cfg.turnId}"]`;
  const rowSel = (id) => `${turnSel} .chat-job[data-job-id="${id}"]`;
  const snapRow = (id) => page.evaluate((sel) => {
    const row = document.querySelector(sel);
    if (!row) return null;
    const fill = row.querySelector(".chat-pending-bar > span");
    const m = fill ? new DOMMatrix(getComputedStyle(fill).transform) : null;
    return {
      status: row.dataset.status,
      text: row.querySelector(".chat-pending-line")?.textContent.replace(/\s+/g, " ").trim() || "",
      buttons: [...row.querySelectorAll(".chat-btn")].map((b) => b.textContent.trim()),
      hasBar: Boolean(fill),
      scale: m ? m.a : null,
      animations: fill ? fill.getAnimations().length : 0,
    };
  }, rowSel(id));

  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true && window.__testEs, null, { timeout: 15000 });
  await page.waitForSelector(`${rowSel("j_change")}[data-status="pending"]`, { timeout: 10000 });
  await page.waitForTimeout(300);
  const initial = await snapRow("j_change");
  const prevToast = await page.evaluate(() => Boolean(document.querySelector('.job-toast[data-job-id="j_prev"]')));
  // An unrelated update re-renders the panel mid-countdown; the bar keeps counting from run_at.
  await push({ job_id: "j_other", action: "read_text", status: "running", turn_id: "elsewhere", started_at: now });
  await page.waitForTimeout(500);
  const afterRerender = await snapRow("j_change");

  const ordinaryUser = await page.evaluate((sel) => document.querySelector(`${sel} .chat-user`)?.textContent.trim() || "", turnSel);
  if (cfg.shot) await page.locator("#chat-panel").screenshot({ path: cfg.shot });

  // Cancel first, while no other geocode job is running (a running one would hide a Stopped toast anyway).
  await page.click(`${rowSel("j_cancel")} .chat-btn:text-is("Cancel")`);
  await page.waitForTimeout(200);
  await push({ ...jobs.get("j_cancel"), status: "stopped", error: "Cancelled", finished_at: Date.now() / 1000, run_at: null });
  await page.waitForSelector(`${rowSel("j_cancel")}[data-status="stopped"]`, { timeout: 5000 });
  // A later data change refreshes /api/state, which now lists the job as stopped; the toast must stay away.
  await page.evaluate(() => window.__testEs.dispatchEvent(new MessageEvent("data_changed", { data: "{}" })));
  await page.waitForTimeout(750);
  const cancelled = { ...(await snapRow("j_cancel")),
    toast: await page.evaluate(() => Boolean(document.querySelector('.job-toast[data-job-id="j_cancel"]'))) };
  await page.click(`${rowSel("j_run")} .chat-btn:text-is("Run now")`);
  await page.waitForTimeout(200);
  await push({ ...jobs.get("j_run"), status: "running", done: 1, total: 4 });
  await page.waitForSelector(`${rowSel("j_run")}[data-status="running"]`, { timeout: 5000 });
  const ran = await snapRow("j_run");


  // Declined requests leave the row and explain why; Change settings opens no dialog for a job it could not stop.
  const noteOf = (id) => page.evaluate((sel) => document.querySelector(`${sel} .chat-pending-note`)?.textContent.trim() || "", rowSel(id));
  await page.click(`${rowSel("j_late")} .chat-btn:text-is("Change settings")`);
  await page.waitForFunction((sel) => document.querySelector(`${sel} .chat-pending-note`), rowSel("j_late"), { timeout: 5000 });
  await page.waitForTimeout(300);
  const late = { change: await noteOf("j_late"), dialogOpen: await page.evaluate(() => Boolean(document.querySelector("dialog[open]"))) };
  await page.click(`${rowSel("j_late")} .chat-btn:text-is("Cancel")`);
  await page.waitForTimeout(300);
  late.cancel = await noteOf("j_late");
  await page.click(`${rowSel("j_late")} .chat-btn:text-is("Run now")`);
  await page.waitForTimeout(300);
  late.run = await noteOf("j_late");
  await page.click(`${rowSel("j_fail")} .chat-btn:text-is("Run now")`);
  await page.waitForFunction((sel) => document.querySelector(`${sel} .chat-pending-note`), rowSel("j_fail"), { timeout: 5000 });
  const failed = { note: await noteOf("j_fail"), status: await page.evaluate((sel) => document.querySelector(sel)?.dataset.status, rowSel("j_fail")) };

  await page.click(`${rowSel("j_change")} .chat-btn:text-is("Change settings")`);
  await page.waitForSelector('form[data-action-name="geocode"] select[name="provider"]', { timeout: 10000 });
  const dialog = await page.evaluate(() => ({
    provider: document.querySelector('form[data-action-name="geocode"] select[name="provider"]').value,
  }));
  if (cfg.dialogShot) await page.screenshot({ path: cfg.dialogShot });

  console.log(JSON.stringify({ initial, afterRerender, ordinaryUser, ran, cancelled, dialog, late, failed, prevToast, log, pageErrors,
    consoleErrors: consoleErrors.filter((t) => !t.includes("Failed to load resource")) }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_chromium_pending_job_row(tmp_path: Path) -> None:
    def model(messages, info):
        return ModelResponse(parts=[TextPart("Geocoding countries shortly.")])

    shot_dir = os.environ.get("W4_CHAT_SHOT_DIR")
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("countries", pa.table({"Country": ["Malta", "India"], "capital": [None, "Delhi"]}), key="Country")
        turn = rt.store.create_turn("put the countries on a map")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        with ShellServer(rt) as srv:
            out = _run_pw(_JS, {
                "url": srv.url, "turnId": turn["id"],
                "shot": f"{shot_dir}/pending-job.png" if shot_dir else None,
                "dialogShot": f"{shot_dir}/change-settings-dialog.png" if shot_dir else None,
            })

    assert out["pageErrors"] == [] and out["consoleErrors"] == [], out

    initial = out["initial"]
    assert initial["status"] == "pending"
    assert initial["buttons"] == ["Run now", "Change settings", "Cancel"]
    # Settings summary: arrays joined, empty values skipped, long values cut.
    text = initial["text"]
    assert text.startswith("Geocode")
    assert "table: countries" in text and "provider: photon" in text and "columns: Country, capital" in text
    assert "note:" not in text and "extra:" not in text
    assert "query: a very long free-text value that should …" in text and "summary line" not in text
    # The bar starts from run_at: 10 s of a 20 s countdown left, so about half full, and still shrinking after a re-render.
    assert initial["hasBar"] and initial["animations"] == 1
    assert 0.4 < initial["scale"] < 0.52, initial
    assert out["afterRerender"]["animations"] == 1
    assert 0.35 < out["afterRerender"]["scale"] < initial["scale"], out["afterRerender"]

    assert out["ran"]["status"] == "running" and out["ran"]["text"] == "" and not out["ran"]["hasBar"]
    assert out["cancelled"]["status"] == "stopped" and out["cancelled"]["buttons"] == []
    # A countdown cancelled before it ran leaves no "Stopped" toast behind.
    assert out["cancelled"]["toast"] is False
    assert out["prevToast"] is False

    log = out["log"]
    assert "POST /api/jobs/j_run/start" in log
    assert "POST /api/jobs/j_cancel/stop" in log
    assert "POST /api/jobs/j_change/start" not in log and "POST /api/jobs/j_run/stop" not in log
    # Change settings stops the countdown first, then opens the action dialog prefilled from the job's params.
    assert "POST /api/jobs/j_change/stop" in log and "GET /api/actions/geocode" in log
    assert log.index("POST /api/jobs/j_change/stop") < log.index("GET /api/actions/geocode")
    assert out["dialog"]["provider"] == "photon"
    # The server declined because the countdown had ended: no dialog, and the row says so.
    late = out["late"]
    assert late["dialogOpen"] is False and "already started" in late["change"], late
    assert "already started" in late["cancel"] and "already started" in late["run"], late
    assert "POST /api/jobs/j_late/stop" in log and not any(e.startswith("GET /api/actions/geocode") for e in log[:log.index("POST /api/jobs/j_change/stop")]), log
    # A failed request shows its error and leaves the job pending.
    assert out["failed"]["status"] == "pending" and "Server unavailable" in out["failed"]["note"], out["failed"]
    assert out["ordinaryUser"] == "put the countries on a map"
