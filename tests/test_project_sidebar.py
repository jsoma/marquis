"""Chromium behavioral tests for shell-owned Add sources, top-bar Search, and bookmarking an extracted layer."""
from __future__ import annotations

from pathlib import Path

import pytest

from fixtures_corpus import _build_pdf
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _install_child_sitecustomize, _run_pw


def _make_pdf(dest: Path, lines: list[str]) -> Path:
    ops = [(60, 720 - 24 * i, 12, "F1", line, (0, 0, 0)) for i, line in enumerate(lines)]
    dest.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": ops}]))
    return dest


def _make_harbor_pdf(dest: Path) -> Path:
    return _make_pdf(dest, ["Harbor dredging invoice #401 for Acme Paving", "Total municipal harbor expenditure: $42,500"])


_HEADER = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

async function openPage(browser, errors) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on("console", (m) => { if (m.type() === "error") errors.consoleErrors.push(m.text()); });
  page.on("pageerror", (err) => errors.pageErrors.push(err?.message || String(err)));
  page.on("response", (res) => { if (res.status() >= 400) errors.badResponses.push({ status: res.status(), url: res.url() }); });
  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  return page;
}

async function waitForReadText(page, expectedFiles) {
  const deadline = Date.now() + 25000;
  while (Date.now() < deadline) {
    const ready = await page.evaluate(async (n) => {
      const st = await fetch("/api/state").then((r) => r.json());
      const jobs = st.jobs || [];
      if (jobs.some((j) => j.action === "read_text" && j.status === "running")) return false;
      if (!jobs.some((j) => j.action === "read_text" && j.status === "done")) return false;
      if (!st?.tables?.page_text) return false;
      const q = await fetch("/api/sql", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sql: "SELECT count(DISTINCT file) AS n FROM page_text" }),
      }).then((r) => r.json());
      return Number(q?.rows?.[0]?.n || 0) >= n;
    }, expectedFiles);
    if (ready) return;
    await page.waitForTimeout(100);
  }
  throw new Error(`waitForReadText(${expectedFiles}) timed out`);
}

function searchSnapshot() {
  return {
    q: document.querySelector("#search-q")?.value ?? "",
    file: document.querySelector("#search-file")?.value ?? "",
    clearFiltersHidden: Boolean(document.querySelector("#search-clear-filters")?.hidden),
    searchPanes: window.marquis.workspace().panes.filter((p) => p.kind === "search").length,
    files: Array.from(document.querySelectorAll("#search-results .tt-row"))
      .map((r) => r.querySelector(".tabulator-cell")?.textContent?.trim() || "")
      .sort(),
  };
}
"""


# ---------------------------------------------------------------------------
# 1. Shell Add sources, then top-bar Search
# ---------------------------------------------------------------------------

_UPLOAD_AND_SEARCH_JS = _HEADER + r"""
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openPage(browser, errors);
    const addBtnVisible = await page.isVisible("#shell-add-sources-btn");
    await page.setInputFiles("#shell-file-picker", [cfg.pdfPath, cfg.csvPath]);
    // The upload result is a transient toast in #shell-notices; read it before it auto-dismisses
    await page.waitForFunction(() => {
      const t = document.querySelector('#shell-notices .shell-notice[data-notice-key="upload"] .shell-notice-text')?.textContent || "";
      return t && !t.startsWith("Uploading");
    }, null, { timeout: 15000 });
    const uploadStatus = await page.textContent('#shell-notices .shell-notice[data-notice-key="upload"] .shell-notice-text');
    // A mixed upload (documents and a CSV) opens the files list; the CSV's table is named in the notice.
    await page.waitForFunction(() => window.marquis.workspace().panes.some((p) => p.kind === "table" && p.table === "files"),
      null, { timeout: 15000 });
    const panesAfterUpload = await page.evaluate(() => window.marquis.workspace().panes);
    await waitForReadText(page, 1);

    await page.fill("#global-search-input", "harbor");
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "harbor" &&
      document.querySelectorAll("#search-results .tt-row").length >= 1,
      null, { timeout: 15000 }
    );
    const afterSearch = await page.evaluate(() => ({
      spec: window.marquis.workspace().panes.find((p) => p.kind === "search") || null,
      hitCount: document.querySelectorAll("#search-results .tt-row").length,
      firstHit: document.querySelector("#search-results .tt-row")?.innerText?.trim() || "",
      globalSearchVisible: Boolean(document.querySelector("#global-search-form")?.offsetParent),
    }));
    console.log(JSON.stringify({ ok: true, addBtnVisible, uploadStatus: (uploadStatus || "").trim(), panesAfterUpload, afterSearch, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_add_sources_upload_and_top_bar_search(tmp_path: Path) -> None:
    pdf_path = _make_harbor_pdf(tmp_path / "harbor_memo.pdf")
    csv_path = tmp_path / "contracts.csv"
    csv_path.write_text("vendor,amount,city\nAcme Paving,42500,Boston\nHarbor Builders,18900,Portland\n", encoding="utf-8")

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_UPLOAD_AND_SEARCH_JS, {"url": srv.url, "pdfPath": str(pdf_path), "csvPath": str(csv_path)})

    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    assert out["addBtnVisible"] is True
    assert "contracts" in out["uploadStatus"]
    assert any(p["kind"] == "table" and p.get("table") == "files" for p in out["panesAfterUpload"])
    # Top-bar Search opens a search pane with the query and its results; the top bar stays available.
    assert out["afterSearch"]["spec"] == {"kind": "search", "q": "harbor"}
    assert out["afterSearch"]["hitCount"] >= 1
    assert "harbor" in out["afterSearch"]["firstHit"].lower()
    assert out["afterSearch"]["globalSearchVisible"] is True


# ---------------------------------------------------------------------------
# 2. PDF-only project: extract a layer, open it, bookmark and unbookmark it
# ---------------------------------------------------------------------------

_EXTRACT_STUB = (
    "from laceleaf_tools import register_extractor\n"
    "def _ext(system_prompt, user_content, **_):\n"
    "    text = str(user_content or '')\n"
    '    if "Acme Paving" in text:\n'
    '        return {"found": [\n'
    '            {"field": "vendor", "quote": "Acme Paving", "value": "Acme Paving", "page": 1},\n'
    '            {"field": "total", "quote": "$42,500", "value": 42500.0, "page": 1},\n'
    "        ]}\n"
    '    return {"found": [\n'
    '        {"field": "vendor", "quote": "Harbor Builders", "value": "Harbor Builders", "page": 1},\n'
    '        {"field": "total", "quote": "$18,900", "value": 18900.0, "page": 1},\n'
    "    ]}\n"
    'register_extractor("litellm", _ext)\n'
)

_EXTRACT_BOOKMARK_JS = _HEADER + r"""
const bookmarksApi = (page) => page.evaluate(async () => (await fetch("/api/bookmarks").then((r) => r.json())).bookmarks || []);
const bookmarkBtnState = (page) => page.evaluate(() => {
  const b = document.querySelector(".pane .pane-head .bookmark-btn");
  return {
    present: Boolean(b),
    pressed: b?.getAttribute("aria-pressed"),
    pinBtnPresent: Boolean(document.querySelector("#pin-my-work-btn")),
  };
});

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openPage(browser, errors);
    await page.setInputFiles("#shell-file-picker", [cfg.pdfA, cfg.pdfB]);
    await waitForReadText(page, 2);

    const extractRes = await page.evaluate(async () => {
      const r = await fetch("/api/actions/extract_fields", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: { table: "invoices", fields: { vendor: "VARCHAR", total: "DOUBLE" } } }),
      });
      return { ok: r.ok, status: r.status };
    });
    if (!extractRes.ok) throw new Error(`invoices extract failed: ${extractRes.status}`);
    await page.evaluate(async (name) => { for (let i = 0; i < 150; i++) { const s = await fetch("/api/state").then((r) => r.json()); if (s.tables?.[name]) return; await new Promise((r) => setTimeout(r, 150)); } throw new Error(`table never appeared: ${name}`); }, "invoices");
    const invoicesRole = await page.evaluate(async () => (await fetch("/api/state").then((r) => r.json()))?.tables?.invoices?.role || null);

    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "invoices", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "invoices" &&
      document.querySelectorAll("#records-table .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    const afterOpen = {
      rows: await page.$$eval("#records-table .tt-row", (els) => els.map((r) => r.innerText.trim())),
      bookmark: await bookmarkBtnState(page),
      bookmarks: await bookmarksApi(page),
    };

    await page.click(".pane .pane-head .bookmark-btn");
    await page.waitForFunction(() => document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed") === "true", null, { timeout: 15000 });
    const afterBookmark = { bookmark: await bookmarkBtnState(page), bookmarks: await bookmarksApi(page) };

    // The pane and the bookmark survive a reload.
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true &&
      document.querySelector("#table-view")?.dataset.table === "invoices" &&
      document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed") === "true", null, { timeout: 15000 });
    const afterReload = { bookmark: await bookmarkBtnState(page), bookmarks: await bookmarksApi(page) };

    await page.click(".pane .pane-head .bookmark-btn");
    await page.waitForFunction(() => document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed") === "false", null, { timeout: 15000 });
    const afterUnbookmark = {
      bookmark: await bookmarkBtnState(page),
      bookmarks: await bookmarksApi(page),
      tables: await page.evaluate(async () => Object.keys((await fetch("/api/state").then((r) => r.json())).tables)),
    };
    console.log(JSON.stringify({ ok: true, invoicesRole, afterOpen, afterBookmark, afterReload, afterUnbookmark, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_pdf_only_extract_open_and_bookmark_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_child_sitecustomize(monkeypatch, tmp_path, _EXTRACT_STUB)
    pdf_a = _make_harbor_pdf(tmp_path / "invoice_a.pdf")
    pdf_b = _make_pdf(tmp_path / "invoice_b.pdf", ["Harbor dredging invoice #402 for Harbor Builders",
                                                  "Total municipal harbor expenditure: $18,900"])

    with ShellRuntime(tmp_path / "pdf_only_proj", extract_model="test/stub") as rt, ShellServer(rt) as srv:
        out = _run_pw(_EXTRACT_BOOKMARK_JS, {"url": srv.url, "pdfA": str(pdf_a), "pdfB": str(pdf_b)})

    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    assert out["invoicesRole"] == "layer"
    joined_rows = " | ".join(out["afterOpen"]["rows"])
    assert "Acme Paving" in joined_rows and "Harbor Builders" in joined_rows
    assert out["afterOpen"]["bookmark"] == {"present": True, "pressed": "false", "pinBtnPresent": False}
    assert out["afterOpen"]["bookmarks"] == []
    assert out["afterBookmark"]["bookmark"] == {"present": True, "pressed": "true", "pinBtnPresent": False}
    assert [bm["name"] for bm in out["afterBookmark"]["bookmarks"]] == ["invoices"]
    assert [bm["name"] for bm in out["afterReload"]["bookmarks"]] == ["invoices"]
    assert out["afterUnbookmark"]["bookmark"] == {"present": True, "pressed": "false", "pinBtnPresent": False}
    assert out["afterUnbookmark"]["bookmarks"] == []
    assert "invoices" in out["afterUnbookmark"]["tables"]


# ---------------------------------------------------------------------------
# 3. Top-bar Search resets the search pane's filters
# ---------------------------------------------------------------------------

_SEARCH_RESET_JS = _HEADER + r"""
const narrowToA = async (page) => {
  await page.selectOption("#search-file", "a.pdf");
  await page.click('#search-form button[type="submit"]');
  await page.waitForFunction(() =>
    document.querySelector("#search-file")?.value === "a.pdf" &&
    document.querySelectorAll("#search-results .tt-row").length === 1,
    null, { timeout: 15000 }
  );
};
const topBar = async (page, q) => {
  await page.fill("#global-search-input", q);
  await page.press("#global-search-input", "Enter");
};

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openPage(browser, errors);
    await page.setInputFiles("#shell-file-picker", [cfg.pdfA, cfg.pdfB]);
    await waitForReadText(page, 2);
    const out = { ok: true };

    // 1. Top-bar "harbor" -> 2 hits (a.pdf, b.pdf)
    await topBar(page, "harbor");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "harbor" &&
      document.querySelectorAll("#search-results .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    out.step1 = await page.evaluate(searchSnapshot);

    // 2. Narrow to a.pdf -> 1 hit and Clear filters shows; clearing keeps the query and restores both hits
    await narrowToA(page);
    out.step2 = await page.evaluate(searchSnapshot);
    await page.click("#search-clear-filters");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "harbor" &&
      document.querySelector("#search-file")?.value === "" &&
      document.querySelector("#search-clear-filters")?.hidden === true &&
      document.querySelectorAll("#search-results .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    out.step2Cleared = await page.evaluate(searchSnapshot);

    // 3. Narrow again, then a new top-bar query reuses the search pane and resets its filters
    await narrowToA(page);
    await topBar(page, "invoice");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "invoice" &&
      document.querySelector("#search-file")?.value === "" &&
      document.querySelectorAll("#search-results .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    out.step3 = await page.evaluate(searchSnapshot);

    if (cfg.repeat) {
      // 4. Narrow, then submit the SAME query from the top bar -> filters reset and both hits return
      await narrowToA(page);
      await topBar(page, "invoice");
      await page.waitForFunction(() =>
        document.querySelector("#search-file")?.value === "" &&
        document.querySelectorAll("#search-results .tt-row").length === 2,
        null, { timeout: 10000 }
      );
      out.step4 = await page.evaluate(searchSnapshot);
    }
    console.log(JSON.stringify({ ...out, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _run_search_reset(tmp_path: Path, *, repeat: bool) -> dict:
    pdf_a = _make_harbor_pdf(tmp_path / "a.pdf")
    pdf_b = _make_harbor_pdf(tmp_path / "b.pdf")
    with ShellRuntime(tmp_path / "search_reset_proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_SEARCH_RESET_JS, {"url": srv.url, "pdfA": str(pdf_a), "pdfB": str(pdf_b), "repeat": repeat})
    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    return out


def test_top_bar_search_resets_filters(tmp_path: Path) -> None:
    out = _run_search_reset(tmp_path, repeat=False)
    s1, s2, s2c, s3 = out["step1"], out["step2"], out["step2Cleared"], out["step3"]
    assert (s1["q"], s1["file"], s1["files"], s1["clearFiltersHidden"]) == ("harbor", "", ["a.pdf", "b.pdf"], True)
    assert (s2["q"], s2["file"], s2["files"], s2["clearFiltersHidden"]) == ("harbor", "a.pdf", ["a.pdf"], False)
    assert (s2c["q"], s2c["file"], s2c["files"], s2c["clearFiltersHidden"]) == ("harbor", "", ["a.pdf", "b.pdf"], True)
    assert (s3["q"], s3["file"], s3["files"], s3["clearFiltersHidden"]) == ("invoice", "", ["a.pdf", "b.pdf"], True)
    assert s3["searchPanes"] == 1


def test_top_bar_repeat_query_resets_filters(tmp_path: Path) -> None:
    out = _run_search_reset(tmp_path, repeat=True)
    s4 = out["step4"]
    assert (s4["q"], s4["file"], s4["files"]) == ("invoice", "", ["a.pdf", "b.pdf"])
