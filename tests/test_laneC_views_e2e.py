"""Chromium E2E: the Table viewer shows every field highlight of a row."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from fixtures_corpus import _build_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _install_child_sitecustomize, _run_pw

SHOT_DIR = os.environ.get("LANEC_SHOT_DIR", "")

_EXTRACT_STUB = (
    "from laceleaf_tools import register_extractor\n"
    "def _ext(system_prompt, user_content, **_):\n"
    "    text = str(user_content or '')\n"
    "    if 'V-1001' in text:\n"
    "        return {'found': [\n"
    "            {'field': 'vendor_no', 'quote': 'V-1001', 'value': 'V-1001', 'page': 1},\n"
    "            {'field': 'vendor_name', 'quote': 'Acme Paving', 'value': 'Acme Paving', 'page': 1},\n"
    "            {'field': 'check_no', 'quote': 'CK-5521', 'value': 'CK-5521', 'page': 1},\n"
    "            {'field': 'check_date', 'quote': '2024-03-01', 'value': '2024-03-01', 'page': 1},\n"
    "            {'field': 'amount', 'quote': '4,250.00', 'value': '4250.00', 'page': 1},\n"
    "        ]}\n"
    "    return {'found': [\n"
    "        {'field': 'vendor_no', 'quote': 'V-2002', 'value': 'V-2002', 'page': 1},\n"
    "        {'field': 'vendor_name', 'quote': 'Birch Supply', 'value': 'Birch Supply', 'page': 1},\n"
    "        {'field': 'amount', 'quote': '980.10', 'value': '980.10', 'page': 1},\n"
    "    ]}\n"
    "register_extractor('litellm', _ext)\n"
)


def _invoice_pdf(dest: Path, lines: list[str]) -> Path:
    ops = [(60, 720 - 30 * i, 12, "F1", line, (0, 0, 0)) for i, line in enumerate(lines)]
    dest.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": ops}]))
    return dest


_HIGHLIGHTS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

const viewerState = () => {
  const v = document.querySelector("#record-viewer");
  const bar = v?.querySelector(".laceleaf-page-sources");
  return {
    hidden: Boolean(v?.hidden),
    src: v?.src || null,
    boxes: v ? v.querySelectorAll(".laceleaf-page-box").length : 0,
    sourcesHidden: bar ? bar.hidden : true,
  };
};

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const pageErrors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "invoices", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "invoices" &&
      document.querySelectorAll("#records-table .tt-row").length === 2, null, { timeout: 15000 });
    const noPicker = await page.evaluate(() => !document.querySelector("#table-select"));
    await page.click("#records-table .tt-row:nth-child(1) .row-open");

    await page.waitForFunction(() => {
      const v = document.querySelector("#record-viewer");
      return v && !v.hidden && v.querySelectorAll(".laceleaf-page-box").length >= 5;
    }, null, { timeout: 15000 });
    await page.waitForFunction(() => {
      const img = document.querySelector("#record-viewer .laceleaf-page-image");
      return img && img.complete && img.naturalWidth > 0;
    }, null, { timeout: 15000 });
    const firstRow = await page.evaluate(viewerState);
    if (cfg.shot) await page.screenshot({ path: cfg.shot, fullPage: false });

    await page.click("#records-table .tt-row:nth-child(2)");
    await page.waitForFunction(() => document.querySelector("#record-viewer")?.querySelectorAll(".laceleaf-page-box").length === 3,
      null, { timeout: 15000 });
    const secondRow = await page.evaluate(viewerState);

    await page.click("#records-table .tt-row:nth-child(1)");
    await page.waitForFunction(() => document.querySelector("#record-viewer")?.querySelectorAll(".laceleaf-page-box").length === 5,
      null, { timeout: 15000 });
    const backToFirst = await page.evaluate(viewerState);

    console.log(JSON.stringify({ ok: true, noPicker, firstRow, secondRow, backToFirst, pageErrors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_table_viewer_shows_all_field_highlights_of_a_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_child_sitecustomize(monkeypatch, tmp_path, _EXTRACT_STUB)
    a = _invoice_pdf(tmp_path / "inv_a.pdf", ["Vendor V-1001 Acme Paving", "Check CK-5521 dated 2024-03-01", "Amount 4,250.00"])
    b = _invoice_pdf(tmp_path / "inv_b.pdf", ["Vendor V-2002 Birch Supply", "Amount 980.10"])
    with ShellRuntime(tmp_path / "proj", extract_model="test/stub") as rt:
        rt.upload_files([a, b])
        wait_for_text_reading(rt)
        rt.run_action("extract_fields", {
            "table": "invoices",
            "fields": {f: "VARCHAR" for f in ("vendor_no", "vendor_name", "check_no", "check_date", "amount")},
            "engine": "litellm",
        })
        with ShellServer(rt) as srv:
            shot = str(Path(SHOT_DIR) / "table-multi-highlights.png") if SHOT_DIR else ""
            out = _run_pw(_HIGHLIGHTS_JS, {"url": srv.url, "shot": shot})
    assert out["pageErrors"] == []
    assert out["noPicker"] is True
    first = out["firstRow"]
    assert first["hidden"] is False and "/laceleaf/page/" in first["src"]
    assert first["boxes"] == 5
    assert first["sourcesHidden"] is True  # all five citations sit on one page
    assert out["secondRow"]["boxes"] == 3 and out["secondRow"]["src"] != first["src"]
    assert out["backToFirst"]["boxes"] == 5 and out["backToFirst"]["src"] == first["src"]
