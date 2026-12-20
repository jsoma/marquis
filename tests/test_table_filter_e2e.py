"""Chromium E2E for the Table view's filter rail: the Filter | Record tabs, the ROWS controls (search, sort, show), the
per-column cards (values, blank, histogram, range) and the active-filter chips, plus its layout at 1024x600."""
from __future__ import annotations

import functools
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

SHOT_DIR = os.environ.get("FILTER_SHOT_DIR", "")

ROWS = [
    {"id": 1, "name": "Ada", "city": "Boston", "amount": 10, "filed": date(2024, 1, 5), "tags": ["roads"]},
    {"id": 2, "name": "Ben", "city": "Boston", "amount": 20, "filed": date(2024, 9, 1), "tags": ["parks"]},
    {"id": 3, "name": "Cy", "city": "Denver", "amount": 30, "filed": date(2024, 3, 9), "tags": ["roads", "parks"]},
    {"id": 4, "name": "Dee", "city": None, "amount": None, "filed": date(2024, 4, 2), "tags": ["bridges"]},
    {"id": 5, "name": "Eve", "city": "", "amount": 50, "filed": date(2024, 6, 30), "tags": ["roads"]},
    {"id": 6, "name": "Fay", "city": "Austin", "amount": 60, "filed": date(2024, 11, 11), "tags": ["parks"]},
    {"id": 7, "name": "Gus", "city": "Denver", "amount": 70, "filed": date(2024, 12, 31), "tags": ["roads"]},
]


def _shot(name: str) -> str:
    return str(Path(SHOT_DIR) / name) if SHOT_DIR else ""


def _fixture(rt: ShellRuntime) -> None:
    rt.bucket.add_table("people", ROWS, key="id")


@functools.cache
def _backend_filters() -> bool:
    """True once `/rows` reports column types, i.e. the server applies q, blank, min and max."""
    with tempfile.TemporaryDirectory() as tmp, ShellRuntime(Path(tmp) / "proj") as rt:
        _fixture(rt)
        return "column_types" in rt.ops.table_data("people", {"preview": "1"})


needs_backend = pytest.mark.skipif(not _backend_filters(), reason="server does not apply q/blank/min/max yet")

_PRELUDE = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const launch = () => chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
// cfg.mock: answer `values=amount` and `values=filed` with fixed histograms, so the range controls can be driven
// whatever the server supports. The bins are synthetic test data, not counts of the fixture rows.
const MOCK = {
  amount: { values: [], has_more: false, blank_count: 1, distinct_count: 6, column_type: "numeric",
    histogram: { min: 10, max: 70, bins: Array.from({ length: 12 }, (_, i) => ({ lo: 10 + i * 5, hi: 15 + i * 5, count: i % 3 })) } },
  filed: { values: [], has_more: false, blank_count: 0, distinct_count: 7, column_type: "date",
    histogram: { min: "2024-01-01", max: "2024-12-31", bins: Array.from({ length: 12 }, (_, i) => ({
      lo: `2024-${String(i + 1).padStart(2, "0")}-01`, hi: i === 11 ? "2024-12-31" : `2024-${String(i + 2).padStart(2, "0")}-01`, count: 1 })) } },
};
const setup = async (browser, viewport) => {
  const page = await browser.newPage({ viewport });
  const pageErrors = [], urls = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("request", (r) => { if (r.url().includes("/api/tables/people/rows")) urls.push(r.url()); });
  if (cfg.mock) await page.route("**/api/tables/people/rows*", async (route) => {
    const v = new URL(route.request().url()).searchParams.get("values");
    if (MOCK[v]) return route.fulfill({ json: MOCK[v] });
    return route.continue();
  });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "people", as: "table" }]));
  await page.waitForFunction(() =>
    document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });
  return { page, pageErrors, urls };
};
const P = (u) => new URL(u).searchParams;
const rowsReqs = (urls) => urls.filter((u) => !P(u).has("values"));
const lastRows = (urls) => P(rowsReqs(urls).at(-1));
const valuesReq = (urls, col) => urls.filter((u) => P(u).get("values") === col).at(-1);
const waitReq = (page, urls, pred, label) => page.waitForFunction(() => true).then(async () => {
  for (let i = 0; i < 100; i++) { if (urls.some(pred)) return; await page.waitForTimeout(100); }
  throw new Error("no request: " + label);
});
const rail = (page) => page.evaluate(() => ({
  open: !document.querySelector(".table-rail").hidden,
  tab: document.querySelector('.rail-tab[aria-selected="true"]')?.id || null,
  filter: !document.querySelector(".filter-pane").hidden && document.querySelector(".filter-pane").getBoundingClientRect().width > 0,
  record: !document.querySelector(".record-pane").hidden && document.querySelector(".record-pane").getBoundingClientRect().width > 0,
  toggle: document.querySelector("#filter-toggle").getAttribute("aria-pressed"),
  selected: document.querySelector('#records-table .tt-row[aria-selected="true"] .tabulator-cell')?.textContent.trim() ?? null,
}));
const inspected = (page) => page.evaluate(() => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value ?? null);
const chips = (page) => page.$$eval("#active-filters .active-filter", (els) => els.map((b) => b.textContent.replace("×", "").trim()));
const setRange = (page, sel, value) => page.$eval(sel, (el, v) => {
  el.value = String(v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}, value);
"""

_WIRING_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    const out = { initial: await rail(page) };

    await page.click("#filter-toggle");
    await page.waitForSelector(".filter-pane:not([hidden]) #filter-search", { timeout: 5000 });
    out.filterOpen = await rail(page);
    await page.click("#records-table .tt-row:nth-child(3) .tabulator-cell:nth-of-type(2)");
    await page.waitForTimeout(200);
    out.rowClick = await rail(page);
    await page.click("#inspect-btn");
    await page.waitForFunction(() => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === "3", null, { timeout: 10000 });
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    out.inspect = { ...(await rail(page)), id: await inspected(page) };
    await page.click("#rail-tab-filter");
    await page.click("#records-table .tt-row:nth-child(5) .tabulator-cell:nth-of-type(2)");
    await page.waitForTimeout(200);
    out.rowClick2 = await rail(page);
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press(" ");
    await page.waitForFunction(() => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === "6", null, { timeout: 10000 });
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    out.space = { ...(await rail(page)), id: await inspected(page) };
    await page.click("#rail-tab-filter");
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.waitForFunction(() => document.querySelector('#record-inspector tr.ti-field[data-name="id"] .ti-value')?.value === "1", null, { timeout: 10000 });
    // Each toggle acts on the rail as drawn, so wait for the pane's render to show it before the next click.
    await page.waitForFunction(() => !document.querySelector(".record-pane").hidden, null, { timeout: 10000 });
    out.eye = await rail(page);
    await page.click("#filter-toggle");
    await page.waitForFunction(() => !document.querySelector(".filter-pane").hidden, null, { timeout: 10000 });
    out.toggleFromRecord = await rail(page);
    await page.click("#filter-toggle");
    await page.waitForFunction(() => document.querySelector(".table-rail").hidden, null, { timeout: 10000 });
    out.toggleClose = await rail(page);
    await page.click("#filter-toggle");
    await page.waitForSelector(".filter-pane:not([hidden]) #filter-search", { timeout: 5000 });

    // Typing is debounced into one request.
    const before = rowsReqs(urls).length;
    await page.type("#filter-search", "e", { delay: 40 });
    await page.type("#filter-search", "", { delay: 40 });
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).get("q") === "e", "q=e");
    await page.waitForTimeout(400);
    out.search = { qs: rowsReqs(urls).slice(before).map((u) => P(u).get("q")), qCol: lastRows(urls).get("q_col") };
    await page.selectOption("#filter-search-col", "name");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).get("q_col") === "name", "q_col=name");
    await page.waitForSelector('#active-filters .active-filter[data-chip="q"][aria-label$="in name"]', { timeout: 5000 });
    out.search.scoped = { q: lastRows(urls).get("q"), qCol: lastRows(urls).get("q_col"), chips: await chips(page) };

    // A text card: values with counts, a value checkbox and the blank checkbox.
    await page.click('.filter-card[data-col="city"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="city"] .fc-value[data-value="Boston"]', { timeout: 10000 });
    const cityValues = P(valuesReq(urls, "city"));
    out.city = { valuesQ: cityValues.get("q"), valuesQCol: cityValues.get("q_col"),
      options: await page.$$eval('.filter-card[data-col="city"] .fc-opt', (els) => els.map((l) => l.textContent.replace(/\s+/g, " ").trim())) };
    await page.check('.filter-card[data-col="city"] .fc-value[data-value="Boston"]');
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("filter").includes("city:Boston"), "filter=city:Boston");
    await page.check('.filter-card[data-col="city"] .fc-blank');
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("blank").includes("city"), "blank=city");
    await page.waitForSelector('#active-filters .active-filter[data-blank="city"]', { timeout: 5000 });
    out.city.rows = { filter: lastRows(urls).getAll("filter"), blank: lastRows(urls).getAll("blank") };
    out.city.checked = await page.$eval('.filter-card[data-col="city"] .fc-blank', (el) => el.checked);
    out.city.chips = await chips(page);

    // A numeric card (mocked histogram): bars, typed Min, slider Max.
    await page.click('.filter-card[data-col="amount"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="amount"] .fc-range-hi', { timeout: 10000 });
    const amountValues = P(valuesReq(urls, "amount"));
    out.amount = { bars: await page.$$eval('.filter-card[data-col="amount"] .fc-bar', (els) => els.length),
      blank: await page.$eval('.filter-card[data-col="amount"] .fc-blank-opt', (el) => el.textContent.trim()),
      meta: await page.$eval('.filter-card[data-col="amount"] .fc-meta', (el) => el.textContent.trim()),
      valuesScope: { filter: amountValues.getAll("filter"), blank: amountValues.getAll("blank"), q: amountValues.get("q") } };
    await page.fill('.filter-card[data-col="amount"] .fc-min', "abc");
    await page.press('.filter-card[data-col="amount"] .fc-min', "Tab");
    out.amount.invalid = await page.$eval('.filter-card[data-col="amount"] .fc-min', (el) => el.getAttribute("aria-invalid"));
    await page.fill('.filter-card[data-col="amount"] .fc-min', "20");
    await page.press('.filter-card[data-col="amount"] .fc-min', "Tab");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("min").includes("amount:20"), "min=amount:20");
    await setRange(page, '.filter-card[data-col="amount"] .fc-range-hi', 500);
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("max").includes("amount:40"), "max=amount:40");
    await page.waitForSelector('#active-filters .active-filter[data-max="amount:40"]', { timeout: 5000 });
    out.amount.rows = { min: lastRows(urls).getAll("min"), max: lastRows(urls).getAll("max") };
    out.amount.slider = await page.$eval('.filter-card[data-col="amount"] .fc-range-lo', (el) => el.value);
    out.amount.inRange = await page.$$eval('.filter-card[data-col="amount"] .fc-bar', (els) => els.map((b) => b.classList.contains("in-range")));

    // A date card: ISO bounds from the slider.
    await page.click('.filter-card[data-col="filed"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="filed"] .fc-range-lo', { timeout: 10000 });
    await setRange(page, '.filter-card[data-col="filed"] .fc-range-lo', 500);
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("min").some((m) => m.startsWith("filed:")), "min=filed");
    out.filed = { min: lastRows(urls).getAll("min"), placeholder: await page.$eval('.filter-card[data-col="filed"] .fc-max', (el) => el.placeholder) };
    await page.waitForTimeout(300);
    out.toggleText = await page.$eval("#filter-toggle", (el) => el.textContent.trim());
    out.chips = await chips(page);
    if (cfg.shot) await page.screenshot({ path: cfg.shot });

    // Export asks for the same rows as the table.
    await page.evaluate(() => { HTMLAnchorElement.prototype.click = function () { window.__exportHref = this.href; }; });
    out.exportLabel = await page.$eval("#table-export-csv-btn", (el) => el.textContent.trim());
    out.exportDisabled = await page.$eval("#table-export-csv-btn", (el) => el.disabled);
    out.rowCount = await page.$eval("#row-count", (el) => el.textContent.trim());
    if (!out.exportDisabled) {
      await page.click("#table-export-csv-btn");
      const e = P(await page.evaluate(() => window.__exportHref));
      out.export = { q: e.get("q"), qCol: e.get("q_col"), filter: e.getAll("filter"), blank: e.getAll("blank"), min: e.getAll("min"), max: e.getAll("max") };
    }

    // Removing one chip drops one param; Clear all drops the rest.
    await page.click('#active-filters .active-filter[data-blank="city"]');
    await waitReq(page, urls, (u) => !P(u).has("values") && !P(u).has("blank") && P(u).has("filter"), "blank removed");
    await page.click("#clear-filters");
    await page.waitForFunction(() => !document.querySelector("#active-filters"), null, { timeout: 10000 });
    const last = lastRows(urls);
    out.cleared = { params: ["q", "q_col", "filter", "blank", "min", "max"].filter((k) => last.has(k)),
      search: await page.$eval("#filter-search", (el) => el.value), toggle: await page.$eval("#filter-toggle", (el) => el.textContent.trim()),
      checked: await page.$$eval(".fc-value:checked, .fc-blank:checked", (els) => els.length), rowCount: await page.$eval("#row-count", (el) => el.textContent.trim()) };

    // Sort and Show First N.
    await page.selectOption("#filter-sort", "amount");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).get("sort") === "amount", "sort=amount");
    await page.click("#sort-desc");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).get("sort") === "amount" && P(u).get("dir") === "desc", "dir=desc");
    await page.fill("#show-first-n", "2");
    await page.press("#show-first-n", "Tab");
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 2, null, { timeout: 10000 });
    out.first = { limit: lastRows(urls).get("limit"), offset: lastRows(urls).get("offset"), pressed: await page.$eval("#show-first", (el) => el.getAttribute("aria-pressed")),
      header: await page.$eval('#records-table [data-col="amount"]', (el) => el.getAttribute("aria-sort")), exportLabel: await page.$eval("#table-export-csv-btn", (el) => el.textContent.trim()) };
    await page.click("#show-all");
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 7, null, { timeout: 10000 });
    out.first.allLimit = lastRows(urls).get("limit");

    // The column header menu's "Filter this column..." opens/expands that column's card in the Filter Rail.
    await page.click('#records-table [data-col="tags"] .tabulator-header-popup-button');
    await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Filter this column..." }).click();
    await page.waitForSelector('.filter-card[data-col="tags"] .fc-value[data-value="parks"]', { timeout: 10000 });
    await page.check('.filter-card[data-col="tags"] .fc-value[data-value="parks"]');
    await page.waitForSelector('#active-filters .active-filter[data-filter="tags:parks"]', { timeout: 10000 });
    out.menu = { checked: await page.$eval('.filter-card[data-col="tags"] .fc-value[data-value="parks"]', (el) => el.checked), badge: await page.$eval("#filter-toggle", (el) => el.textContent.trim()) };
    await page.click('.filter-card[data-col="tags"] .fc-select-all');
    await page.waitForFunction(() => document.querySelectorAll('#active-filters .active-filter[data-filter^="tags:"]').length >= 3, null, { timeout: 10000 });
    out.menu.selectAll = lastRows(urls).getAll("filter");
    console.log(JSON.stringify({ out, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_filter_rail_tabs_and_request_wiring(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_WIRING_JS, {"url": srv.url.rstrip("/") + "/", "mock": True, "shot": _shot("filter-rail-1440.png")})
    assert res["pageErrors"] == []
    out = res["out"]
    assert out["initial"]["open"] is False and out["initial"]["record"] is False
    assert out["filterOpen"]["tab"] == "rail-tab-filter" and out["filterOpen"]["filter"] is True and out["filterOpen"]["toggle"] == "true"
    # A row click selects the row and keeps Filter showing; Inspect, Space and the eye switch to Record.
    assert out["rowClick"]["tab"] == "rail-tab-filter" and out["rowClick"]["filter"] is True and out["rowClick"]["selected"] == "3"
    assert out["inspect"]["tab"] == "rail-tab-record" and out["inspect"]["record"] is True and out["inspect"]["id"] == "3"
    assert out["rowClick2"]["tab"] == "rail-tab-filter" and out["rowClick2"]["selected"] == "5"
    assert out["space"]["tab"] == "rail-tab-record" and out["space"]["id"] == "6"
    assert out["eye"]["tab"] == "rail-tab-record" and out["eye"]["record"] is True
    assert out["toggleFromRecord"]["tab"] == "rail-tab-filter" and out["toggleFromRecord"]["open"] is True
    assert out["toggleClose"]["open"] is False and out["toggleClose"]["record"] is False

    s = out["search"]
    assert s["qs"] == ["e"] and s["qCol"] is None, s
    assert s["scoped"]["q"] == "e" and s["scoped"]["qCol"] == "name" and s["scoped"]["chips"] == ["Search: e in name"], s

    c = out["city"]
    # Field counts are asked for within the current search.
    assert c["valuesQ"] == "e" and c["valuesQCol"] == "name", c
    assert any(o.startswith("Boston") for o in c["options"]), c
    assert c["rows"] == {"filter": ["city:Boston"], "blank": ["city"]} and c["checked"] is True, c
    assert c["chips"] == ["Search: e in name", "city: Boston", "city: blank"], c

    a = out["amount"]
    assert a["bars"] == 12 and a["blank"] == "1 blank" and a["meta"] == "numeric · 6 values", a
    assert a["valuesScope"] == {"filter": ["city:Boston"], "blank": ["city"], "q": "e"}, a
    assert a["invalid"] == "true"
    assert a["rows"] == {"min": ["amount:20"], "max": ["amount:40"]}, a
    # The typed Min moves the low thumb: (20 - 10) / 60 of the track.
    assert a["slider"] == "167", a
    # Bins touching 20..40 with a count are drawn in range.
    assert a["inRange"] == [False, True, True, False, True, True, False, False, False, False, False, False], a

    f = out["filed"]
    assert len(f["min"]) == 2 and f["min"][1] in ("filed:2024-07-01", "filed:2024-07-02"), f
    assert f["placeholder"] == "2024-12-31"
    assert out["toggleText"] == "Filter6", out["toggleText"]
    assert any(c.startswith("filed ≥ 2024-07") for c in out["chips"]), out["chips"]

    n = out["rowCount"].split()[0]
    assert out["exportLabel"] == f"Export CSV ({n})", out
    assert out["exportDisabled"] is False, out
    assert out["export"] == {"q": "e", "qCol": "name", "filter": ["city:Boston"], "blank": ["city"],
                             "min": ["amount:20", f["min"][1]], "max": ["amount:40"]}, out["export"]

    cl = out["cleared"]
    assert cl == {"params": [], "search": "", "toggle": "Filter", "checked": 0, "rowCount": "7 rows"}, cl
    fi = out["first"]
    assert fi["limit"] == "2" and fi["offset"] == "0" and fi["pressed"] == "true" and fi["header"] == "descending", fi
    # First N limits the screen only; the export still covers every row.
    assert fi["exportLabel"] == "Export CSV" and fi["allLimit"] == "500", fi
    assert out["menu"]["checked"] is True and out["menu"]["badge"] == "Filter1", out["menu"]
    assert sorted(out["menu"]["selectAll"]) == ["tags:bridges", "tags:parks", "tags:roads"], out["menu"]


_LAYOUT_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors } = await setup(browser, cfg.viewport);
    if (cfg.chat) {
      const chatOpen = await page.evaluate(() => !!document.querySelector("#chat-log")?.offsetParent);
      if (!chatOpen) await page.click("#chat-toggle");
      await page.waitForTimeout(300);
    }
    await page.click("#filter-toggle");
    await page.waitForSelector(".filter-pane:not([hidden]) #filter-search", { timeout: 5000 });
    await page.waitForTimeout(200);
    const searchInView = await page.evaluate(() => {
      const r = document.querySelector("#filter-search").getBoundingClientRect();
      return r.top >= 0 && r.bottom <= window.innerHeight;
    });
    for (const col of ["city", "amount", "filed"]) {
      await page.click(`.filter-card[data-col="${col}"] .fc-head`);
      await page.waitForSelector(`.filter-card[data-col="${col}"] .fc-body :is(.fc-opt, .fc-bounds)`, { timeout: 10000 });
    }
    // Opening the cards may scroll a stacked stage; measure from its top.
    await page.evaluate(() => { document.querySelector(".pane-body").scrollTop = 0; });
    await page.waitForTimeout(300);
    const m = await page.evaluate(() => {
      const r = (el) => el.getBoundingClientRect();
      const railEl = document.querySelector(".table-rail"), pane = document.querySelector(".filter-pane");
      const st = document.querySelector(".pane-body");
      const inside = [...pane.querySelectorAll(".filter-card, .fp-section input, .fp-section select, .fp-seg, .fc-range")]
        .filter((el) => r(el).right > r(pane).right + 1 || r(el).left < r(pane).left - 1).map((el) => el.className || el.id);
      return { vw: window.innerWidth, railRight: r(railEl).right, railLeft: r(railEl).left, railTop: r(railEl).top,
        paneOverflow: pane.scrollWidth - pane.clientWidth, railOverflow: railEl.scrollWidth - railEl.clientWidth, inside,
        paneH: r(pane).height, slotBottom: r(document.querySelector("#records-table-slot")).bottom,
        slotLeft: r(document.querySelector("#records-table-slot")).left, slotH: r(document.querySelector("#records-table-slot")).height,
        toolbarTop: r(document.querySelector("#table-view")).top, stageTop: r(st).top, docOverflow: document.documentElement.scrollWidth - window.innerWidth };
    });
    if (cfg.shot) await page.screenshot({ path: cfg.shot });
    console.log(JSON.stringify({ m, pageErrors, searchInView }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.parametrize("size", [(1440, 900), (1024, 600)], ids=["1440x900", "1024x600"])
def test_filter_rail_fits_without_horizontal_overflow(tmp_path: Path, size: tuple[int, int]) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_LAYOUT_JS, {"url": srv.url.rstrip("/") + "/", "mock": True, "chat": True,
                                       "viewport": {"width": size[0], "height": size[1]},
                                       "shot": _shot(f"filter-rail-chat-{size[0]}x{size[1]}.png")})
    assert res["pageErrors"] == []
    # Opening Filter shows its search box without scrolling, also when the rail stacks under the table.
    assert res["searchInView"] is True, res
    m = res["m"]
    assert m["railRight"] <= m["vw"] and m["docOverflow"] <= 0, m
    assert m["paneOverflow"] <= 0 and m["railOverflow"] <= 0 and m["inside"] == [], m
    assert m["toolbarTop"] >= m["stageTop"] - 1, m
    if size == (1024, 600):
        # With the chat open the stage is narrow: the rail stacks under the table with a usable height.
        assert m["railTop"] >= m["slotBottom"] - 1 and abs(m["railLeft"] - m["slotLeft"]) < 2, m
        assert m["paneH"] >= 240 and m["slotH"] >= 200, m
    else:
        assert m["railLeft"] >= m["slotLeft"] + 400, m


_REAL_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    const out = {};
    await page.click("#filter-toggle");
    await page.waitForSelector(".filter-pane:not([hidden]) #filter-search", { timeout: 5000 });
    for (const col of ["city", "amount", "filed"]) {
      await page.click(`.filter-card[data-col="${col}"] .fc-head`);
      await page.waitForSelector(`.filter-card[data-col="${col}"] .fc-body :is(.fc-opt, .fc-bounds)`, { timeout: 10000 });
    }
    await page.waitForSelector('.filter-card[data-col="amount"] .fc-bar', { timeout: 10000 });
    const card = (col) => page.evaluate((c) => {
      const el = document.querySelector(`.filter-card[data-col="${c}"]`);
      return { type: el.dataset.type, meta: el.querySelector(".fc-meta").textContent.trim(),
        blank: el.querySelector(".fc-blank-opt")?.textContent.trim() ?? null,
        values: [...el.querySelectorAll(".fc-opt:not(.fc-blank-opt)")].map((l) => [...l.querySelectorAll("span")].map((t) => t.textContent).join(" ").trim()),
        bars: el.querySelectorAll(".fc-bar").length, min: el.querySelector(".fc-min")?.placeholder ?? null, max: el.querySelector(".fc-max")?.placeholder ?? null };
    }, col);
    out.initial = { city: await card("city"), amount: await card("amount"), filed: await card("filed"), rowCount: await page.$eval("#row-count", (e) => e.textContent.trim()) };

    // Search narrows the rows on the server and the other cards' counts.
    await page.fill("#filter-search", "bo");
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "2 of 7 rows", null, { timeout: 10000 });
    await page.waitForFunction(() => !document.querySelector('.filter-card[data-col="city"] .fc-value[data-value="Denver"]'), null, { timeout: 10000 });
    out.search = { rowCount: await page.$eval("#row-count", (e) => e.textContent.trim()), city: await card("city"),
      export: await page.$eval("#table-export-csv-btn", (e) => e.textContent.trim()) };
    await page.click('#active-filters .active-filter[data-chip="q"]');
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "7 rows", null, { timeout: 10000 });

    // Blank ORs with the same column's value; a range on another column ANDs.
    await page.check('.filter-card[data-col="city"] .fc-value[data-value="Boston"]');
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "2 of 7 rows", null, { timeout: 10000 });
    await page.check('.filter-card[data-col="city"] .fc-blank');
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "4 of 7 rows", null, { timeout: 10000 });
    await page.fill('.filter-card[data-col="amount"] .fc-min', "20");
    await page.press('.filter-card[data-col="amount"] .fc-min', "Tab");
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "2 of 7 rows", null, { timeout: 10000 });
    out.combined = { ids: await page.$$eval("#records-table .tt-row", (rows) => rows.map((r) => r.querySelector(".tabulator-cell").textContent.trim())),
      amount: await card("amount") };
    await page.fill('.filter-card[data-col="filed"] .fc-max', "2024-06-30");
    await page.press('.filter-card[data-col="filed"] .fc-max', "Tab");
    await page.waitForFunction(() => document.querySelector("#row-count").textContent.trim() === "1 of 7 rows", null, { timeout: 10000 });
    out.dated = await page.$$eval("#records-table .tt-row", (rows) => rows.map((r) => r.querySelector(".tabulator-cell").textContent.trim()));
    console.log(JSON.stringify({ out, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_backend
def test_filter_rail_against_the_server(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_REAL_JS, {"url": srv.url.rstrip("/") + "/", "mock": False})
    assert res["pageErrors"] == []
    out = res["out"]
    ini = out["initial"]
    assert ini["rowCount"] == "7 rows"
    assert ini["city"]["type"] == "text" and ini["city"]["blank"] == "2 blank", ini["city"]
    assert sorted(ini["city"]["values"]) == ["Austin 1", "Boston 2", "Denver 2"], ini["city"]
    assert ini["amount"]["type"] == "numeric" and ini["amount"]["blank"] == "1 blank" and ini["amount"]["bars"] == 12, ini["amount"]
    assert ini["amount"]["min"] == "10" and ini["amount"]["max"] == "70", ini["amount"]
    assert ini["filed"]["type"] == "date" and ini["filed"]["min"] == "2024-01-05" and ini["filed"]["max"] == "2024-12-31", ini["filed"]
    assert ini["filed"]["bars"] >= 1 and ini["filed"]["blank"] is None, ini["filed"]

    s = out["search"]
    # "bo" matches only the two Boston rows, in any visible column; neither has a blank city.
    assert s["rowCount"] == "2 of 7 rows" and s["export"] == "Export CSV (2)", s
    assert s["city"]["values"] == ["Boston 2"] and s["city"]["blank"] is None, s["city"]

    # (Boston or blank city) and amount >= 20: Ben (20) and Eve (50); Ada is 10, Dee has no amount.
    assert out["combined"]["ids"] == ["2", "5"], out["combined"]
    assert out["dated"] == ["5"], out["dated"]


_BOUNDS_AND_FIRST_N_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    const bad = [];
    page.on("response", (r) => { if (r.status() >= 400) bad.push([r.status(), r.url()]); });
    await page.click("#filter-toggle");
    await page.click('.filter-card[data-col="score"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="score"] .fc-range-lo', { timeout: 10000 });
    await setRange(page, '.filter-card[data-col="score"] .fc-range-lo', 500);
    await waitReq(page, urls, (u) => P(u).has("min") && !P(u).has("values"), "score min");
    await page.waitForTimeout(300);
    const scoreMin = lastRows(urls).get("min");
    const scoreCount = await page.textContent("#row-count");
    await page.click('#clear-filters');
    await page.waitForTimeout(300);
    await page.click('.filter-card[data-col="big"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="big"] .fc-range-lo', { timeout: 10000 });
    await setRange(page, '.filter-card[data-col="big"] .fc-range-lo', 500);
    await waitReq(page, urls, (u) => P(u).getAll("min").some((m) => m.startsWith("big:")) && !P(u).has("values"), "big min");
    await page.waitForTimeout(300);
    const bigMin = lastRows(urls).get("min");
    const bigCount = await page.textContent("#row-count");
    await page.click('#clear-filters');
    await page.waitForTimeout(300);
    await page.click('.filter-card[data-col="filed"] .fc-head');
    const minSel = '.filter-card[data-col="filed"] .fc-min';
    await page.waitForSelector(minSel, { timeout: 10000 });
    const sent = urls.length;
    const typed = {};
    for (const [sel, text] of [[minSel, "2025-02-30"], [minSel, "2025-03-01T12:00:00"], ['.filter-card[data-col="score"] .fc-min', "0x10"]]) {
      await page.fill(sel, text);
      await page.press(sel, "Tab");
      await page.waitForTimeout(400);
      typed[text] = await page.$eval(sel, (el) => el.getAttribute("aria-invalid"));
    }
    const sentAfterInvalid = rowsReqs(urls.slice(sent)).length;
    await page.selectOption('#table-pager select', "1000");
    await page.waitForTimeout(300);
    await page.click("#show-first");
    await page.fill("#show-first-n", "2500");
    await page.press("#show-first-n", "Tab");
    const pages = [];
    for (let i = 0; i < 3; i++) {
      await page.waitForTimeout(400);
      const q = lastRows(urls);
      pages.push({ offset: q.get("offset"), limit: q.get("limit"), span: await page.textContent("#table-pager .v-muted"),
        next: await page.$eval("#table-next", (b) => b.disabled) });
      if (i < 2) await page.click("#table-next");
    }
    console.log(JSON.stringify({ scoreMin, scoreCount, bigMin, bigCount, typed, sentAfterInvalid, pages, bad, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_range_bounds_keep_fractions_reject_bad_text_and_first_n_pages(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("people", [dict(id=i, score=(i % 5) / 4, big=1_200_000 + i % 5, filed=date(2025, 3, 1 + i % 28)) for i in range(3000)],
                            key="id")
        with ShellServer(rt) as srv:
            res = _run_pw(_BOUNDS_AND_FIRST_N_JS, {"url": srv.url.rstrip("/") + "/"})
    assert res["pageErrors"] == [] and res["bad"] == [], res
    # A 0..1 score keeps a fractional bound even though its minimum is a whole number.
    assert res["scoreMin"] == "score:0.5" and res["scoreCount"].split(" of ")[0].replace(",", "") == "1800", res
    # A narrow range of large values keeps its midpoint instead of rounding back to the minimum.
    assert res["bigMin"] == "big:1200002" and res["bigCount"].split(" of ")[0].replace(",", "") == "1800", res
    # Text the server would reject is marked and never sent.
    # A time on a DATE column is rejected by the server's date parser, so it is marked too.
    assert res["typed"] == {"2025-02-30": "true", "2025-03-01T12:00:00": "true", "0x10": "true"} and res["sentAfterInvalid"] == 0, res
    # First 2,500 pages 1,000 at a time with a shorter last page, past the server's 2,000-row page.
    assert [(p["offset"], p["limit"]) for p in res["pages"]] == [("0", "1000"), ("1000", "1000"), ("2000", "500")], res
    assert res["pages"][-1]["span"].strip() == "2001–2500 of 2500" and res["pages"][-1]["next"] is True, res


_STALE_SEARCH_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    // The first search answers slowly, so the next keystroke's filter is set while it is still in flight.
    await page.route("**/api/tables/people/rows*", async (route) => {
      const p = new URL(route.request().url()).searchParams;
      if (p.get("q") === "a" && !p.has("values")) await new Promise((r) => setTimeout(r, 1500));
      return route.fallback();
    });
    await page.click("#filter-toggle");
    await page.waitForSelector("#filter-search", { timeout: 5000 });
    await page.evaluate(() => {
      window.__unmounted = 0;
      new MutationObserver(() => { if (!document.querySelector("#table-view")) window.__unmounted++; })
        .observe(document.body, { childList: true, subtree: true });
    });
    await page.click("#filter-search");
    await page.keyboard.type("a");
    await page.waitForTimeout(500);
    await page.keyboard.type("b");
    await page.waitForTimeout(2500);
    const out = await page.evaluate(() => ({ unmounted: window.__unmounted, focus: document.activeElement?.id || null,
      value: document.querySelector("#filter-search")?.value ?? null, mounted: Boolean(document.querySelector("#table-view")) }));
    out.lastQ = lastRows(urls).get("q");
    console.log(JSON.stringify({ out, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_stale_rows_answer_keeps_the_view_and_search_focus(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_STALE_SEARCH_JS, {"url": srv.url.rstrip("/") + "/"})
    assert res["pageErrors"] == []
    assert res["out"] == {"unmounted": 0, "focus": "filter-search", "value": "ab", "mounted": True, "lastQ": "ab"}, res


_SLIDER_DRAG_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    await page.click("#filter-toggle");
    await page.click('.filter-card[data-col="amount"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="amount"] .fc-range-lo', { timeout: 10000 });
    // Both thumbs at the right end: the low thumb must still be the one a drag picks up.
    await page.fill('.filter-card[data-col="amount"] .fc-min', "70");
    await page.press('.filter-card[data-col="amount"] .fc-min', "Tab");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("min").includes("amount:70"), "min=amount:70");
    await page.waitForTimeout(300);
    const box = await page.$eval('.filter-card[data-col="amount"] .fc-range', (el) => { const r = el.getBoundingClientRect(); return { x: r.right - 7, y: r.top + r.height / 2, left: r.left }; });
    await page.mouse.move(box.x, box.y);
    await page.mouse.down();
    await page.mouse.move(box.left + (box.x - box.left) * 0.5, box.y, { steps: 12 });
    await page.mouse.up();
    await page.waitForTimeout(600);
    const afterLow = { min: lastRows(urls).getAll("min"), max: lastRows(urls).getAll("max") };
    // The high thumb, still at the right end, drags too.
    await page.mouse.move(box.x, box.y);
    await page.mouse.down();
    await page.mouse.move(box.x - 40, box.y, { steps: 8 });
    await page.mouse.up();
    await page.waitForTimeout(600);
    const afterHigh = { min: lastRows(urls).getAll("min"), max: lastRows(urls).getAll("max") };
    console.log(JSON.stringify({ afterLow, afterHigh, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_overlapped_range_thumbs_drag_with_the_mouse(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_SLIDER_DRAG_JS, {"url": srv.url.rstrip("/") + "/", "mock": True})
    assert res["pageErrors"] == []
    low = res["afterLow"]
    assert len(low["min"]) == 1 and 30 <= float(low["min"][0].split(":")[1]) <= 50 and low["max"] == [], res
    high = res["afterHigh"]
    assert high["min"] == low["min"] and len(high["max"]) == 1 and float(high["max"][0].split(":")[1]) < 70, res


_SEARCH_TIMER_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors } = await setup(browser, { width: 1440, height: 900 });
    const placesQ = [];
    page.on("request", (r) => { if (r.url().includes("/api/tables/places/rows") && new URL(r.url()).searchParams.has("q")) placesQ.push(r.url()); });
    await page.click("#filter-toggle");
    await page.waitForSelector("#filter-search", { timeout: 5000 });
    // Switch tables inside the search debounce: the typed text belongs to the old table.
    const immediate = await page.evaluate(async () => {
      const input = document.querySelector("#filter-search");
      input.value = "zz";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      window.marquis.openPanes([{ kind: "table", table: "places", as: "table" }]);
      for (let i = 0; i < 100 && document.querySelector("#table-view")?.dataset.table !== "places"; i++) await new Promise((r) => setTimeout(r, 10));
      // A new pane's rail starts closed; a closed rail shows no search text.
      return document.querySelector("#filter-search")?.value ?? "";
    });
    await page.waitForTimeout(700);
    await page.click("#filter-toggle");
    await page.waitForSelector(".filter-pane:not([hidden]) #filter-search", { timeout: 5000 });
    const later = await page.$eval("#filter-search", (el) => el.value);
    console.log(JSON.stringify({ immediate, later, placesQ, chips: await page.$$eval("#active-filters .active-filter", (els) => els.length), pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_table_switch_drops_a_pending_search(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        rt.bucket.add_table("places", [{"id": 1, "place": "Lyon"}, {"id": 2, "place": "Oslo"}], key="id")
        with ShellServer(rt) as srv:
            res = _run_pw(_SEARCH_TIMER_JS, {"url": srv.url.rstrip("/") + "/"})
    assert res["pageErrors"] == []
    assert res["immediate"] == "" and res["later"] == "" and res["placesQ"] == [] and res["chips"] == 0, res


_ZONED_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const pageErrors = [], urls = [], bad = [];
    page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
    page.on("request", (r) => { if (r.url().includes("/api/tables/events/rows")) urls.push(r.url()); });
    page.on("response", (r) => { if (r.status() >= 400) bad.push(r.status()); });
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "events", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 4, null, { timeout: 15000 });
    await page.click("#filter-toggle");
    const card = '.filter-card[data-col="at"]';
    await page.click(`${card} .fc-head`);
    await page.waitForSelector(`${card} .fc-range-lo`, { timeout: 10000 });
    const placeholder = await page.$eval(`${card} .fc-min`, (el) => el.placeholder);
    await setRange(page, `${card} .fc-range-lo`, 250);
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).has("min"), "min=at");
    await page.waitForTimeout(300);
    await page.fill(`${card} .fc-max`, "2025-01-03");
    await page.press(`${card} .fc-max`, "Tab");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).has("max"), "max=at");
    await page.waitForTimeout(400);
    const sent = urls.length;
    const typed = {};
    for (const text of ["2025-03-01T24:00:00", "2025-03-01T12:00:00z"]) {
      await page.fill(`${card} .fc-min`, text);
      await page.press(`${card} .fc-min`, "Tab");
      await page.waitForTimeout(300);
      typed[text] = await page.$eval(`${card} .fc-min`, (el) => el.getAttribute("aria-invalid"));
    }
    console.log(JSON.stringify({ placeholder, min: lastRows(urls).get("min"), max: lastRows(urls).get("max"),
      count: await page.textContent("#row-count"), typed, sentAfterInvalid: rowsReqs(urls.slice(sent)).length, bad, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_backend
def test_zoned_timestamp_bounds_keep_utc_and_reject_python_invalid_text(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("events", [{"id": i, "at": datetime(2025, 1, 1 + i, 9 + i * 3, tzinfo=timezone.utc)} for i in range(4)], key="id")
        with ShellServer(rt) as srv:
            res = _run_pw(_ZONED_JS, {"url": srv.url.rstrip("/") + "/"})
    assert res["pageErrors"] == [] and res["bad"] == [], res
    assert res["placeholder"] == "2025-01-01T09:00:00+00:00", res
    # A quarter of 2025-01-01T09:00Z .. 2025-01-04T18:00Z, sent with its zone.
    assert res["min"] == "at:2025-01-02T05:15:00Z", res
    # A date-only Max on a zoned column covers that whole UTC day: rows on Jan 2 (12:00) and Jan 3 (15:00).
    assert res["max"] == "at:2025-01-03T23:59:59.999999Z" and res["count"].strip() == "2 of 4 rows", res
    assert res["typed"] == {"2025-03-01T24:00:00": "true", "2025-03-01T12:00:00z": "true"} and res["sentAfterInvalid"] == 0, res


_BOUND_SYNC_JS = _PRELUDE + r"""
(async () => {
  const browser = await launch();
  try {
    const { page, pageErrors, urls } = await setup(browser, { width: 1440, height: 900 });
    const errors = [];
    // The server rejects any amount Max of 33, standing in for a bound the client cannot know is bad.
    await page.route("**/api/tables/people/rows*", async (route) => {
      const p = new URL(route.request().url()).searchParams;
      if (p.getAll("max").includes("amount:33")) return route.fulfill({ status: 400, json: { error: "Invalid range bound '33'" } });
      return route.fallback();
    });
    await page.click("#filter-toggle");
    const card = '.filter-card[data-col="amount"]';
    await page.click(`${card} .fc-head`);
    await page.waitForSelector(`${card} .fc-range-lo`, { timeout: 10000 });
    const out = { tablist: await page.$$eval('.table-rail [role="tablist"] > *', (els) => els.map((e) => e.id))};
    // Invalid text is marked, then replaced by the bound once the view redraws.
    await page.fill(`${card} .fc-min`, "abc");
    await page.press(`${card} .fc-min`, "Tab");
    out.invalid = await page.$eval(`${card} .fc-min`, (el) => [el.value, el.getAttribute("aria-invalid")]);
    await page.fill(`${card} .fc-max`, "40");
    await page.press(`${card} .fc-max`, "Tab");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("max").includes("amount:40"), "max=40");
    await page.waitForTimeout(300);
    out.afterRedraw = await page.$eval(`${card} .fc-min`, (el) => [el.value, el.getAttribute("aria-invalid")]);
    // Releasing the low thumb at its end drops the bound, and the input shows no bound.
    await page.fill(`${card} .fc-min`, "20");
    await page.press(`${card} .fc-min`, "Tab");
    await waitReq(page, urls, (u) => !P(u).has("values") && P(u).getAll("min").includes("amount:20"), "min=20");
    await page.waitForTimeout(300);
    await setRange(page, `${card} .fc-range-lo`, 0);
    await page.waitForTimeout(500);
    out.atEnd = { input: await page.$eval(`${card} .fc-min`, (el) => el.value), min: lastRows(urls).getAll("min") };
    await page.click("#clear-filters");
    await page.waitForFunction(() => !document.querySelector("#active-filters"), null, { timeout: 5000 });
    out.cleared = await page.$$eval(`${card} :is(.fc-min, .fc-max)`, (els) => els.map((e) => e.value));
    // A bound the server rejects goes back to the last filters that loaded; the table keeps working.
    await page.fill(`${card} .fc-max`, "33");
    await page.press(`${card} .fc-max`, "Tab");
    // The shell shows the server's message as a notice or an alert in the pane.
    await page.waitForFunction(() => [...document.querySelectorAll("#shell-notices, [role=alert]")].some((e) => e.textContent.includes("Invalid range bound")), null, { timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(500);
    out.rejected = { error: await page.evaluate(() => [...document.querySelectorAll("#shell-notices, [role=alert]")].map((e) => e.textContent).join(" ").match(/Invalid range bound '[^']*'/)?.[0] ?? null),
      rows: await page.$$eval("#records-table .tt-row", (r) => r.length), input: await page.$eval(`${card} .fc-max`, (el) => el.value),
      chips: await page.$$eval("#active-filters .active-filter", (els) => els.length) };
    await page.click('.filter-card[data-col="city"] .fc-head');
    await page.waitForSelector('.filter-card[data-col="city"] .fc-value[data-value="Denver"]', { timeout: 10000 });
    await page.check('.filter-card[data-col="city"] .fc-value[data-value="Denver"]');
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 2, null, { timeout: 5000 });
    out.next = { filter: lastRows(urls).getAll("filter"), max: lastRows(urls).getAll("max") };
    console.log(JSON.stringify({ out, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_bound_inputs_follow_the_filter_state_and_a_rejected_bound_reverts(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _fixture(rt)
        with ShellServer(rt) as srv:
            res = _run_pw(_BOUND_SYNC_JS, {"url": srv.url.rstrip("/") + "/", "mock": True})
    assert res["pageErrors"] == [], res
    out = res["out"]
    assert out["tablist"] == ["rail-tab-filter", "rail-tab-record"], out
    assert out["invalid"] == ["abc", "true"], out
    assert out["afterRedraw"] == ["", None], out
    assert out["atEnd"] == {"input": "", "min": []}, out
    assert out["cleared"] == ["", ""], out
    rej = out["rejected"]
    assert rej["error"] == "Invalid range bound '33'" and rej["rows"] == 7 and rej["input"] == "" and rej["chips"] == 0, out
    assert out["next"] == {"filter": ["city:Denver"], "max": []}, out
