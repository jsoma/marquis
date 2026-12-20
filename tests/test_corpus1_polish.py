"""Focused tests for Corpus 1 polish fixes:
1. Explicit single-file OCR via read_pages(pages="all", files=[...]) and the shell's "Run on this file…" action menu.
2. Search pane filter reset (#search-clear-filters clears both #search-kind and #search-file while keeping #search-q).
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from fixtures_corpus import _build_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _install_child_sitecustomize, _make_wav, _run_pw


def _make_text_pdf(dest: Path, lines_per_page: list[list[str]]) -> Path:
    pages = []
    for lines in lines_per_page:
        ops = [(60, 720 - 24 * i, 12, "F1", line, (0, 0, 0)) for i, line in enumerate(lines)]
        pages.append({"width": 612, "height": 792, "text_ops": ops})
    dest.write_bytes(_build_pdf(pages))
    return dest


def test_read_pages_all_forces_ocr_on_named_text_pdf_only_and_supports_whole_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_ocr_engine\n"
            "def _fake_ocr(img, **_):\n"
            '    return "RECOVERED MUNICIPAL HARBOR LEDGER 98765"\n'
            'register_ocr_engine("corpus1_fake_ocr", _fake_ocr, version="1")\n'
        ),
    )

    garbled_pdf = _make_text_pdf(
        tmp_path / "garbled.pdf",
        [
            ["Ordinary looking embedded text page one"],
            ["Ordinary looking embedded text page two"],
        ],
    )
    other_pdf = _make_text_pdf(
        tmp_path / "other.pdf",
        [["Untouched sibling document alpha beta gamma"]],
    )

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([garbled_pdf, other_pdf])
        wait_for_text_reading(rt)

        # Precondition: both PDFs have embedded text NOT flagged garbled, and page_text_pending is empty.
        before = rt.run_sql("SELECT file, page, method, garbled, text FROM page_text ORDER BY file, page")["rows"]
        assert len(before) == 3
        assert all(r["method"] == "embedded" and not r["garbled"] for r in before)
        assert rt.run_sql("SELECT count(*) AS n FROM page_text_pending")["rows"][0]["n"] == 0

        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # pages="all" with empty files list -> 400 invalid_argument
            r_empty_files = client.post(
                "/api/actions/read_pages",
                json={"params": {"pages": "all", "files": [], "engine": "corpus1_fake_ocr"}},
            )
            assert r_empty_files.status_code == 400
            assert r_empty_files.json()["code"] == "invalid_argument"

            # Default read_pages (pages omitted) stays 0 because neither PDF is pending or garbled.
            r_default = client.post(
                "/api/actions/read_pages",
                json={"params": {"files": ["garbled.pdf"], "engine": "corpus1_fake_ocr"}},
            )
            assert r_default.status_code == 200
            assert r_default.json()["result"]["reread"] == 0

            # Explicit pages="all" scoped to ["garbled.pdf"] forces OCR on both pages of garbled.pdf only.
            r_all = client.post(
                "/api/actions/read_pages",
                json={"params": {"files": ["garbled.pdf"], "pages": "all", "force": True, "engine": "corpus1_fake_ocr"}},
            )
            assert r_all.status_code == 200
            assert r_all.json()["result"]["reread"] == 2

            # Verify page_text reflects corrected OCR text for garbled.pdf while other.pdf stays untouched embedded.
            after = rt.run_sql("SELECT file, page, method, text FROM page_text ORDER BY file, page")["rows"]
            by_file: dict[str, list[dict]] = {}
            for row in after:
                by_file.setdefault(row["file"], []).append(row)

            assert len(by_file["garbled.pdf"]) == 2
            assert all(r["method"] == "ocr:corpus1_fake_ocr" for r in by_file["garbled.pdf"])
            assert all("RECOVERED MUNICIPAL HARBOR LEDGER 98765" in r["text"] for r in by_file["garbled.pdf"])

            assert len(by_file["other.pdf"]) == 1
            assert by_file["other.pdf"][0]["method"] == "embedded"
            assert "Untouched sibling document" in by_file["other.pdf"][0]["text"]

            # Verify /api/search reflects the corrected OCR text for garbled.pdf.
            hits = client.get("/api/search", params={"q": "98765"}).json()["hits"]
            assert len(hits) == 2
            assert {h["file"] for h in hits} == {"garbled.pdf"}

            whole = client.post("/api/actions/read_pages", json={"params": {
                "ocr": True, "pages": "all", "engine": "corpus1_fake_ocr",
            }})
            assert whole.status_code == 200
            assert whole.json()["result"]["reread"] == 3
            assert rt.run_sql("SELECT count(*) AS n FROM page_text WHERE method = 'ocr:corpus1_fake_ocr'")["rows"][0]["n"] == 3


def test_polish_chromium_file_ocr_action_and_search_clear_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_ocr_engine\n"
            "def _fake_rapidocr(img, **_):\n"
            '    return "BROWSE BUTTON OCR TOKEN ZEBRA42"\n'
            'register_ocr_engine("rapidocr", _fake_rapidocr, version="1")\n'
        ),
    )

    pdf_a = _make_text_pdf(tmp_path / "alpha.pdf", [["Harbor budget memo from alpha file"]])
    pdf_b = _make_text_pdf(tmp_path / "beta.pdf", [["Harbor budget memo from beta file"]])
    pdf_c = _make_text_pdf(tmp_path / "gamma.pdf", [["Harbor budget memo from gamma file"]])
    wav = _make_wav(tmp_path / "clip.wav", duration_s=0.6)

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([pdf_a, pdf_b, pdf_c, wav])
        wait_for_text_reading(rt)
        alpha_ref = rt.run_sql("SELECT unit_ref FROM files WHERE file = 'alpha.pdf'")["rows"][0]["unit_ref"]

        script = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });

    // 1. Open files table, select alpha.pdf, and run single-file OCR via "Run on this file…" -> read_pages(pages="all")
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "files", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 4, null, { timeout: 15000 });
    await page.evaluate((ref) => window.marquis.selectRow("files", ref), cfg.alphaRef);
    await page.waitForSelector("#selbar .sel-file-actions", { timeout: 10000 });
    await page.click("#selbar .sel-file-actions");
    await page.waitForSelector('#selbar .menu button[data-action="read_pages"]', { timeout: 10000 });
    await page.click('#selbar .menu button[data-action="read_pages"]');
    await page.waitForFunction(() =>
      document.querySelector('#shell-modal form[data-action-name="read_pages"] #action-field-pages') &&
      document.querySelectorAll('#shell-modal .shell-files-box input[type="checkbox"]:checked').length === 1,
      null, { timeout: 10000 }
    );
    const prefilledFiles = await page.evaluate(() =>
      Array.from(document.querySelectorAll('#shell-modal .shell-files-box label'))
        .filter((l) => l.querySelector('input[type="checkbox"]')?.checked)
        .map((l) => l.querySelector("span")?.textContent?.trim() || "")
    );
    await page.selectOption("#shell-modal #action-field-pages", "all");
    await page.click("#shell-modal #action-run-btn");
    const ocrDeadline = Date.now() + 25000;
    let ocrJob = null;
    while (Date.now() < ocrDeadline) {
      ocrJob = await page.evaluate(async () => {
        const st = await fetch("/api/state").then((r) => r.json());
        const j = (st.jobs || []).find((x) => x.action === "read_pages" && x.status === "done");
        return j ? { status: j.status, table: j.table, files: j.files } : null;
      });
      if (ocrJob) break;
      await page.waitForTimeout(100);
    }
    if (!ocrJob) throw new Error("read_pages job did not finish");

    // 2. Top-bar search for "harbor" opens search pane with 2 hits (beta.pdf, gamma.pdf) while top bar stays available
    await page.fill("#global-search-input", "harbor");
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "harbor" &&
      document.querySelectorAll("#search-results .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    const onSearchInitial = await page.evaluate(() => ({
      globalSearchVisible: Boolean(document.querySelector("#global-search-form")?.offsetParent),
      clearHidden: Boolean(document.querySelector("#search-clear-filters")?.hidden),
      hits: document.querySelectorAll("#search-results .tt-row").length,
      files: Array.from(document.querySelectorAll("#search-results .tt-row"))
        .map((r) => r.querySelector(".tabulator-cell")?.textContent?.trim() || "")
        .sort(),
    }));

    // 3. Apply #search-kind + #search-file filter -> #search-clear-filters shows -> click resets filters & restores 2 hits
    await page.selectOption("#search-kind", "pages");
    await page.selectOption("#search-file", "beta.pdf");
    await page.click('#search-form button[type="submit"]');
    await page.waitForFunction(() =>
      document.querySelector("#search-clear-filters")?.hidden === false &&
      document.querySelectorAll("#search-results .tt-row").length === 1,
      null, { timeout: 15000 }
    );
    const clearVisibleWhenFiltered = await page.isVisible("#search-clear-filters");

    await page.click("#search-clear-filters");
    await page.waitForFunction(() =>
      document.querySelector("#search-q")?.value === "harbor" &&
      document.querySelector("#search-kind")?.value === "" &&
      document.querySelector("#search-file")?.value === "" &&
      document.querySelector("#search-clear-filters")?.hidden === true &&
      document.querySelectorAll("#search-results .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    const afterClear = await page.evaluate(() => ({
      q: document.querySelector("#search-q")?.value || "",
      kind: document.querySelector("#search-kind")?.value || "",
      file: document.querySelector("#search-file")?.value || "",
      clearHidden: Boolean(document.querySelector("#search-clear-filters")?.hidden),
      hits: document.querySelectorAll("#search-results .tt-row").length,
    }));

    // 4. Search for ZEBRA42 -> finds alpha.pdf (proving single-file OCR updated page_text & search)
    await page.fill("#search-q", "ZEBRA42");
    await page.press("#search-q", "Enter");
    await page.waitForFunction(() =>
      document.querySelectorAll("#search-results .tt-row").length === 1,
      null, { timeout: 15000 }
    );
    const zebraFiles = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#search-results .tt-row"))
        .map((r) => r.querySelector(".tabulator-cell")?.textContent?.trim() || "")
    );

    console.log(JSON.stringify({
      ok: true,
      prefilledFiles,
      ocrJob,
      onSearchInitial,
      clearVisibleWhenFiltered,
      afterClear,
      zebraFiles,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})();
"""
        out = _run_pw(script, {"url": srv.url, "alphaRef": alpha_ref})
        assert out["ok"] is True
        assert out["consoleErrors"] == []
        assert out["pageErrors"] == []
        assert out["badResponses"] == []
        assert out["prefilledFiles"] == ["alpha.pdf"]
        assert out["ocrJob"] == {"status": "done", "table": "page_text", "files": ["alpha.pdf"]}
        assert out["onSearchInitial"] == {
            "globalSearchVisible": True,
            "clearHidden": True,
            "hits": 2,
            "files": ["beta.pdf", "gamma.pdf"],
        }
        assert out["clearVisibleWhenFiltered"] is True
        assert out["afterClear"] == {"q": "harbor", "kind": "", "file": "", "clearHidden": True, "hits": 2}
        assert out["zebraFiles"] == ["alpha.pdf"]

        # Verify beta.pdf and gamma.pdf remained untouched embedded text while alpha.pdf was OCR'd
        rows = rt.run_sql("SELECT file, method FROM page_text ORDER BY file")["rows"]
        assert rows == [
            {"file": "alpha.pdf", "method": "ocr:rapidocr"},
            {"file": "beta.pdf", "method": "embedded"},
            {"file": "gamma.pdf", "method": "embedded"},
        ]
