"""Chromium E2E for the split-pane shell: per-tab workspaces, chat steering through ui_command, and split Point export."""
from __future__ import annotations

import csv
import io

import laceleaf
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from browser_helpers import _run_pw
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, ShellServer

_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
  const errors = [];
  const watch = (page) => {
    page.on("pageerror", (e) => errors.push(e?.message || String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  };
  const open = async () => {
    const page = await ctx.newPage(); watch(page);
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    return page;
  };
  const ws = (page) => page.evaluate(() => window.marquis.workspace());
  const rowCount = (page) => page.locator(".pane #row-count").first().innerText();
  const out = {};

  const a = await open();
  const b = await open();
  await a.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "donors", as: "table", filter: { q: "Beta" } }]));
  await a.waitForFunction(() => (document.querySelector(".pane #row-count")?.textContent || "").startsWith("1 "), null, { timeout: 10000 });
  await b.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "donors", as: "table" }]));
  await b.waitForFunction(() => (document.querySelector(".pane #row-count")?.textContent || "").startsWith("3 "), null, { timeout: 10000 });
  out.tableText = await b.locator(".pane #records-table").innerText();

  await a.fill("#prompt-input", "Show these on a map and select Beta.");
  await a.click("#prompt-submit");
  await a.waitForFunction(() => window.marquis.workspace().panes.length === 2 && window.marquis.workspace().selection, null, { timeout: 20000 })
    .catch(async (e) => { throw new Error(`${e.message}\nworkspace=${JSON.stringify(await ws(a))}\nchat=${(await a.locator("#chat-log").innerText()).slice(0, 600)}`); });
  await a.waitForSelector(".pane laceleaf-map", { timeout: 10000 });
  out.steered = await ws(a);
  out.selbar = (await a.locator("#selbar").innerText()).replace(/\s+/g, " ").trim();
  await b.waitForTimeout(1000);
  out.other = await ws(b);

  await a.reload();
  await a.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await a.waitForFunction(() => (document.querySelector(".pane #row-count")?.textContent || "").startsWith("1 "), null, { timeout: 10000 });
  out.reloaded = await ws(a);
  out.reloadedRows = await rowCount(a);

  await b.check("#export-split-points");
  const download = b.waitForEvent("download", { timeout: 10000 });
  await b.click("#table-export-csv-btn");
  out.csv = await (await download).createReadStream().then((s) => new Promise((res) => {
    let text = ""; s.on("data", (c) => { text += c; }); s.on("end", () => res(text));
  }));
  out.errors = errors;
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.log(JSON.stringify({ fatal: String(e?.stack || e) })); process.exit(1); });
"""


def test_tabs_keep_their_own_panes_and_chat_steers_only_the_asking_tab(tmp_path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("donors", [
            {"name": "Alpha Co", "city": "Springfield", "home": laceleaf.Point(39.80, -89.64)},
            {"name": "Beta LLC", "city": "Austin", "home": laceleaf.Point(30.27, -97.74)},
            {"name": "Gamma Inc", "city": "Boston", "home": None},
        ], key="name", types={"home": laceleaf.Point})
        rt.bucket.set_bindings("donors", {"geo": {"kind": "geo", "column": "home"}})
        beta = rt.bucket.sql("SELECT unit_ref FROM donors WHERE name = 'Beta LLC'").fetchone()[0]

        prompts: list[str] = []

        def model(messages, info):
            if len(prompts):
                return ModelResponse(parts=[TextPart("Opened the map and selected Beta LLC.")])
            prompts.append(ModelMessagesTypeAdapter.dump_json(messages).decode())
            return ModelResponse(parts=[
                ToolCallPart("open_panes", {"panes": [{"kind": "table", "table": "donors", "as": "map", "filter": {"q": "Beta"}}], "replace": False}),
                ToolCallPart("select_row", {"table": "donors", "key": beta}),
            ])

        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        with ShellServer(rt) as srv:
            out = _run_pw(_JS, {"url": srv.url}, timeout=120)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == []

    steered = out["steered"]
    assert [(p["kind"], p.get("as")) for p in steered["panes"]] == [("table", "table"), ("table", "map")]
    assert steered["panes"][0]["filter"] == {"q": "Beta"}
    assert steered["selection"] == {"table": "donors", "key": beta}
    assert "Beta LLC" in out["selbar"]
    # The model saw the asking tab's filter in its ui_context.
    assert prompts and "Beta" in prompts[0] and "tab_id" not in prompts[0]

    other = out["other"]
    assert other["tab_id"] != steered["tab_id"]
    assert [(p["kind"], p.get("as")) for p in other["panes"]] == [("table", "table")]
    assert other["selection"] is None

    reloaded = out["reloaded"]
    assert reloaded["tab_id"] == steered["tab_id"]
    assert reloaded["panes"] == steered["panes"] and reloaded["selection"] == steered["selection"]
    assert out["reloadedRows"].startswith("1 ")

    assert "30.2700, -97.7400" in out["tableText"] and "[object Object]" not in out["tableText"]

    rows = list(csv.DictReader(io.StringIO(out["csv"].lstrip("\ufeff"))))
    assert "home" not in rows[0] and {"home_lat", "home_lon"} <= set(rows[0])
    by_name = {r["name"]: r for r in rows}
    assert (by_name["Beta LLC"]["home_lat"], by_name["Beta LLC"]["home_lon"]) == ("30.27", "-97.74")
    assert by_name["Gamma Inc"]["home_lat"] == "" and by_name["Gamma Inc"]["home_lon"] == ""


_MERGE_JS = r"""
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
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "parts", as: "table" }, { kind: "group" }]));
  await page.waitForFunction(() => (document.querySelector(".pane #row-count")?.textContent || "").startsWith("3 "), null, { timeout: 10000 });
  await page.evaluate((k) => window.marquis.selectRow("parts", k), cfg.second);
  await page.waitForFunction((k) => document.querySelector("#records-table")?.current === k, cfg.second, { timeout: 10000 });
  // Another tab (or the chat) merges the selected row's group; this tab only hears data_changed.
  const res = await fetch(`${cfg.url}api/merge`, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ source_table: "parts", group_id: "b", into: "a" }) });
  const merged = res.ok;
  await page.waitForFunction((k) => window.marquis.workspace().selection?.key !== k, cfg.second, { timeout: 10000 });
  await page.waitForTimeout(500);
  const out = {
    merged, errors,
    selection: await page.evaluate(() => window.marquis.workspace().selection),
    current: await page.evaluate(() => document.querySelector("#records-table")?.current),
    group: await page.locator(".pane").last().locator(".pane-head h2").innerText(),
  };
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.log(JSON.stringify({ fatal: String(e?.stack || e) })); process.exit(1); });
"""


def test_selection_and_highlight_follow_a_row_rewritten_by_another_tab(tmp_path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("parts", [{"uid": "u1", "tag": "a"}, {"uid": "u2", "tag": "b"}, {"uid": "u3", "tag": "c"}], key="uid")
        rt.bucket.set_bindings("parts", {"group": {"kind": "group", "column": "tag"}})
        second = rt.bucket.sql("SELECT unit_ref FROM parts WHERE uid = 'u2'").fetchone()[0]
        with ShellServer(rt) as srv:
            out = _run_pw(_MERGE_JS, {"url": srv.url, "second": second}, timeout=90)
        now = rt.bucket.sql("SELECT unit_ref FROM parts WHERE uid = 'u2'").fetchone()[0]

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [] and out["merged"]
    assert now != second
    assert out["selection"] == {"table": "parts", "key": now}
    assert out["current"] == now
    assert out["group"].startswith("group a")


_PICKER_RACE_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  // The citation for b.png answers late, after the user has already moved on to another row.
  await page.route("**/laceleaf/citation?*", async (route) => {
    const res = await route.fetch();
    const body = await res.text();
    if (body.includes("b.png")) await new Promise((r) => setTimeout(r, 1500));
    await route.fulfill({ response: res, body });
  });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "parts", as: "table" }, { kind: "source" }]));
  await page.evaluate((k) => window.marquis.selectRow("parts", k), cfg.first);
  const src = page.locator(".pane").last();
  await src.locator(".source-note select").waitFor({ timeout: 10000 });
  await page.waitForFunction(() => /a\.png/.test(document.querySelector(".source-note")?.textContent || ""), null, { timeout: 10000 });
  await src.locator(".source-note select").selectOption("1");
  await page.evaluate((k) => window.marquis.selectRow("parts", k), cfg.second);
  await page.waitForTimeout(2500);
  const out = { errors, note: await page.locator(".source-note").innerText(), selection: await page.evaluate(() => window.marquis.workspace().selection) };
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.log(JSON.stringify({ fatal: String(e?.stack || e) })); process.exit(1); });
"""


def test_a_late_source_answer_never_replaces_a_newer_selection(tmp_path) -> None:
    from PIL import Image

    with ShellRuntime(tmp_path / "proj") as rt:
        for name, colour in (("a.png", "red"), ("b.png", "green"), ("c.png", "blue")):
            Image.new("RGB", (40, 40), colour).save(tmp_path / name)
        rt.bucket.add_files("files", {n: tmp_path / n for n in ("a.png", "b.png", "c.png")})
        ref = {r["file"]: r["unit_ref"] for r in rt.bucket["files"].rows()}
        cite = lambda n: rt.bucket.cite(ref[n], bbox=[0, 0, 0.5, 0.5])  # noqa: E731
        rt.bucket.add_table("parts", [
            {"uid": "u1", "evidence": [cite("a.png"), cite("b.png")]},
            {"uid": "u2", "evidence": [cite("c.png")]},
        ], key="uid", types={"evidence": list[laceleaf.Citation]})
        rt.bucket.set_bindings("parts", {"cite": {"kind": "cite", "column": "evidence"}})
        keys = dict(rt.bucket.sql("SELECT uid, unit_ref FROM parts").fetchall())
        with ShellServer(rt) as srv:
            out = _run_pw(_PICKER_RACE_JS, {"url": srv.url, "first": keys["u1"], "second": keys["u2"]}, timeout=90)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == []
    assert out["selection"] == {"table": "parts", "key": keys["u2"]}
    assert "c.png" in out["note"] and "b.png" not in out["note"]


_ROLLBACK_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "donors", as: "table" }]));
  await page.waitForFunction(() => (document.querySelector(".pane #row-count")?.textContent || "").startsWith("3 "), null, { timeout: 10000 });
  await page.click(".pane #filter-toggle");
  await page.waitForSelector(".pane #filter-search", { timeout: 10000 });
  // From now on the server rejects every rows query, including the filters that loaded before.
  const rejected = [];
  await page.route("**/api/tables/donors/rows?*", (route) => {
    rejected.push(route.request().url());
    return route.fulfill({ status: 400, contentType: "application/json", body: JSON.stringify({ error: "rejected" }) });
  });
  await page.fill(".pane #filter-search", "Beta");
  await page.waitForFunction(() => document.querySelector(".pane #filter-search")?.value === "", null, { timeout: 10000 });
  await page.waitForTimeout(500);
  const afterBeta = {
    rejected: rejected.map((u) => new URL(u).searchParams.get("q")),
    search: await page.inputValue(".pane #filter-search").catch(() => null),
    filter: await page.evaluate(() => window.marquis.workspace().panes[0]?.filter ?? null),
  };
  await page.fill(".pane #filter-search", "Gamma");
  await page.waitForFunction(() => document.querySelector(".pane #filter-search")?.value === "", null, { timeout: 10000 });
  await page.waitForTimeout(500);
  await page.click(".pane #records-table .tt-row:first-child .tabulator-cell");
  await page.waitForTimeout(500);
  const out = {
    afterBeta,
    rejectedQueries: rejected.map((u) => new URL(u).searchParams.get("q")),
    rejected: rejected.length,
    notice: await page.locator("#shell-notices").innerText(),
    rowCount: await page.locator(".pane #row-count").innerText(),
    search: await page.inputValue(".pane #filter-search").catch(() => null),
    filter: await page.evaluate(() => window.marquis.workspace().panes[0]?.filter ?? null),
  };
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.log(JSON.stringify({ fatal: String(e?.stack || e) })); process.exit(1); });
"""


def test_a_rejected_rollback_is_not_retried(tmp_path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("donors", [{"name": n} for n in ("Alpha Co", "Beta LLC", "Gamma Inc")], key="name")
        with ShellServer(rt) as srv:
            out = _run_pw(_ROLLBACK_JS, {"url": srv.url}, timeout=90)

    assert "fatal" not in out, out.get("fatal")
    # First rejection (Beta) and second rejection (Gamma) each roll back to the cached page once,
    # clear the visible search box, keep the last good rows, and do not refetch on a subsequent row click.
    assert out["afterBeta"]["rejected"] == ["Beta"], out
    assert out["afterBeta"]["search"] == "", out
    assert not (out["afterBeta"]["filter"] or {}).get("q"), out
    assert out["rejectedQueries"] == ["Beta", "Gamma"], out
    assert out["rejected"] == 2, out
    assert "rejected" in out["notice"]
    assert out["rowCount"].startswith("3 ")
    assert out["search"] == "", out
    assert not (out["filter"] or {}).get("q")
