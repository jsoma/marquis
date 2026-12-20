"""Chromium E2E for the Table view: record pane opened per row, header sorting, the column popover (chip filters,
show missing, open layer), the model-generated marker and pagination below the table."""
from __future__ import annotations

import os
from pathlib import Path


from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

SHOT_DIR = os.environ.get("LC_SHOT_DIR", "")
ROWS = 260


def _shot(name: str) -> str:
    return str(Path(SHOT_DIR) / name) if SHOT_DIR else ""


def _fixture(rt: ShellRuntime) -> None:
    rows = [{"id": i, "vendor": f"Vendor {i:03d}", "amount": float((i * 37) % 1000), "status": ["open", "closed", "pending"][i % 3],
             "tags": [["roads", "bridges", "parks"][i % 3], "city"], "risk": ["low", "high"][i % 2],
             "notes": "Scope and terms of the contract. " * (1 + i % 3)} for i in range(ROWS)]
    rt.bucket.add_table("contracts", rows)
    rt.bucket.add_table("contracts_risk", [{"id": i, "risk": ["low", "high"][i % 2]} for i in range(ROWS)])


_PRELUDE = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const setup = async (browser, viewport) => {
  const page = await browser.newPage({ viewport });
  const pageErrors = [], rowsUrls = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("request", (r) => { if (r.url().includes("/api/tables/contracts/rows")) rowsUrls.push(r.url()); });
  // column_meta as the server reports it for a generated overlay, a column with choices and a list column; and a
  // fixed `values=` answer for tags so its chip counts are known.
  await page.route("**/api/tables/contracts/rows*", async (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("values") === "tags") {
      await route.fulfill({ json: { values: [{ value: "city", count: 260 }, { value: "roads", count: 87 }], has_more: false } });
      return;
    }
    const res = await route.fetch();
    const body = await res.json();
    if (body.rows) body.column_meta = { ...(body.column_meta || {}),
      risk: { derived: true, mode: "generated", status: "done", layer: "contracts_risk" },
      status: { choices: ["open", "closed", "pending"] }, tags: { type: "list[VARCHAR]" } };
    await route.fulfill({ response: res, json: body });
  });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await openTable(page, "contracts");
  await page.waitForFunction(() =>
    document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });
  return { page, pageErrors, rowsUrls };
};
const openTable = (page, table) => page.evaluate((t) => window.marquis.openPanes([{ kind: "table", table: t, as: "table" }]), table);
const col = (page, name) => page.evaluate((n) =>
  [...document.querySelectorAll(`#records-table .tt-row .tabulator-cell[tabulator-field="${CSS.escape(n)}"]`)].map((c) => c.textContent.trim()),
  name);
const inspected = (page) => page.evaluate(() => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value ?? null);
const paneShown = (page) => page.evaluate(() => {
  const p = document.querySelector(".record-pane");
  return !p.hidden && p.getBoundingClientRect().width > 0;
});
const lastParams = (urls) => new URL(urls.filter((u) => !new URL(u).searchParams.has("values")).at(-1)).searchParams;
"""

_FLOW_JS = _PRELUDE + r"""
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  try {
    const { page, pageErrors, rowsUrls } = await setup(browser, { width: 1440, height: 900 });
    const out = {};
    out.initial = { pane: await paneShown(page), slotWidth: await page.evaluate(() => Math.round(document.querySelector("#records-table-slot").getBoundingClientRect().width)),
      splitWidth: await page.evaluate(() => Math.round(document.querySelector(".table-split").getBoundingClientRect().width)),
      eyeLabel: await page.evaluate(() => document.querySelector("#records-table .tt-row .row-open")?.getAttribute("aria-label")) };
    if (cfg.shots.closed) await page.screenshot({ path: cfg.shots.closed });

    const ids = await col(page, "id");
    await page.click("#records-table .tt-row:nth-child(3) .row-open");
    await page.waitForFunction((id) => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === id, ids[2], { timeout: 10000 });
    // The inspector can fill before the pane's own render shows it; wait for the pane, then check it.
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    out.eye = { pane: await paneShown(page), id: await inspected(page), selected: await page.evaluate(() =>
      document.querySelector('#records-table .tt-row[aria-selected="true"] .tabulator-cell')?.textContent.trim()),
      selectedBg: await page.evaluate(() => getComputedStyle(document.querySelector('#records-table .tt-row[aria-selected="true"]')).backgroundColor) };
    if (cfg.shots.open) await page.screenshot({ path: cfg.shots.open });
    await page.click("#rail-close");
    await page.waitForFunction(() => document.querySelector(".record-pane").hidden, null, { timeout: 5000 });
    out.closed = await paneShown(page);

    await page.click("#records-table .tt-row:nth-child(5) .tabulator-cell:nth-of-type(2)");
    out.clickKeepsClosed = await paneShown(page);
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press(" ");
    await page.waitForFunction((id) => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === id, ids[5], { timeout: 10000 });
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    out.space = { pane: await paneShown(page), id: await inspected(page) };
    await page.click("#rail-close");

    // Header sort: asc, desc, then back to the default key order.
    const amountOrder = async (pred) => page.waitForFunction(pred, null, { timeout: 10000 });
    await page.click('#records-table [data-col="amount"] .tabulator-col-title');
    await amountOrder(() => {
      const cells = [...document.querySelectorAll('#records-table .tt-row .tabulator-cell[tabulator-field="amount"]')].slice(0, 3).map((c) => Number(c.textContent.trim()));
      return document.querySelector('#records-table [data-col="amount"]')?.getAttribute("aria-sort") === "ascending" && cells.length === 3 && cells[0] === 0 && cells[1] <= cells[2] && cells[1] < 100;
    });
    const asc = { amounts: (await col(page, "amount")).map(Number), ariaSort: await page.$eval('#records-table [data-col="amount"]', (el) => el.getAttribute("aria-sort")), sort: lastParams(rowsUrls).get("sort"), dir: lastParams(rowsUrls).get("dir") };
    await page.click('#records-table [data-col="amount"] .tabulator-col-title');
    await amountOrder(() => {
      const first = Number(document.querySelector('#records-table .tt-row .tabulator-cell[tabulator-field="amount"]')?.textContent.trim());
      return document.querySelector('#records-table [data-col="amount"]')?.getAttribute("aria-sort") === "descending" && first === 999;
    });
    const desc = { amounts: (await col(page, "amount")).map(Number), ariaSort: await page.$eval('#records-table [data-col="amount"]', (el) => el.getAttribute("aria-sort")), dir: lastParams(rowsUrls).get("dir") };
    await page.click('#records-table [data-col="amount"] .tabulator-col-title');
    await amountOrder(() => {
      const firstId = document.querySelector('#records-table .tt-row .tabulator-cell[tabulator-field="id"]')?.textContent.trim();
      return document.querySelector('#records-table [data-col="amount"]')?.getAttribute("aria-sort") === "none" && firstId === "0";
    });
    const off = { ids: await col(page, "id"), ariaSort: await page.$eval('#records-table [data-col="amount"]', (el) => el.getAttribute("aria-sort")), hasSort: lastParams(rowsUrls).has("sort") };
    out.sort = { asc, desc, off, initialIds: ids, oldControls: await page.evaluate(() => Boolean(document.querySelector("#table-sort, #table-dir"))) };

    // Model-generated marker.
    out.bolt = await page.evaluate(() => {
      const b = document.querySelector('#records-table [data-col="risk"] .col-bolt');
      const cs = b && getComputedStyle(b);
      return b && { tag: b.tagName, label: b.getAttribute("aria-label") || b.getAttribute("title"), color: cs.color, bg: cs.backgroundColor, w: b.querySelector("svg").getBoundingClientRect().width,
        path: b.querySelector("path").getAttribute("d"), text: b.textContent.trim(), others: document.querySelectorAll('#records-table .tabulator-col:not([data-col="risk"]) .col-bolt').length };
    });

    // Native Tabulator header menu on `status`, then "Filter this column..." opens Filter Rail on `status`.
    await page.click('#records-table [data-col="status"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 10000 });
    const statusMenu = await page.evaluate(() => ({
      items: [...document.querySelectorAll(".tabulator-menu .tabulator-menu-item")].map((b) => b.textContent.trim()),
    }));
    await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Filter this column..." }).click();
    await page.waitForSelector('.filter-card[data-col="status"] .fc-value[data-value="closed"]', { timeout: 10000 });
    await page.check('.filter-card[data-col="status"] .fc-value[data-value="closed"]');
    await page.waitForFunction(() => document.querySelector('#active-filters .active-filter[data-filter="status:closed"]'), null, { timeout: 10000 });
    const afterChip = { filter: lastParams(rowsUrls).getAll("filter"), checked: await page.$eval('.filter-card[data-col="status"] .fc-value[data-value="closed"]', (el) => el.checked) };

    // A list column's values come from values= with counts in Filter Rail; two filters repeat the param.
    await page.click('.filter-card[data-col="tags"] .fc-head');
    await page.waitForFunction(() => document.querySelectorAll('.filter-card[data-col="tags"] .fc-value').length === 2, null, { timeout: 10000 });
    const tagsMenu = {
      chips: await page.evaluate(() => [...document.querySelectorAll('.filter-card[data-col="tags"] .fc-opt:not(.fc-blank-opt)')].map((l) => `${l.querySelector(".fc-value").dataset.value} ${l.querySelector(".chip-count")?.textContent}`)),
      valuesAsked: rowsUrls.some((u) => new URL(u).searchParams.get("values") === "tags"),
      valuesFilters: rowsUrls.filter((u) => new URL(u).searchParams.get("values") === "tags").map((u) => new URL(u).searchParams.getAll("filter")).pop() || [],
    };
    if (cfg.shots.popover) await page.screenshot({ path: cfg.shots.popover });
    await page.check('.filter-card[data-col="tags"] .fc-value[data-value="roads"]');
    await page.waitForFunction(() => document.querySelectorAll("#active-filters .active-filter").length === 2, null, { timeout: 10000 });
    tagsMenu.filter = lastParams(rowsUrls).getAll("filter");
    await page.click('#active-filters .active-filter[data-filter="status:closed"]');
    await page.waitForFunction(() => document.querySelectorAll("#active-filters .active-filter").length === 1, null, { timeout: 10000 });
    const afterRemove = { filter: lastParams(rowsUrls).getAll("filter"), label: await page.evaluate(() => document.querySelector("#active-filters .active-filter").getAttribute("aria-label")) };
    await page.click('#active-filters .active-filter[data-filter="tags:roads"]');
    await page.waitForFunction(() => !document.querySelector("#active-filters"), null, { timeout: 10000 });
    afterRemove.cleared = lastParams(rowsUrls).getAll("filter");
    await page.click('.filter-card[data-col="vendor"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="vendor"] .fc-search', { timeout: 10000 });
    const vendorMenu = await page.evaluate(async () => {
      const card = document.querySelector('.filter-card[data-col="vendor"]');
      const search = card.querySelector(".fc-search");
      const before = card.querySelectorAll(".fc-value[data-value]").length;
      const type = async (q) => { search.value = q; search.dispatchEvent(new Event("input", { bubbles: true })); await new Promise((r) => setTimeout(r, 200)); };
      await type("Vendor 01");
      const matched = [...card.querySelectorAll(".fc-value[data-value]")].map((b) => b.dataset.value);
      await type("Vendor 104");
      const typed = card.querySelector(".fc-typed[data-typed]")?.dataset.typed ?? null;
      await type("");
      return { search: true, before, matched, typed };
    });
    await page.click("#rail-close");
    out.filters = { statusMenu, afterChip, tagsMenu, afterRemove, vendorMenu };

    // Show missing via native Tabulator header menu.
    await page.click('#records-table [data-col="vendor"] .tabulator-header-popup-button');
    await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Show missing rows" }).click();
    await page.waitForFunction(() => document.querySelector("#missing-banner"), null, { timeout: 10000 });
    out.missing = { param: lastParams(rowsUrls).get("missing"),
      banner: await page.evaluate(() => document.querySelector("#missing-banner").textContent.replace(/\s+/g, " ").trim()) };
    await page.click("#missing-show-all");
    await page.waitForFunction(() => !document.querySelector("#missing-banner"), null, { timeout: 10000 });

    // Pagination sits below the table (rows are virtualized, so shownCount holds the full page while DOM renders a slice).
    await page.selectOption('#table-pager select[aria-label="Rows per page"]', "250");
    await page.waitForFunction(() => document.querySelector("#records-table")?.shownCount === 250 && document.querySelectorAll("#records-table .tt-row").length < 250 && !document.querySelector("#table-next").hidden, null, { timeout: 10000 });
    const pagerPos = await page.evaluate(() => ({ pager: document.querySelector("#table-pager").getBoundingClientRect().top,
      slot: document.querySelector("#records-table-slot").getBoundingClientRect().bottom, vh: window.innerHeight,
      buttons: [...document.querySelectorAll("#table-pager button")].map((b) => b.textContent.trim()),
      hasColPager: Boolean(document.querySelector("#table-columns")) }));
    await page.click("#table-next");
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 10, null, { timeout: 10000 });
    out.pager = { ...pagerPos, offset: lastParams(rowsUrls).get("offset"), limit: lastParams(rowsUrls).get("limit") };

    // Open layer from the header menu, then from the bolt.
    await page.click('#records-table [data-col="risk"] .tabulator-header-popup-button');
    const layerLocator = page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Open contracts_risk" });
    await layerLocator.waitFor({ timeout: 10000 });
    const layerItem = (await layerLocator.textContent()).trim();
    await layerLocator.click();
    await page.waitForFunction(() => document.querySelector("#table-view")?.dataset.table === "contracts_risk", null, { timeout: 10000 });
    const paneTables = () => page.evaluate(() => window.marquis.workspace().panes.map((p) => p.table));
    out.layerViaMenu = { item: layerItem, panes: await paneTables() };
    await openTable(page, "contracts");
    await page.waitForFunction(() => document.querySelector("#table-view")?.dataset.table === "contracts" &&
      document.querySelector('#records-table [data-col="risk"] button.col-bolt'), null, { timeout: 10000 });
    await page.click('#records-table [data-col="risk"] button.col-bolt');
    await page.waitForFunction(() => document.querySelector("#table-view")?.dataset.table === "contracts_risk", null, { timeout: 10000 });
    out.layerViaBolt = await paneTables();
    // Switching to another table with a header menu open closes it.
    await openTable(page, "contracts");
    await page.waitForFunction(() => document.querySelector("#table-view")?.dataset.table === "contracts", null, { timeout: 10000 });
    await page.click('#records-table [data-col="tags"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 10000 });
    await openTable(page, "contracts_risk");
    await page.waitForFunction(() => document.querySelector("#table-view")?.dataset.table === "contracts_risk", null, { timeout: 10000 });
    await page.waitForTimeout(300);
    out.menuAfterSwitch = await page.evaluate(() => ({ open: Boolean(document.querySelector(".tabulator-menu")) }));
    // Escape dismisses the menu; opening another column's menu works cleanly.
    await page.click('#records-table [data-col="risk"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 10000 });
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector(".tabulator-menu"), null, { timeout: 5000 });
    await page.click('#records-table [data-col="id"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 10000 });
    out.menuReopen = await page.evaluate(() => Boolean(document.querySelector(".tabulator-menu")));
    console.log(JSON.stringify({ out, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_pane_sort_popover_filters_bolt_and_pager(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_FLOW_JS, {"url": srv.url.rstrip("/") + "/", "shots": {
                "closed": _shot("table-pane-closed.png"), "open": _shot("table-pane-open.png"), "popover": _shot("table-popover-chips.png")}})
    assert res["pageErrors"] == []
    out = res["out"]
    ini = out["initial"]
    assert ini["pane"] is False and ini["eyeLabel"] == "Open record"
    assert ini["slotWidth"] >= ini["splitWidth"] - 2, ini  # the table takes the full width
    assert out["eye"]["pane"] is True and out["eye"]["id"] == out["eye"]["selected"], out
    assert out["eye"]["selectedBg"] not in ("rgb(255, 255, 255)", "rgb(239, 239, 239)", "rgba(0, 0, 0, 0)", ""), out["eye"]
    assert out["closed"] is False
    assert out["clickKeepsClosed"] is False
    assert out["space"]["pane"] is True and out["space"]["id"] == out["sort"]["initialIds"][5]

    sort = out["sort"]
    assert sort["oldControls"] is False
    assert sort["asc"]["amounts"] == sorted(sort["asc"]["amounts"]) and sort["asc"]["amounts"][0] == 0
    assert sort["asc"]["sort"] == "amount" and sort["asc"]["dir"] == "asc" and sort["asc"]["ariaSort"] == "ascending"
    assert sort["desc"]["amounts"] == sorted(sort["desc"]["amounts"], reverse=True) and sort["desc"]["amounts"][0] == 999
    assert sort["desc"]["dir"] == "desc" and sort["desc"]["ariaSort"] == "descending"
    assert sort["off"]["ids"] == sort["initialIds"] and sort["off"]["hasSort"] is False and sort["off"]["ariaSort"] == "none"

    bolt = out["bolt"]
    assert bolt["tag"] == "BUTTON" and bolt["label"] == "Model-generated; open layer" and bolt["text"] == ""
    assert bolt["color"] == "rgb(124, 92, 230)" and bolt["bg"] == "rgb(238, 231, 251)" and 10 <= bolt["w"] <= 14
    assert bolt["path"] == "M11.2 3 5.6 11h3.3l-1 6 5.5-8h-3.2l1-6z" and bolt["others"] == 0

    f = out["filters"]
    assert f["statusMenu"]["items"] == ["Sort A -> Z", "Sort Z -> A", "Filter this column...", "Show missing rows"]
    assert f["afterChip"] == {"filter": ["status:closed"], "checked": True}
    assert f["tagsMenu"]["valuesAsked"] is True and f["tagsMenu"]["chips"] == ["city 260", "roads 87"]
    # Counts are asked for with the filters already on screen.
    assert f["tagsMenu"]["valuesFilters"] == ["status:closed"], f["tagsMenu"]
    assert f["tagsMenu"]["filter"] == ["status:closed", "tags:roads"]
    assert f["afterRemove"] == {"filter": ["tags:roads"], "label": "Remove filter tags: roads", "cleared": []}
    # 260 distinct vendors: Filter Rail offers a search over the top values.
    vm = f["vendorMenu"]
    assert vm["search"] is True and vm["before"] == 50, vm
    assert len(vm["matched"]) == 10 and all(v.startswith("Vendor 01") for v in vm["matched"]), vm
    # A value outside the loaded top 50 can still be filtered by typing it.
    assert vm["typed"] == "Vendor 104", vm

    m = out["missing"]
    assert m["param"] == "vendor" and m["banner"] == "Showing rows missing vendor Show all"

    pager = out["pager"]
    assert pager["pager"] >= pager["slot"] - 1 and pager["pager"] < pager["vh"], pager
    assert pager["buttons"] == ["First", "Previous", "Next", "Last"]
    assert pager["hasColPager"] is False
    assert pager["offset"] == "250" and pager["limit"] == "250"

    # Opening a layer from the header menu or the bolt re-targets the same pane to the layer table.
    assert out["layerViaMenu"] == {"item": "Open contracts_risk", "panes": ["contracts_risk"]}, out
    assert out["layerViaBolt"] == ["contracts_risk"], out
    assert out["menuAfterSwitch"] == {"open": False}, out["menuAfterSwitch"]
    assert out["menuReopen"] is True


_NARROW_JS = _PRELUDE + r"""
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  try {
    const { page, pageErrors } = await setup(browser, { width: 1024, height: 600 });
    const chatOpen = await page.evaluate(() => !!document.querySelector("#chat-log")?.offsetParent);
    if (!chatOpen) await page.click("#chat-toggle");
    await page.waitForTimeout(300);
    const closedSlot = await page.evaluate(() => Math.round(document.querySelector("#records-table-slot").getBoundingClientRect().height));
    await page.click("#records-table .tt-row:nth-child(2) .row-open");
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    await page.waitForTimeout(300);
    const s = await page.evaluate(() => {
      const r = (sel) => document.querySelector(sel).getBoundingClientRect();
      return { slotBottom: r("#records-table-slot").bottom, paneTop: r(".record-pane").top, paneH: r(".record-pane").height,
        slotH: r("#records-table-slot").height, slotL: r("#records-table-slot").left, paneL: r(".record-pane").left,
        scrollTop: document.querySelector(".pane-body").scrollTop };
    });
    if (cfg.shot) await page.screenshot({ path: cfg.shot });
    console.log(JSON.stringify({ closedSlot, s, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_narrow_stage_stacks_the_open_pane(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_NARROW_JS, {"url": srv.url.rstrip("/") + "/", "shot": _shot("table-narrow-1024.png")})
    assert res["pageErrors"] == []
    s = res["s"]
    assert res["closedSlot"] >= 240
    assert s["paneTop"] >= s["slotBottom"] - 1 and abs(s["paneL"] - s["slotL"]) < 2, s
    assert s["paneH"] >= 240 and s["slotH"] >= 200 and s["scrollTop"] == 0, s


_REAL_FILTER_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  try {
    // Declare 51 choices for `code`, more than one page of `values=`. The server answers `values=` for declared
    // choices with every choice counted in one response; choices declared only here get that answer from the
    // server's own two pages of counts.
    const choices = Array.from({ length: 51 }, (_, i) => `c${i}`);
    await page.route("**/api/tables/items/rows*", async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("values") === "code") {
        const counts = new Map();
        for (const offset of ["0", "50"]) {
          url.searchParams.set("offset", offset);
          for (const v of (await (await route.fetch({ url: String(url) })).json()).values) counts.set(v.value, v.count);
        }
        await route.fulfill({ json: { values: choices.map((c) => ({ value: c, count: counts.get(c) ?? 0 })), has_more: false } });
        return;
      }
      const res = await route.fetch();
      const body = await res.json();
      if (body.rows) body.column_meta = { ...(body.column_meta || {}), code: { choices } };
      await route.fulfill({ response: res, json: body });
    });
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "items", as: "table" }]));
    await page.waitForFunction(() => document.querySelector("#row-count"), null, { timeout: 15000 });
    const before = await page.$eval("#row-count", (e) => e.textContent.trim());
    await page.click('#records-table [data-col="tags"] .tabulator-header-popup-button');
    await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Filter this column..." }).click();
    await page.waitForSelector('.filter-card[data-col="tags"] .fc-value[data-value="roads"]', { timeout: 10000 });
    const chips = await page.$$eval('.filter-card[data-col="tags"] .fc-opt:not(.fc-blank-opt)', (els) => els.map((l) => `${l.querySelector(".fc-value").dataset.value} ${l.querySelector(".chip-count")?.textContent || ""}`.trim()));
    await page.check('.filter-card[data-col="tags"] .fc-value[data-value="roads"]');
    await page.waitForFunction((b) => document.querySelector("#row-count")?.textContent.trim() !== b, before, { timeout: 10000 });
    const after = await page.$eval("#row-count", (e) => e.textContent.trim());
    const names = await page.$$eval("#records-table .tt-row", (rows) => rows.map((r) => r.textContent));
    await page.click('.filter-card[data-col="kind"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="kind"] .fc-value[data-value]', { timeout: 10000 });
    const kindChips = await page.$$eval('.filter-card[data-col="kind"] .fc-opt:not(.fc-blank-opt)', (els) => els.map((l) => `${l.querySelector(".fc-value").dataset.value} ${l.querySelector(".chip-count")?.textContent || ""}`.trim()));
    await page.click('#active-filters .chip.active-filter[data-filter="tags:roads"]');
    await page.waitForFunction(() => document.querySelector("#row-count")?.textContent.trim() === "51 rows", null, { timeout: 10000 });
    await page.click('.filter-card[data-col="code"] .fc-head');
    await page.waitForFunction(() => document.querySelectorAll('.filter-card[data-col="code"] .fc-value[data-value]').length >= 51, null, { timeout: 10000 });
    const codeCounts = await page.$$eval('.filter-card[data-col="code"] .fc-opt:not(.fc-blank-opt)', (els) => els.map((l) => l.querySelector(".chip-count")?.textContent || ""));
    console.log(JSON.stringify({ before, after, chips, names, kindChips, codeCounts, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_chip_filter_filters_rows_on_the_server(tmp_path: Path) -> None:
    rows = [{"id": i, "name": f"Item {i}", "tags": ["roads", "city"] if i % 3 == 0 else ["parks"],
             "kind": "bridge" if i == 0 else "lane", "code": f"c{i}"} for i in range(9)]
    rows += [{"id": i, "name": f"Item {i}", "tags": ["parks"], "kind": "lane", "code": f"c{i}"} for i in range(9, 51)]
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("items", rows)
        with ShellServer(rt) as srv:
            out = _run_pw(_REAL_FILTER_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == []
    assert out["before"] == "51 rows"
    assert "roads 3" in out["chips"] and "parks 48" in out["chips"], out["chips"]
    # The server applies filter=tags:roads (list membership): only items 0, 3 and 6 remain.
    # With the server's unfiltered total the count reads "3 of 51 rows".
    assert out["after"] in ("3 rows", "3 of 51 rows") and len(out["names"]) == 3, out
    assert all(any(f"Item {i}" in n for i in (0, 3, 6)) for n in out["names"]), out["names"]
    # Other columns count only the rows the tags filter leaves: 1 bridge and 2 lanes, not 50 lanes.
    assert sorted(out["kindChips"]) == ["bridge 1", "lane 2"], out["kindChips"]
    # 51 declared choices span two pages of counts; every one is counted, none shown as 0.
    assert len(out["codeCounts"]) == 51 and set(out["codeCounts"]) == {"1"}, out["codeCounts"]


_CLOSED_PANE_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  const detailUrls = [];
  const allUrls = [];
  page.on("request", (r) => { allUrls.push(r.url()); if (new URL(r.url()).pathname === "/api/tables/notes/row") detailUrls.push(r.url()); });
  // Rows without a unit_ref, as from a plain imported file: the table fetches the full row for a truncated field.
  await page.route("**/api/tables/notes/rows*", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    for (const r of body.rows || []) delete r.unit_ref;
    if (Array.isArray(body.columns)) body.columns = body.columns.filter((c) => (c?.name ?? c) !== "unit_ref");
    body.key_column = "id";
    await route.fulfill({ response: res, json: body });
  });
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "notes", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 3, null, { timeout: 15000 });
    const preview = await page.evaluate(() => document.querySelector("#records-table .tt-row:nth-child(2)").textContent.includes("…"));
    await page.click("#records-table .tt-row:nth-child(2) .tabulator-cell:first-child");
    await page.waitForTimeout(600);
    const whileClosed = detailUrls.length;
    await page.click("#records-table .tt-row:nth-child(2) .row-open");
    await page.waitForFunction(() => document.querySelector(".record-pane:not([hidden])"), null, { timeout: 10000 });
    // Under load the detail request can take longer than a fixed pause; wait for it (up to 5 s).
    for (let i = 0; i < 50 && detailUrls.length === whileClosed; i++) await page.waitForTimeout(100);
    console.log(JSON.stringify({ preview, whileClosed, afterOpen: detailUrls.length, api: allUrls.filter((u) => u.includes("/api/tables/")).map((u) => u.slice(u.indexOf("/api"))), pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_closed_pane_fetches_no_row_detail(tmp_path: Path) -> None:
    long = "Long note about the permit. " * 30
    rows = [{"id": i, "title": f"Note {i}", "body": long if i == 1 else "short"} for i in range(3)]
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("notes", rows, key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_CLOSED_PANE_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == []
    # The row has a truncated 400-character field and no unit_ref, the case where the full row is fetched.
    assert out["preview"] is True
    assert out["whileClosed"] == 0, out
    assert out["afterOpen"] >= 1, out



_STALE_RENDER_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage();
  try {
    const out = await page.evaluate(async ([litSrc, tableSrc]) => {
      const load = (src) => import(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
      const { html, render, nothing, noChange } = await load(litSrc);
      const table = (await load(tableSrc.replace(/^import .*;/m, ""))).createView();
      const rows = ["A", "B"].map((k) => ({ unit_ref: k, text: k, cite: [k] }));
      let queue = Promise.resolve(), hold = false, held = [];
      const releaseA = () => { for (const r of held.splice(0)) r(); };
      // A minimal host: renders are queued one after another, as host.js does.
      const ctx = { html, nothing, noChange, root: document.body, reason: "mount", state: { paneOpen: true }, params: {},
        tables: { items: { role: "table", columns: ["text"] } }, select() {}, afterRender(fn) { this.cb = fn; }, esc: String,
        redraw() { return (queue = queue.then(async () => { ctx.cb = null; render(await table.render(ctx), document.body); ctx.cb?.(document.body); })); },
        api: async (url) => url.includes("citations")
          ? (hold ? new Promise((r) => { held.push(() => r({ citations: [] })); }) : { citations: [] })
          : { rows, columns: ["text"], total_rows: 2 } };
      // Like Laceleaf's <laceleaf-table>: select(keys, {emit: true}) fires "select" synchronously with the chosen rows.
      customElements.define("laceleaf-table", class extends HTMLElement {
        configure() {}
        select(keys, { emit = false } = {}) {
          if (emit) this.dispatchEvent(new CustomEvent("select", { bubbles: true, detail: { rows: rows.filter((r) => keys.includes(r.unit_ref)) } }));
        }
      });
      await ctx.redraw();
      ctx.reason = "ui";
      hold = true;
      const pending = ctx.redraw(); // row A's render waits on its citations
      await new Promise((r) => setTimeout(r, 10));
      document.querySelector("#records-table").dispatchEvent(new CustomEvent("select", { bubbles: true, detail: { rows: [rows[1]] } }));
      const read = () => [ctx.state.selectedKey, document.querySelector("#record-inspector").data.fields[0].value];
      const before = read();
      releaseA();
      await pending;
      const after = read();
      // Eye button on A while B is open, with A's citations held: an edit must save to the row the inspector shows.
      hold = true;
      let saved = null;
      ctx.save = async (_, r) => { saved = r; };
      ctx.refresh = async () => {};
      document.querySelector("#records-table").dispatchEvent(new CustomEvent("row-action", { bubbles: true, detail: { action: "open", key: "A", row: rows[0] } }));
      await new Promise((r) => setTimeout(r, 100));
      const inspector = document.querySelector("#record-inspector");
      inspector.dispatchEvent(new CustomEvent("field-edit", { detail: { name: "review_status", value: "verified" } }));
      await new Promise((r) => setTimeout(r, 50));
      const eye = { shown: inspector.data.fields[0].value, selected: ctx.state.selectedKey, savedTo: saved?.record_id ?? null };
      hold = false;
      releaseA();
      await queue;
      return { before, after, eye, final: read() };
    }, [cfg.lit, cfg.table]);
    console.log(JSON.stringify(out));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_late_render_does_not_overwrite_a_newer_selection() -> None:
    assets = Path(__file__).resolve().parents[1] / "src" / "marquis"
    out = _run_pw(_STALE_RENDER_JS, {
        "lit": (assets / "shell/assets/lit-html.esm.js").read_text(encoding="utf8"),
        "table": (assets / "views/assets/table.js").read_text(encoding="utf8"),
    })
    # Row A's render finishes after row B was selected; the inspector must stay on B.
    assert out["before"] == ["B", "B"]
    assert out["after"] == ["B", "B"], out
    # The eye button switches the open inspector at once, so the edit goes to the row on screen.
    assert out["eye"] == {"shown": "A", "selected": "A", "savedTo": "A"}, out
    assert out["final"] == ["A", "A"], out


_POPOVER_BOUNDS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 420 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });
    // Import popover opens in top-layer, toggles closed on second button click, and light-dismisses on Escape.
    await page.click("#import-update-btn");
    await page.waitForFunction(() => document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"), null, { timeout: 5000 });
    const importOpen = await page.evaluate(() => {
      const r = document.querySelector("[id$='-import-update'][popover]").getBoundingClientRect();
      return { open: true, inBounds: r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight };
    });
    await page.click("#import-update-btn");
    await page.waitForFunction(() => !document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"), null, { timeout: 5000 });
    const importClosedOnToggle = await page.evaluate(() => !document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"));
    await page.click("#import-update-btn");
    await page.waitForFunction(() => document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"), null, { timeout: 5000 });
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"), null, { timeout: 5000 });
    const importClosedOnEsc = await page.evaluate(() => !document.querySelector("[id$='-import-update'][popover]")?.matches(":popover-open"));
    // Native Tabulator column menu stays inside short viewport.
    await page.click('#records-table [data-col="status"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 5000 });
    await page.waitForTimeout(150);
    const colRect = await page.evaluate(() => {
      const r = document.querySelector(".tabulator-menu").getBoundingClientRect();
      return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, w: window.innerWidth, h: window.innerHeight };
    });
    console.log(JSON.stringify({ pageErrors, importOpen, importClosedOnToggle, importClosedOnEsc, colRect }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_popovers_light_dismiss_and_stay_in_viewport(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            out = _run_pw(_POPOVER_BOUNDS_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == []
    assert out["importOpen"] == {"open": True, "inBounds": True}, out
    assert out["importClosedOnToggle"] is True, out
    assert out["importClosedOnEsc"] is True, out
    r = out["colRect"]
    assert r["left"] >= 0 and r["top"] >= 0 and r["right"] <= r["w"] and r["bottom"] <= r["h"], out


_SELECTION_NO_REFETCH_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [], rowsUrls = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("request", (r) => { if (r.url().includes("/api/tables/contracts/rows")) rowsUrls.push(r.url()); });
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length > 10, null, { timeout: 15000 });
    await page.waitForTimeout(150);

    // Record exact DOM references for row 3 (click target) and row 6 (selectRow target).
    const keys = await page.evaluate(() => {
      const trs = document.querySelectorAll("#records-table .tt-row");
      window.__tr3 = trs[2];
      window.__tr6 = trs[5];
      return { k3: trs[2].dataset.key, k6: trs[5].dataset.key };
    });

    // 1. Direct click in the table: 0 /rows requests, clicked row node preserved, highlight on k3.
    const beforeClickCount = rowsUrls.length;
    await page.click("#records-table .tt-row:nth-child(3) .tabulator-cell:nth-of-type(2)");
    await page.waitForFunction((k) => {
      const cur = document.querySelector('#records-table .tt-row[aria-current="true"]');
      const sel = document.querySelector('#records-table .tt-row[aria-selected="true"]');
      return cur?.dataset.key === k && sel?.dataset.key === k;
    }, keys.k3, { timeout: 5000 });
    await page.waitForTimeout(200);
    const clickUrls = rowsUrls.slice(beforeClickCount);
    const afterClick = await page.evaluate((k) => {
      const cur = document.querySelector('#records-table .tt-row[aria-current="true"]');
      const sel = document.querySelector('#records-table .tt-row[aria-selected="true"]');
      return {
        currentKey: cur?.dataset.key ?? null,
        selectedKey: sel?.dataset.key ?? null,
        sameNode: window.__tr3 === cur && window.__tr3.isConnected,
        otherKept: window.__tr6.isConnected,
        matchesTarget: cur?.dataset.key === k,
      };
    }, keys.k3);

    // 2. Chat / cross-pane selectRow: only the single selection= lookup (0 page /rows refetches),
    //    both row DOM nodes preserved, highlight moves cleanly to k6.
    const beforeSelectRowCount = rowsUrls.length;
    const selectedOk = await page.evaluate((k) => window.marquis.selectRow("contracts", k), keys.k6);
    await page.waitForFunction((k) => {
      const cur = document.querySelector('#records-table .tt-row[aria-current="true"]');
      const sel = document.querySelector('#records-table .tt-row[aria-selected="true"]');
      return cur?.dataset.key === k && sel?.dataset.key === k;
    }, keys.k6, { timeout: 5000 });
    await page.waitForTimeout(200);
    const selectRowUrls = rowsUrls.slice(beforeSelectRowCount);
    const afterSelectRow = await page.evaluate((k) => {
      const cur = document.querySelector('#records-table .tt-row[aria-current="true"]');
      const sel = document.querySelector('#records-table .tt-row[aria-selected="true"]');
      const selectedCount = document.querySelectorAll('#records-table .tt-row[aria-selected="true"]').length;
      const currentCount = document.querySelectorAll('#records-table .tt-row[aria-current="true"]').length;
      return {
        currentKey: cur?.dataset.key ?? null,
        selectedKey: sel?.dataset.key ?? null,
        selectedCount,
        currentCount,
        tr3Kept: window.__tr3.isConnected && window.__tr3.getAttribute("aria-selected") === "false",
        tr6Kept: window.__tr6 === cur && window.__tr6.isConnected,
        matchesTarget: cur?.dataset.key === k,
      };
    }, keys.k6);

    // 3. View-host queue priority: a queued "ui" redraw must not downgrade a queued "data" refresh.
    const queueReasons = await page.evaluate(async () => {
      const { createViewHost } = await import("/shell/view_pane.js");
      const seen = [];
      let releaseFirst;
      const firstGate = new Promise((r) => { releaseFirst = r; });
      const container = document.createElement("div");
      document.body.append(container);
      const host = createViewHost({
        tables: () => ({}), jobs: () => [], groups: () => [],
        sql: async () => ({ rows: [] }), save: async () => {}, upload: async () => {},
        stopJob: async () => {}, refresh: async () => {}, openAction: () => {},
        onSelect: () => {}, onNavigate: () => {}, onChange: () => {},
      });
      const p = {
        kind: "table", table: "t",
        view: {
          kind: "table", container, state: { table: "t", window: {} }, params: {}, selection: {},
          inst: {
            async render(ctx) {
              seen.push(ctx.reason);
              if (seen.length === 1) await firstGate;
              return "";
            },
          },
        },
      };
      const first = host.render(p, "mount");
      await Promise.resolve();
      host.render(p, "data");
      host.render(p, "ui");
      releaseFirst();
      await first;
      container.remove();
      return seen;
    });

    console.log(JSON.stringify({
      pageErrors, keys, clickUrls, afterClick, selectedOk, selectRowUrls, afterSelectRow, queueReasons,
    }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_selection_preserves_dom_and_skips_rows_refetch(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            out = _run_pw(_SELECTION_NO_REFETCH_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == [], out
    assert out["clickUrls"] == [], out
    assert out["afterClick"] == {
        "currentKey": out["keys"]["k3"],
        "selectedKey": out["keys"]["k3"],
        "sameNode": True,
        "otherKept": True,
        "matchesTarget": True,
    }, out
    assert out["selectedOk"] is True, out
    # Only the single selection=<key>&limit=1 row lookup; zero table-page refetches.
    assert len(out["selectRowUrls"]) == 1, out["selectRowUrls"]
    assert "selection=" in out["selectRowUrls"][0] and "preview=1" not in out["selectRowUrls"][0], out["selectRowUrls"]
    assert out["afterSelectRow"] == {
        "currentKey": out["keys"]["k6"],
        "selectedKey": out["keys"]["k6"],
        "selectedCount": 1,
        "currentCount": 1,
        "tr3Kept": True,
        "tr6Kept": True,
        "matchesTarget": True,
    }, out
    assert out["queueReasons"] == ["mount", "data"], out


_CITE_RACE_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [], pageFetches = [];
  let delayCites = false;
  let citeInFlightResolve = null;
  const citeInFlight = new Promise((r) => { citeInFlightResolve = r; });
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("request", (r) => {
    const u = r.url();
    if (u.includes("/api/tables/cited/rows") && u.includes("preview=1")) pageFetches.push(u);
  });
  await page.route("**/laceleaf/citations*", async (route) => {
    if (delayCites) {
      citeInFlightResolve?.();
      await new Promise((r) => setTimeout(r, 600));
    }
    await route.fulfill({ json: { citations: [] } });
  });
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "cited", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });

    await page.selectOption('#table-pager select[aria-label="Rows per page"]', "25");
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 25, null, { timeout: 10000 });
    const page1First = await page.evaluate(() => document.querySelector("#records-table .tt-row .tabulator-cell")?.textContent.trim());

    // Open Record on row 0, wait for pane to open.
    await page.click("#records-table .tt-row:first-child .row-open");
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    await page.waitForTimeout(100);

    // Delay page 2's /laceleaf/citations, click Next, then close Record while citations are still pending.
    const fetchesBeforeNext = pageFetches.length;
    delayCites = true;
    await page.click("#table-next");
    await citeInFlight;
    await page.click("#rail-close");
    await page.waitForFunction(() => document.querySelector(".record-pane").hidden, null, { timeout: 5000 });
    await page.waitForFunction(() => document.querySelector("#table-pager")?.textContent.includes("26–50 of 80"), null, { timeout: 10000 });
    await page.waitForTimeout(700);

    const page2First = await page.evaluate(() => document.querySelector("#records-table .tt-row .tabulator-cell")?.textContent.trim());
    const pagerText = await page.evaluate(() => document.querySelector("#table-pager span.v-muted")?.textContent.trim());
    const fetchesAfterNext = pageFetches.slice(fetchesBeforeNext);
    const expectedPage2First = await page.evaluate(async () => {
      const r = await fetch("/api/tables/cited/rows?offset=25&limit=1");
      const j = await r.json();
      return String(j.rows[0].id);
    });
    console.log(JSON.stringify({ pageErrors, page1First, page2First, expectedPage2First, pagerText, fetchesAfterNext }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_paging_during_delayed_citations_close_updates_rows(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("cited", [{"id": i, "label": f"Row {i}", "cite": f"c:{i}"} for i in range(80)])
        with ShellServer(rt) as srv:
            out = _run_pw(_CITE_RACE_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == [], out
    assert out["pagerText"] == "26–50 of 80", out
    assert out["page1First"] != out["page2First"], out
    assert out["page2First"] == out["expectedPage2First"], out
    assert len(out["fetchesAfterNext"]) == 1, out["fetchesAfterNext"]


_WIDE_TABULATOR_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "wide", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#records-table")?.dataset.engine === "tabulator"
      && document.querySelector("#records-table")?.shownCount === 50
      && (document.querySelector("#records-table .tt-row")?.textContent || "").includes("val 0-0"),
      null, { timeout: 15000 });
    await page.waitForTimeout(150);

    const initial = await page.evaluate(() => {
      const grid = document.querySelector("#records-table");
      return {
        engine: grid.dataset.engine,
        shownCount: grid.shownCount,
        totalCols: grid.columns.length,
        hasColPager: Boolean(document.querySelector("#table-columns")),
        pageSizes: [...document.querySelectorAll('#table-pager select option')].map((o) => Number(o.value)),
        selectedPageSize: Number(document.querySelector('#table-pager select').value),
        mountedRows: grid.querySelectorAll(".tt-row").length,
        mountedCellsPerRow: grid.querySelector(".tt-row")?.querySelectorAll(".tabulator-cell").length ?? 0,
        offscreenKey: String(grid.rows[45].unit_ref),
        offscreenId: String(grid.rows[45].id),
      };
    });

    // 1. Select an offscreen row (index 45 on page 1) via chat/shell selectRow.
    const selectOk = await page.evaluate((k) => window.marquis.selectRow("wide", k), initial.offscreenKey);
    await page.waitForFunction((k) => {
      const tr = document.querySelector(`#records-table .tt-row[data-key="${CSS.escape(k)}"]`);
      return tr?.getAttribute("aria-current") === "true" && tr?.getAttribute("aria-selected") === "true";
    }, initial.offscreenKey, { timeout: 10000 });

    // 2. Scroll horizontally all the way to column 520 (c518, past the old 500-col cap!) and verify highlight + frozen Review button.
    await page.evaluate(() => {
      const holder = document.querySelector("#records-table .tabulator-tableholder");
      holder.scrollLeft = holder.scrollWidth;
    });
    await page.waitForFunction(() => Boolean(document.querySelector('#records-table [data-col="c518"]')), null, { timeout: 10000 });
    await page.waitForTimeout(150);
    const atCol520 = await page.evaluate((k) => {
      const tr = document.querySelector(`#records-table .tt-row[data-key="${CSS.escape(k)}"]`);
      const eye = tr?.querySelector(".row-open");
      const slotRect = document.querySelector("#records-table-slot").getBoundingClientRect();
      const eyeRect = eye?.getBoundingClientRect();
      return {
        hasC518: Boolean(document.querySelector('#records-table [data-col="c518"]')),
        mountedCellsPerRow: tr?.querySelectorAll(".tabulator-cell").length ?? 0,
        highlighted: tr?.getAttribute("aria-current") === "true" && tr?.getAttribute("aria-selected") === "true",
        eyeInView: Boolean(eyeRect && eyeRect.right <= slotRect.right + 2 && eyeRect.left >= slotRect.left),
      };
    }, initial.offscreenKey);

    // Click frozen Review eye button while scrolled at col 520; inspector must open on the offscreen row's id.
    await page.click(`#records-table .tt-row[data-key="${initial.offscreenKey}"] .row-open`);
    await page.waitForFunction((id) =>
      !document.querySelector(".record-pane")?.hidden
      && document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === id,
      initial.offscreenId, { timeout: 10000 });
    const inspectedId = await page.evaluate(() =>
      document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value ?? null);

    // 3. Scroll back to column 0 and verify scrollTop is preserved and highlight stays on row 45.
    const scrollTopBeforeLeft = await page.evaluate(() => document.querySelector("#records-table .tabulator-tableholder").scrollTop);
    await page.evaluate(() => { document.querySelector("#records-table .tabulator-tableholder").scrollLeft = 0; });
    await page.waitForFunction(() => Boolean(document.querySelector('#records-table [data-col="id"]')), null, { timeout: 10000 });
    await page.waitForTimeout(250);
    const backAtStart = await page.evaluate((k) => {
      const grid = document.querySelector("#records-table");
      const holder = grid.querySelector(".tabulator-tableholder");
      const tr = grid.querySelector(`.tt-row[data-key="${CSS.escape(k)}"]`);
      return {
        hasId: Boolean(grid.querySelector('[data-col="id"]')),
        highlighted: tr?.getAttribute("aria-current") === "true" && tr?.getAttribute("aria-selected") === "true",
        scrollTop: Math.round(holder.scrollTop),
        focusInsideGrid: Boolean(grid.contains(document.activeElement)),
        focusKey: String(grid.focusKey ?? ""),
      };
    }, initial.offscreenKey);

    // 4. Hide/show (#panes display:none via Chat tab, then back) must resync and not render a blank viewport.
    await page.evaluate(() => { document.querySelector("#panes").style.display = "none"; });
    await page.waitForTimeout(80);
    await page.evaluate(() => { document.querySelector("#panes").style.display = ""; });
    await page.waitForTimeout(200);
    const afterHideShow = await page.evaluate(() => {
      const slot = document.querySelector("#records-table-slot");
      const slotRect = slot.getBoundingClientRect();
      const visibleRows = [...document.querySelectorAll("#records-table .tt-row")].filter((tr) => {
        const r = tr.getBoundingClientRect();
        return r.bottom > slotRect.top && r.top < slotRect.bottom;
      });
      return { visibleRowCount: visibleRows.length };
    });

    console.log(JSON.stringify({ pageErrors, initial, selectOk, atCol520, inspectedId, scrollTopBeforeLeft, backAtStart, afterHideShow }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_tabulator_wide_virtualization_offscreen_select_and_horizontal_scroll(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        # 520 visible columns (id + c0..c518): exceeds old 500-column cap and triggers 50-row default page size.
        rows = [{"id": i, **{f"c{j}": f"val {i}-{j}" for j in range(519)}} for i in range(120)]
        rt.bucket.add_table("wide", rows, key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_WIDE_TABULATOR_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == [], out
    assert out["initial"]["engine"] == "tabulator", out
    assert out["initial"]["shownCount"] == 50, out
    assert out["initial"]["selectedPageSize"] == 50, out
    assert 10 in out["initial"]["pageSizes"], out
    assert out["initial"]["hasColPager"] is False, out
    assert out["initial"]["totalCols"] == 521, out  # 520 data cols + Review
    assert 0 < out["initial"]["mountedRows"] < out["initial"]["shownCount"], out["initial"]
    assert 0 < out["initial"]["mountedCellsPerRow"] < 40, out["initial"]
    assert out["selectOk"] is True, out
    assert out["atCol520"]["hasC518"] is True, out
    assert 0 < out["atCol520"]["mountedCellsPerRow"] < 40, out["atCol520"]
    assert out["atCol520"]["highlighted"] is True, out
    assert out["atCol520"]["eyeInView"] is True, out
    assert out["inspectedId"] == out["initial"]["offscreenId"], out
    assert out["scrollTopBeforeLeft"] > 500, out
    assert out["backAtStart"]["hasId"] is True, out
    assert out["backAtStart"]["highlighted"] is True, out
    assert abs(out["backAtStart"]["scrollTop"] - out["scrollTopBeforeLeft"]) < 50, out
    assert out["backAtStart"]["focusInsideGrid"] is True and out["backAtStart"]["focusKey"] == out["initial"]["offscreenKey"], out
    assert out["afterHideShow"]["visibleRowCount"] > 0, out


_ULTRA_WIDE_LIMIT_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage();
  try {
    const out = await page.evaluate(async ([litSrc, tableSrc]) => {
      const load = (src) => import(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
      const { html, render, nothing, noChange } = await load(litSrc);
      const mod = await load(tableSrc);
      customElements.define("laceleaf-table", class extends HTMLElement { configure() {} select() {} });
      const limits = {};
      for (const n of [10, 500, 1000, 2000, 5000, 6000]) {
        const view = mod.createView();
        const cols = Array.from({ length: n }, (_, i) => `c${i}`);
        let asked = null;
        const ctx = {
          html, nothing, noChange, root: document.body, reason: "mount", state: {}, params: {},
          tables: { t: { role: "table", columns: cols } }, select() {}, afterRender() {}, esc: String,
          redraw() {},
          api: async (url) => { asked = url; return { rows: [], columns: cols.slice(0, 5), total_rows: 0 }; },
        };
        render(await view.render(ctx), document.body);
        const u = new URL(asked, "http://localhost");
        limits[n] = { limit: Number(u.searchParams.get("limit")), hasColLimit: u.searchParams.has("col_limit"), hasColOffset: u.searchParams.has("col_offset") };
      }
      return limits;
    }, [cfg.lit, cfg.table]);
    console.log(JSON.stringify(out));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_default_limit_for_ultra_wide_tables_uses_actual_cols_and_10_row_fallback() -> None:
    assets = Path(__file__).resolve().parents[1] / "src" / "marquis"
    out = _run_pw(_ULTRA_WIDE_LIMIT_JS, {
        "lit": (assets / "shell/assets/lit-html.esm.js").read_text(encoding="utf8"),
        "table": (assets / "views/assets/table.js").read_text(encoding="utf8"),
    })
    assert out == {
        "10": {"limit": 500, "hasColLimit": False, "hasColOffset": False},
        "500": {"limit": 100, "hasColLimit": False, "hasColOffset": False},
        "1000": {"limit": 50, "hasColLimit": False, "hasColOffset": False},
        "2000": {"limit": 25, "hasColLimit": False, "hasColOffset": False},
        "5000": {"limit": 10, "hasColLimit": False, "hasColOffset": False},
        "6000": {"limit": 10, "hasColLimit": False, "hasColOffset": False},
    }, out


_LONG_HEADER_AND_FOCUS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });

    // Part 1: 30 columns (>25 col virtualization threshold) with long header names.
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "wide30", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length > 5, null, { timeout: 15000 });
    await page.waitForTimeout(250);

    const headers = await page.evaluate(() => {
      const ths = [...document.querySelectorAll("#records-table .tabulator-col[data-col]")].slice(0, 4);
      return ths.map((th) => ({
        col: th.dataset.col,
        title: th.getAttribute("title"),
        thW: Math.round(th.getBoundingClientRect().width),
        contentW: Math.round(th.scrollWidth),
        overflow: th.scrollWidth > th.clientWidth + 2,
      }));
    });

    const menuHit = await page.evaluate(() => {
      const btn = document.querySelector('#records-table [data-col="respondent_household_income_bracket_00"] .tabulator-header-popup-button');
      const r = btn.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return { hitIsMenu: Boolean(hit && (hit === btn || btn.contains(hit))), thCol: hit?.closest("[data-col]")?.dataset.col || "" };
    });

    await page.click('#records-table [data-col="respondent_household_income_bracket_00"] .tabulator-header-popup-button');
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 5000 });
    const menuItems = await page.$$eval(".tabulator-menu .tabulator-menu-item", (els) => els.map((e) => e.textContent.trim()));
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector(".tabulator-menu"), null, { timeout: 5000 });

    await page.click('#records-table [data-col="respondent_household_income_bracket_00"] .tabulator-col-title');
    await page.waitForFunction(() =>
      document.querySelector('#records-table [data-col="respondent_household_income_bracket_00"]')?.getAttribute("aria-sort") === "ascending",
      null, { timeout: 10000 });
    const sortBounds = await page.evaluate(() => {
      const th = document.querySelector('#records-table [data-col="respondent_household_income_bracket_00"]');
      const s = th.querySelector(".tabulator-col-title");
      return {
        ariaSort: th.getAttribute("aria-sort"),
        sortFits: Math.round(s.getBoundingClientRect().right) <= Math.round(th.getBoundingClientRect().right) + 2,
      };
    });

    // Part 2: 300-row table — keyboard navigation, Space, and focus survival across data refresh.
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "tall", as: "table" }]));
    await page.waitForFunction(() => document.querySelector("#records-table")?.shownCount === 300, null, { timeout: 15000 });
    await page.waitForTimeout(250);

    await page.evaluate(() => { document.querySelector("#records-table .tabulator-tableholder").scrollTop = 4000; });
    await page.waitForTimeout(300);

    const pickTwoVisibleRows = () => page.evaluate(() => {
      const holder = document.querySelector("#records-table .tabulator-tableholder");
      const sr = holder.getBoundingClientRect();
      const vis = [...document.querySelectorAll("#records-table .tt-row")].filter((tr) => {
        const r = tr.getBoundingClientRect();
        return r.top >= sr.top + 8 && r.bottom <= sr.bottom;
      });
      const grid = document.querySelector("#records-table");
      const idxOf = (k) => grid.rows.findIndex((r) => String(r[grid.keyName]) === String(k));
      const a = vis[4], b = vis[5];
      return {
        a: { key: a.dataset.key, index: idxOf(a.dataset.key), id: a.querySelector(".tabulator-cell").textContent.trim() },
        b: { key: b.dataset.key, index: idxOf(b.dataset.key), id: b.querySelector(".tabulator-cell").textContent.trim() },
      };
    });

    const pair = await pickTwoVisibleRows();
    const target1 = pair.a;
    // Two-row eye test: click row A, click Review eye on row B, wheel both out of view, press Space -> must stay on B.
    await page.click(`#records-table .tt-row[data-key="${pair.a.key}"] .tabulator-cell:first-child`);
    await page.waitForTimeout(150);
    await page.click(`#records-table .tt-row[data-key="${pair.b.key}"] .row-open`);
    await page.waitForFunction((id) =>
      !document.querySelector(".record-pane")?.hidden
      && document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === id,
      pair.b.id, { timeout: 10000 });
    await page.mouse.move(700, 450);
    await page.mouse.wheel(0, -3500);
    await page.waitForTimeout(400);
    await page.keyboard.press(" ");
    await page.waitForTimeout(300);
    const twoRowEyeSpaceId = await page.evaluate(() =>
      document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value ?? null);
    await page.click("#rail-close");
    await page.waitForFunction(() => document.querySelector(".record-pane")?.hidden, null, { timeout: 5000 });
    await page.evaluate((k) => document.querySelector("#records-table").scrollToRow(k), target1.key);
    await page.waitForFunction((k) => Boolean(document.querySelector(`#records-table .tt-row[data-key="${CSS.escape(k)}"]`)), target1.key, { timeout: 5000 });

    await page.click(`#records-table .tt-row[data-key="${target1.key}"] .tabulator-cell:first-child`);
    await page.waitForTimeout(200);

    // Wheel scroll far up so the focused row unmounts; test Space immediately (opens Record for target1), then close and press ArrowDown.
    await page.mouse.move(700, 450);
    await page.mouse.wheel(0, -3500);
    await page.waitForTimeout(400);
    const afterWheel = await page.evaluate(() => ({
      activeTag: document.activeElement?.tagName,
      insideGrid: Boolean(document.querySelector("#records-table")?.contains(document.activeElement)),
    }));
    await page.keyboard.press(" ");
    await page.waitForFunction((id) =>
      !document.querySelector(".record-pane")?.hidden
      && document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === id,
      target1.id, { timeout: 10000 });
    const spaceOpenedId = await page.evaluate(() =>
      document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value ?? null);
    await page.click("#rail-close");
    await page.waitForFunction(() => document.querySelector(".record-pane")?.hidden, null, { timeout: 5000 });
    await page.waitForTimeout(150);
    // Wheel up again so target1 is unmounted before testing ArrowDown from host focus.
    await page.mouse.move(700, 450);
    await page.mouse.wheel(0, -3500);
    await page.waitForTimeout(400);
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(400);
    const afterWheelArrow = await page.evaluate(() => {
      const grid = document.querySelector("#records-table");
      const sel = grid.querySelector('.tt-row[aria-selected="true"]');
      return {
        selectedIndex: sel ? grid.rows.findIndex((r) => String(r[grid.keyName]) === sel.dataset.key) : null,
        insideGrid: Boolean(grid.contains(document.activeElement)),
      };
    });

    // Trigger a data refresh (same path as SSE data_changed) and verify ArrowDown still advances +1.
    const indexBeforeRefresh = afterWheelArrow.selectedIndex;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await page.waitForTimeout(800);
    const afterRefresh = await page.evaluate(() => ({
      insideGrid: Boolean(document.querySelector("#records-table")?.contains(document.activeElement)),
    }));
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(300);
    const afterRefreshArrow = await page.evaluate(() => {
      const grid = document.querySelector("#records-table");
      const sel = grid.querySelector('.tt-row[aria-selected="true"]');
      return {
        selectedIndex: sel ? grid.rows.findIndex((r) => String(r[grid.keyName]) === sel.dataset.key) : null,
        insideGrid: Boolean(grid.contains(document.activeElement)),
      };
    });

    console.log(JSON.stringify({
      pageErrors, headers, menuHit, menuItems, sortBounds,
      pair, twoRowEyeSpaceId, target1, afterWheel, spaceOpenedId, afterWheelArrow, indexBeforeRefresh, afterRefresh, afterRefreshArrow,
    }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_tabulator_long_headers_and_keyboard_focus_across_refresh(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        wide30 = [{"id": i, **{f"respondent_household_income_bracket_{j:02d}": ("short" if j % 2 else f"long value {i} " * 6) for j in range(30)}} for i in range(100)]
        tall = [{"id": i, "name": f"row{i:03d}", "b": "x"} for i in range(300)]
        rt.bucket.add_table("wide30", wide30, key="id")
        rt.bucket.add_table("tall", tall, key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_LONG_HEADER_AND_FOCUS_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == [], out
    # No header overflows its cell, every header exposes its full name via native title, short `id` is narrower than long headers, menu is clickable, sort fits.
    assert all(not h["overflow"] for h in out["headers"]), out["headers"]
    assert all(h["title"] == h["col"] for h in out["headers"]), out["headers"]
    assert out["headers"][1]["title"] == "respondent_household_income_bracket_00", out["headers"]
    assert out["headers"][0]["thW"] < out["headers"][1]["thW"], out["headers"]
    assert out["menuHit"] == {"hitIsMenu": True, "thCol": "respondent_household_income_bracket_00"}, out["menuHit"]
    assert "Filter this column..." in out["menuItems"], out["menuItems"]
    assert out["sortBounds"] == {"ariaSort": "ascending", "sortFits": True}, out["sortBounds"]
    assert out["twoRowEyeSpaceId"] == out["pair"]["b"]["id"], out
    assert out["afterWheel"]["insideGrid"] is True, out["afterWheel"]
    assert out["spaceOpenedId"] == out["target1"]["id"], out
    assert out["afterWheelArrow"]["selectedIndex"] == out["target1"]["index"] + 1, out
    assert out["afterRefresh"]["insideGrid"] is True, out["afterRefresh"]
    assert out["afterRefreshArrow"]["selectedIndex"] == out["indexBeforeRefresh"] + 1, out


_TABREG_REGRESSIONS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  const evilCol = '<img src=x onerror="window.__xss=1">';
  const evilDesc = 'Desc <img src=x onerror="window.__xss=2">';
  await page.route("**/api/tables/evil/rows*", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    if (body.rows) body.column_meta = { ...(body.column_meta || {}), [evilCol]: { description: evilDesc } };
    await route.fulfill({ response: res, json: body });
  });
  const open = async (t, text) => {
    await page.evaluate((tbl) => window.marquis.openPanes([{ kind: "table", table: tbl, as: "table" }]), t);
    await page.getByText(text, { exact: true }).first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(300);
  };
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });

    // 1. XSS column name, header description, and "No rows are missing <col>" render literally as text.
    await open("evil", "safe-value");
    const xssHeader = await page.evaluate((col) => ({
      xss: window.__xss ?? null,
      headerText: document.querySelector(`#records-table .tabulator-col[data-col="${CSS.escape(col)}"] .tabulator-col-title`)?.textContent ?? "",
      imgCount: document.querySelectorAll("#records-table img").length,
    }), evilCol);
    await page.click(`#records-table .tabulator-col[data-col="${evilCol.replaceAll('"', '\\"')}"] .tabulator-header-popup-button`);
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 5000 });
    const xssMenu = await page.evaluate(() => ({
      xss: window.__xss ?? null,
      items: [...document.querySelectorAll(".tabulator-menu .tabulator-menu-item")].map((e) => e.textContent.trim()),
      menuImgCount: document.querySelectorAll(".tabulator-menu img").length,
    }));
    await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Show missing rows" }).click();
    await page.waitForFunction(() => document.querySelector("#records-table")?.innerText.includes("No rows are missing"), null, { timeout: 10000 });
    await page.waitForTimeout(200);
    const xssMissing = await page.evaluate(() => ({
      xss: window.__xss ?? null,
      placeholderText: document.querySelector("#records-table .tabulator-placeholder-contents")?.textContent?.trim() ?? "",
      imgCount: document.querySelectorAll("#records-table img").length,
    }));

    // 2. 41-column wide table scrolled right: sorting a right-side column preserves scrollLeft with zero page errors.
    await open("wide", "v0-0");
    await page.evaluate(() => { document.querySelector("#records-table .tabulator-tableholder").scrollLeft = 3000; });
    await page.waitForTimeout(400);
    const leftBeforeSort = await page.evaluate(() => Math.round(document.querySelector("#records-table .tabulator-tableholder").scrollLeft));
    const rightHeader = await page.evaluate(() => {
      const cols = [...document.querySelectorAll("#records-table .tabulator-col[data-col]")].map((e) => ({
        col: e.dataset.col,
        r: e.querySelector(".tabulator-col-title")?.getBoundingClientRect() || e.getBoundingClientRect(),
      })).filter((x) => /^col_\d+$/.test(x.col) && x.r.width > 0 && x.r.left > 650 && x.r.right < 1250);
      const pick = cols[0];
      return pick ? { col: pick.col, x: pick.r.left + pick.r.width / 2, y: pick.r.top + pick.r.height / 2 } : null;
    });
    if (rightHeader) {
      await page.mouse.click(rightHeader.x, rightHeader.y);
      await page.waitForFunction((col) =>
        document.querySelector(`#records-table .tabulator-col[data-col="${CSS.escape(col)}"]`)?.getAttribute("aria-sort") === "ascending",
        rightHeader.col, { timeout: 10000 });
      await page.waitForTimeout(300);
    }
    const leftAfterSort = await page.evaluate(() => Math.round(document.querySelector("#records-table .tabulator-tableholder").scrollLeft));

    // 3. 5x PageDown on a 400-row table scrolls smoothly past 2000px (does not stick around ~1000px).
    await open("tall", "t0");
    await page.getByText("t0", { exact: true }).first().click();
    await page.waitForTimeout(200);
    const pageDownTops = [];
    for (let i = 0; i < 5; i++) {
      await page.keyboard.press("PageDown");
      await page.waitForTimeout(300);
      pageDownTops.push(await page.evaluate(() => Math.round(document.querySelector("#records-table .tabulator-tableholder").scrollTop)));
    }

    // 4. Space on a focused row opens Record Inspector AND keeps keyboard focus on that row; ArrowDown advances.
    await open("tall2", "u0");
    const [firstRowName, secondRowName] = await page.evaluate(() =>
      [...document.querySelectorAll('#records-table .tt-row .tabulator-cell[tabulator-field="name"]')].slice(0, 2).map((c) => c.textContent.trim()));
    await page.getByText(firstRowName, { exact: true }).first().click();
    await page.waitForTimeout(200);
    await page.keyboard.press("Space");
    await page.waitForFunction((n) =>
      !document.querySelector(".record-pane")?.hidden
      && document.querySelector('#record-inspector tr.ti-field[data-name="name"] .ti-value')?.value === n,
      firstRowName, { timeout: 10000 });
    await page.waitForTimeout(300);
    const afterSpace = await page.evaluate(() => {
      const a = document.activeElement;
      const grid = document.querySelector("#records-table");
      return {
        tag: a?.tagName ?? null,
        isRow: Boolean(a?.classList?.contains("tt-row")),
        insideGrid: Boolean(grid && grid.contains(a)),
        inspected: document.querySelector('#record-inspector tr.ti-field[data-name="name"] .ti-value')?.value ?? null,
      };
    });
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction((n) =>
      document.querySelector('#record-inspector tr.ti-field[data-name="name"] .ti-value')?.value === n,
      secondRowName, { timeout: 10000 });
    const afterArrow = await page.evaluate(() => ({
      selectedText: document.querySelector('#records-table .tt-row[aria-selected="true"] .tabulator-cell[tabulator-field="name"]')?.textContent?.trim() ?? null,
      inspected: document.querySelector('#record-inspector tr.ti-field[data-name="name"] .ti-value')?.value ?? null,
    }));

    // 5. Chat preview grid: 1-line clamped cells, bounded width, sticky header, and XSS-safe headers.
    const chatPreview = await page.evaluate(async () => {
      const host = document.createElement("div");
      host.style.cssText = "position:fixed;inset:60px auto auto 20px;width:420px;background:#fff;z-index:99999;";
      document.body.append(host);
      const t = document.createElement("laceleaf-table");
      t.setAttribute("readonly", "");
      t.className = "chat-preview-grid";
      host.append(t);
      const xssCol = '<img src=x onerror="window.__xss=3">';
      const cols = ["file", "A long summary column", xssCol, "n"];
      const rows = Array.from({ length: 12 }, (_, i) => ({
        id: i,
        file: `report_${i}.pdf`,
        "A long summary column": "The council voted to defer the paving contract until the audit is complete. ".repeat(i + 1),
        [xssCol]: "<b>x</b>",
        n: i,
      }));
      t.config = { readOnly: true, keyCol: "id", columns: cols.map((c) => ({ key: c, label: c, sortable: false })), rows, emptyMessage: "No rows yet." };
      await new Promise((r) => setTimeout(r, 350));
      const row3 = t.querySelectorAll(".tt-row")[3];
      const cellHeights = [...row3.querySelectorAll(".tabulator-cell")].map((c) => Math.round(c.getBoundingClientRect().height));
      const colWidths = [...t.querySelectorAll(".tabulator-col")].map((c) => Math.round(c.getBoundingClientRect().width));
      const holder = t.querySelector(".tabulator-tableholder");
      holder.scrollTop = 80;
      const scrollTop = Math.round(holder.scrollTop);
      const headRel = Math.round(t.querySelector(".tabulator-header").getBoundingClientRect().top - t.getBoundingClientRect().top);
      const imgCount = t.querySelectorAll("img").length;
      const xss = window.__xss ?? null;
      host.remove();
      return { cellHeights, colWidths, scrollTop, headRel, imgCount, xss };
    });

    console.log(JSON.stringify({ pageErrors, xssHeader, xssMenu, xssMissing, leftBeforeSort, rightHeader, leftAfterSort, pageDownTops, firstRowName, secondRowName, afterSpace, afterArrow, chatPreview }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_tabulator_regressions_xss_wide_sort_pagedown_space_and_preview(tmp_path: Path) -> None:
    evil_col = '<img src=x onerror="window.__xss=1">'
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("evil", [{"id": 1, evil_col: "safe-value"}], key="id")
        rt.bucket.add_table("wide", [{"id": i, **{f"col_{j:02d}": f"v{i}-{j}" for j in range(40)}} for i in range(60)], key="id")
        rt.bucket.add_table("tall", [{"id": i, "name": f"t{i}"} for i in range(400)], key="id")
        rt.bucket.add_table("tall2", [{"id": i, "name": f"u{i}"} for i in range(400)], key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_TABREG_REGRESSIONS_JS, {"url": srv.url.rstrip("/") + "/"}, timeout=120)
    assert out["pageErrors"] == [], out
    assert out["xssHeader"]["xss"] is None and out["xssHeader"]["imgCount"] == 0, out["xssHeader"]
    assert evil_col in out["xssHeader"]["headerText"], out["xssHeader"]
    assert out["xssMenu"]["xss"] is None and out["xssMenu"]["menuImgCount"] == 0, out["xssMenu"]
    assert any('Desc <img src=x onerror="window.__xss=2">' in item for item in out["xssMenu"]["items"]), out["xssMenu"]
    assert out["xssMissing"] == {"xss": None, "placeholderText": f"No rows are missing {evil_col}.", "imgCount": 0}, out["xssMissing"]
    assert out["rightHeader"] is not None, out
    assert out["leftBeforeSort"] >= 2800 and abs(out["leftAfterSort"] - out["leftBeforeSort"]) < 150, out
    assert out["pageDownTops"][-1] > 2000 and out["pageDownTops"][-1] > out["pageDownTops"][1], out["pageDownTops"]
    assert out["afterSpace"] == {"tag": "DIV", "isRow": True, "insideGrid": True, "inspected": out["firstRowName"]}, out["afterSpace"]
    assert out["afterArrow"] == {"selectedText": out["secondRowName"], "inspected": out["secondRowName"]}, out["afterArrow"]
    cp = out["chatPreview"]
    assert cp["xss"] is None and cp["imgCount"] == 0, cp
    assert all(h <= 30 for h in cp["cellHeights"]), cp
    assert all(w <= 190 for w in cp["colWidths"]), cp
    assert cp["scrollTop"] >= 60 and abs(cp["headRel"]) <= 2, cp
