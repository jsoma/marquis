from pathlib import Path

import httpx
import pytest

from fixtures_corpus import _build_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw


def test_search_return_preserves_selected_passage_and_query(tmp_path: Path) -> None:
    pdf = tmp_path / "contracts.pdf"
    pdf.write_bytes(_build_pdf([
        {"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", text, (0, 0, 0))]}
        for text in ("Harbor cleanup original agreement for municipal works", "Harbor cleanup amendment increases price")
    ]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN});
  try {
    const p = await browser.newPage();
    p.setDefaultTimeout(5000);
    await p.goto(JSON.parse(process.env.PW_CFG).url);
    await p.waitForFunction(() => window.__ready === true);
    await p.evaluate(() => window.marquis.openPanes([{kind: "search"}]));
    await p.waitForFunction(() => document.querySelectorAll("#search-file option").length >= 2);
    await p.fill("#search-q", "harbor");
    await p.selectOption("#search-kind", "pages");
    await p.selectOption("#search-file", "contracts.pdf");
    await p.press("#search-q", "Enter");
    const rows = p.locator("#search-results .tt-row");
    await rows.nth(1).click();
    await p.waitForFunction(() => document.querySelector("#search-results").current === "1");
    const snapshot = () => p.evaluate(() => ({
      query: document.querySelector("#search-q").value,
      kind: document.querySelector("#search-kind").value,
      file: document.querySelector("#search-file").value,
      selected: document.querySelector("#search-results").current,
      hits: document.querySelectorAll("#search-results .tt-row").length,
      src: document.querySelector("#search-viewer").src,
    }));
    const page = await rows.nth(1).locator(".tabulator-cell").nth(1).textContent();
    // The viewer resolves highlights for just the selected hit asynchronously.
    const waitForPage = () => p.waitForFunction(n =>
      document.querySelector("#search-viewer")?.src?.includes("?page=" + n + "&"), page.slice(2));
    await waitForPage();
    const before = await snapshot();
    const status = p.locator('#search-view [role="status"]').first();
    await p.click("#search-open-browse-btn");
    await p.waitForFunction(pg =>
      window.marquis.workspace().panes.some(pane => pane.kind === "source") &&
      (document.querySelector(".source-note")?.textContent || "").includes(pg), page);
    await p.press("#global-search-input", "Enter");
    await waitForPage();
    const after = await snapshot();
    await p.fill("#search-q", "absentword");
    await p.press("#search-q", "Enter");
    await p.waitForFunction(() => document.querySelector("#search-view [role=status]").textContent.includes("absentword"));
    console.log(JSON.stringify({before, after, page, empty: await status.innerText()}));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})
    assert result["before"]["hits"] == 2
    assert result["before"]["selected"] == "1"
    assert f'?page={result["page"].removeprefix("p.")}&' in result["before"]["src"]
    assert "0 matches" in result["empty"]
    assert result["after"] == result["before"]


def test_search_pages_55_matches_and_displays_all(tmp_path: Path) -> None:
    pdf = tmp_path / "long_harbor_ledger.pdf"
    pdf.write_bytes(_build_pdf([
        {"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", f"Harbor ledger entry on page {i}", (0, 0, 0))]}
        for i in range(1, 56)
    ]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        with httpx.Client(base_url=srv.url, timeout=15.0) as client:
            first = client.get("/api/search", params={"q": "harbor", "limit": 50}).json()
            assert first["has_more"] and len(first["hits"]) == 50
            all_hits = first["hits"] + client.get("/api/search?q=harbor&offset=50").json()["hits"]
            assert len(all_hits) == 55
            limited_hits = client.get("/api/search", params={"q": "harbor", "limit": 5}).json()["hits"]
            assert len(limited_hits) == 5

        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"]});
  try {
    const p = await browser.newPage({viewport: {width: 1440, height: 900}});
    p.setDefaultTimeout(10000);
    await p.goto(JSON.parse(process.env.PW_CFG).url, {waitUntil: "domcontentloaded"});
    await p.waitForFunction(() => window.__ready === true);
    await p.evaluate(() => window.marquis.openPanes([{kind: "search"}]));
    await p.waitForSelector("#search-q");
    await p.fill("#search-q", "harbor");
    await p.press("#search-q", "Enter");
    await p.waitForFunction(() => document.querySelector("#search-results")?.shownCount === 55 && document.querySelectorAll("#search-results .tt-row").length > 0);
    const snap = await p.evaluate(() => ({
      hits: document.querySelector("#search-results").shownCount,
      status: (document.querySelector('#search-view [role="status"]')?.textContent || "").trim(),
    }));
    console.log(JSON.stringify(snap));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})

    assert result["hits"] == 55
    assert "55 matches" in result["status"]
    assert "limit reached" not in result["status"].lower()



def test_search_file_filter_shows_each_new_choice(tmp_path: Path) -> None:
    # Three files; choosing B, then C, then A must show that file in the dropdown and send it with the search.
    names = ["a_report.pdf", "b_report.pdf", "c_report.pdf"]
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        paths = []
        for name in names:
            pdf = tmp_path / name
            pdf.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", f"Harbor notes in {name}", (0, 0, 0))]}]))
            paths.append(pdf)
        rt.upload_files(paths)
        wait_for_text_reading(rt)
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN});
  try {
    const p = await browser.newPage();
    p.setDefaultTimeout(5000);
    const sent = [];
    p.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.startsWith("/api/search")) sent.push(u.searchParams.get("file") || ""); });
    await p.goto(JSON.parse(process.env.PW_CFG).url);
    await p.waitForFunction(() => window.__ready === true);
    await p.evaluate(() => window.marquis.openPanes([{kind: "search"}]));
    await p.waitForFunction(() => document.querySelectorAll("#search-file option").length >= 4);
    await p.fill("#search-q", "harbor");
    const steps = [];
    for (const name of ["b_report.pdf", "c_report.pdf", "a_report.pdf"]) {
      const before = sent.length;
      await p.selectOption("#search-file", name);
      await p.press("#search-q", "Enter");
      await p.waitForTimeout(400);
      steps.push({ shown: await p.$eval("#search-file", (s) => s.value), sent: sent.slice(before).pop() ?? null });
    }
    console.log(JSON.stringify({ steps }));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})
    assert result["steps"] == [
        {"shown": "b_report.pdf", "sent": "b_report.pdf"},
        {"shown": "c_report.pdf", "sent": "c_report.pdf"},
        {"shown": "a_report.pdf", "sent": "a_report.pdf"},
    ], result


def test_search_highlights_only_the_matched_words(tmp_path: Path) -> None:
    # A default search spans page text and transcripts, so hits come back without word boxes; the viewer must still
    # box only the matched word, not every line of the page.
    pdf = tmp_path / "permits.pdf"
    pdf.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [
        (60, 720, 12, "F1", "Harbor cleanup agreement for the waterfront", (0, 0, 0)),
        (60, 690, 12, "F1", "Municipal works budget and schedule", (0, 0, 0)),
        (60, 660, 12, "F1", "Signed by the city engineer on Tuesday", (0, 0, 0)),
    ]}]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        # A transcripts relation makes the default search span both relations, as on a project with recordings.
        rt.upsert_table("transcripts", [{"file": "meeting.mp4", "segment": 0, "t0": 0.0, "t1": 5.0,
                                         "text": "roll call and minutes", "method": "asr"}], key=["file", "segment"])
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN});
  try {
    const p = await browser.newPage();
    p.setDefaultTimeout(8000);
    await p.goto(JSON.parse(process.env.PW_CFG).url);
    await p.waitForFunction(() => window.__ready === true);
    await p.evaluate(() => window.marquis.openPanes([{kind: "search"}]));
    await p.waitForSelector("#search-q");
    await p.fill("#search-q", "harbor");
    await p.press("#search-q", "Enter");
    await p.waitForFunction(() => document.querySelectorAll("#search-results .tt-row").length > 0);
    await p.locator("#search-results .tt-row").first().click();
    await p.waitForFunction(() => document.querySelectorAll("#search-viewer .laceleaf-page-box").length > 0);
    await p.waitForTimeout(600);
    const boxes = await p.evaluate(() => (document.querySelector("#search-viewer").highlights || []).map((b) => [b.x0, b.y0, b.x1, b.y1]));
    console.log(JSON.stringify({ boxes, drawn: await p.locator("#search-viewer .laceleaf-page-box").count() }));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})
    # One box, around "Harbor" on the first line only.
    assert result["drawn"] == 1, result
    (x0, y0, x1, y1), = result["boxes"]
    assert x1 - x0 < 0.15 and y1 - y0 < 0.05, result


@pytest.mark.parametrize("hold", ["/laceleaf/page-text/", "/api/search?"])
def test_search_late_response_does_not_overwrite_a_newer_query(tmp_path: Path, hold: str) -> None:
    # "harbor" then "municipal" select the same passage on the same page; the late page words for "harbor" must not
    # put its box back once "municipal" is showing.
    pdf = tmp_path / "permits.pdf"
    pdf.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [
        (60, 720, 12, "F1", "Harbor cleanup agreement for the waterfront", (0, 0, 0)),
        (60, 690, 12, "F1", "Municipal works budget and schedule", (0, 0, 0)),
    ]}]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        rt.upsert_table("transcripts", [{"file": "meeting.mp4", "segment": 0, "t0": 0.0, "t1": 5.0,
                                         "text": "roll call and minutes", "method": "asr"}], key=["file", "segment"])
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN});
  try {
    const p = await browser.newPage();
    p.setDefaultTimeout(8000);
    await p.goto(JSON.parse(process.env.PW_CFG).url);
    await p.waitForFunction(() => window.__ready === true);
    await p.evaluate(() => window.marquis.openPanes([{kind: "search"}]));
    await p.waitForSelector("#search-q");
    // Delay either the query itself or its subsequent word lookup.
    await p.evaluate((hold) => {
      const real = window.fetch;
      window.fetch = async (...args) => {
        const r = await real(...args);
        if (String(args[0]).startsWith(hold) && !window.releaseFirst) await new Promise((res) => { window.releaseFirst = res; });
        return r;
      };
    }, JSON.parse(process.env.PW_CFG).hold);
    for (const q of ["harbor", "municipal"]) {
      await p.fill("#search-q", q);
      await p.press("#search-q", "Enter");
      if (q === "harbor") await p.waitForFunction(() => !!window.releaseFirst);
    }
    await p.waitForFunction(() => document.querySelector("#search-viewer").highlights?.length);
    const y = () => p.evaluate(() => document.querySelector("#search-viewer").highlights[0].y0);
    const before = await y();
    await p.evaluate(() => window.releaseFirst());
    await p.waitForTimeout(500);
    const query = await p.locator("#search-q").boundingBox();
    const filters = await p.locator("#search-kind").boundingBox();
    console.log(JSON.stringify({ before, after: await y(), q: await p.inputValue("#search-q"), query, filters }));
  } finally { await browser.close(); }
})();
""", {"url": srv.url, "hold": hold})
    # The Municipal line sits below the Harbor line; its box must stay after the late response lands.
    assert result["before"] > 0.1, result
    assert result["after"] == result["before"], result
    assert result["q"] == "municipal", result
    assert result["query"]["width"] > 250 and result["query"]["y"] < result["filters"]["y"], result


def test_search_results_sticky_header_and_wrapping_snippets(tmp_path: Path) -> None:
    # Multi-line snippets wrap naturally with no horizontal clipping, and scrolling results keeps the header pinned.
    pdf = tmp_path / "audit_2023_final_report.pdf"
    pdf.write_bytes(_build_pdf([
        {
            "width": 612,
            "height": 792,
            "text_ops": [(60, 730, 12, "F2", f"Page {k} harbor budget memo", (0, 0, 0))]
            + [(60, 700 - 14 * q, 10, "F1", f"The harbor commission discussed the paving contract line {q} of page {k} at length.", (0, 0, 0)) for q in range(6)],
        }
        for k in range(30)
    ]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"]});
  try {
    const p = await browser.newPage({viewport: {width: 1440, height: 900}});
    const pageErrors = [];
    p.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
    p.setDefaultTimeout(10000);
    await p.goto(JSON.parse(process.env.PW_CFG).url);
    await p.waitForFunction(() => window.__ready === true);
    await p.fill("#global-search-input", "harbor");
    await p.press("#global-search-input", "Enter");
    await p.waitForFunction(() => document.querySelector("#search-results")?.shownCount === 30 && document.querySelectorAll("#search-results .tt-row").length > 0);
    await p.waitForTimeout(300);
    const before = await p.evaluate(() => {
      const t = document.querySelector("#search-results");
      const s = t.querySelector(".tabulator-tableholder");
      const h = t.querySelector(".tabulator-header").getBoundingClientRect();
      const b = t.getBoundingClientRect();
      const row = t.querySelector(".tt-row");
      const snip = row.querySelector('.tabulator-cell[tabulator-field="snippet"]');
      const clamp = snip.querySelector(".cell-clamp");
      return {
        rows: t.shownCount,
        holderScrollW: s.scrollWidth,
        holderClientW: s.clientWidth,
        holderScrollH: s.scrollHeight,
        holderClientH: s.clientHeight,
        headRel: Math.round(h.top - b.top),
        headH: Math.round(h.height),
        rowH: Math.round(row.getBoundingClientRect().height),
        snipRightDelta: Math.round(snip.getBoundingClientRect().right - b.right),
        clampScrollH: clamp.scrollHeight,
        clampClientH: clamp.clientHeight,
      };
    });
    const after = await p.evaluate(() => {
      const t = document.querySelector("#search-results");
      const s = t.querySelector(".tabulator-tableholder");
      s.scrollTop = 300;
      const h = t.querySelector(".tabulator-header").getBoundingClientRect();
      const b = t.getBoundingClientRect();
      return { scrollTop: Math.round(s.scrollTop), headRel: Math.round(h.top - b.top) };
    });
    console.log(JSON.stringify({ pageErrors, before, after }));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})
    assert result["pageErrors"] == [], result
    b = result["before"]
    assert b["rows"] == 30, b
    assert b["holderScrollW"] <= b["holderClientW"] + 1, b
    assert b["snipRightDelta"] <= 1, b
    assert b["clampScrollH"] <= b["clampClientH"] + 2, b
    assert b["rowH"] >= 60, b
    assert abs(b["headRel"]) <= 2, b
    assert b["holderScrollH"] > b["holderClientH"] + 200, b
    assert result["after"]["scrollTop"] >= 250, result["after"]
    assert abs(result["after"]["headRel"]) <= 2, result["after"]


def test_search_keyboard_navigation_scrolls_inside_pane_bounds(tmp_path: Path) -> None:
    # ArrowDown through 35 search hits keeps the selected row scrolled inside both the tableholder and the pane bounds
    # in a full 1440x900 viewport and in a short 420px pane.
    pdf = tmp_path / "harbor_minutes_archive.pdf"
    pdf.write_bytes(_build_pdf([
        {
            "width": 612,
            "height": 792,
            "text_ops": [
                (60, 730, 12, "F2", f"Page {k + 1} harbor hearing notes", (0, 0, 0)),
                (60, 708, 10, "F1", f"The harbor authority reviewed docking schedule item {k + 1}.", (0, 0, 0)),
            ],
        }
        for k in range(35)
    ]))
    with ShellRuntime(tmp_path / "project") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        result = _run_pw(r"""
const {chromium} = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
async function runCase(browser, viewport, steps) {
  const p = await browser.newPage({viewport});
  const pageErrors = [];
  p.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  p.setDefaultTimeout(10000);
  try {
    await p.goto(cfg.url);
    await p.waitForFunction(() => window.__ready === true);
    await p.fill("#global-search-input", "harbor");
    await p.press("#global-search-input", "Enter");
    await p.waitForFunction(() => document.querySelector("#search-results")?.shownCount === 35 && document.querySelectorAll("#search-results .tt-row").length > 0);
    await p.waitForTimeout(250);
    await p.locator("#search-results .tt-row").first().click();
    await p.waitForFunction(() => document.querySelector("#search-results")?.current === "0");
    for (let i = 1; i <= steps; i++) {
      await p.keyboard.press("ArrowDown");
      await p.waitForFunction((want) => document.querySelector("#search-results")?.current === want, String(i));
    }
    await p.waitForTimeout(200);
    const snap = await p.evaluate(() => {
      const t = document.querySelector("#search-results");
      const holder = t.querySelector(".tabulator-tableholder");
      const header = t.querySelector(".tabulator-header");
      const pane = t.closest(".pane-body");
      const active = t.querySelector('.tt-row[aria-current="true"]');
      const resultsCol = document.querySelector("#search-view > .v-split > :first-child");
      const previewCard = document.querySelector("#search-view > .v-split > :last-child");
      const hr = holder.getBoundingClientRect();
      const hdr = header.getBoundingClientRect();
      const tr = t.getBoundingClientRect();
      const pr = pane.getBoundingClientRect();
      const rcr = resultsCol.getBoundingClientRect();
      const pcr = previewCard.getBoundingClientRect();
      const ar = active ? active.getBoundingClientRect() : null;
      return {
        current: t.current,
        activeKey: active?.dataset.key ?? null,
        activeSelected: active?.getAttribute("aria-selected") === "true",
        scrollTop: Math.round(holder.scrollTop),
        holderScrollW: holder.scrollWidth,
        holderClientW: holder.clientWidth,
        headRel: Math.round(hdr.top - tr.top),
        headH: Math.round(hdr.height),
        tableH: Math.round(tr.height),
        resultsColBottom: Math.round(rcr.bottom),
        resultsBottom: Math.round(tr.bottom),
        previewTop: Math.round(pcr.top),
        activeTop: ar ? Math.round(ar.top) : null,
        activeBottom: ar ? Math.round(ar.bottom) : null,
        holderTop: Math.round(hr.top),
        holderBottom: Math.round(hr.bottom),
        paneTop: Math.round(pr.top),
        paneBottom: Math.round(pr.bottom),
        innerHeight: window.innerHeight,
        activeInHolder: Boolean(ar && ar.top >= hr.top - 1 && ar.bottom <= hr.bottom + 1),
        activeInPane: Boolean(ar && ar.top >= pr.top - 1 && ar.bottom <= pr.bottom + 1),
        activeInViewport: Boolean(ar && ar.top >= 0 && ar.bottom <= window.innerHeight + 1),
        holderInPane: hr.bottom <= pr.bottom + 2,
      };
    });
    return { pageErrors, snap };
  } finally {
    await p.close();
  }
}
(async () => {
  const browser = await chromium.launch({executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"]});
  try {
    const full = await runCase(browser, {width: 1440, height: 900}, 18);
    const shortPane = await runCase(browser, {width: 1440, height: 420}, 18);
    const stacked1280 = await runCase(browser, {width: 1280, height: 600}, 18);
    const stacked900 = await runCase(browser, {width: 900, height: 500}, 18);
    console.log(JSON.stringify({ full, shortPane, stacked1280, stacked900 }));
  } finally { await browser.close(); }
})();
""", {"url": srv.url})
    for label in ("full", "shortPane", "stacked1280", "stacked900"):
        case = result[label]
        assert case["pageErrors"] == [], (label, case)
        s = case["snap"]
        assert s["current"] == "18" and s["activeKey"] == "18" and s["activeSelected"] is True, (label, s)
        assert s["scrollTop"] > 0, (label, s)
        assert s["holderScrollW"] <= s["holderClientW"] + 1, (label, s)
        assert abs(s["headRel"]) <= 2 and s["headH"] >= 20, (label, s)
        assert s["activeInHolder"] is True, (label, s)
        if label in ("full", "shortPane"):
            assert s["activeInPane"] is True, (label, s)
            assert s["activeInViewport"] is True, (label, s)
            assert s["holderInPane"] is True, (label, s)
        else:
            assert s["tableH"] >= 179, (label, s)
            assert s["previewTop"] >= s["resultsColBottom"] - 1, (label, s)
            assert s["previewTop"] >= s["resultsBottom"] - 1, (label, s)
