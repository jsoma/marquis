"""Real-Chromium E2E tests for CSV export in the Table view (#table-export-csv-btn)."""
from __future__ import annotations

import csv
import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from marquis.server import ShellRuntime, ShellServer

NODE_BIN = os.environ.get("NODE_BIN") or "/usr/bin/node"
PW_CORE_DIR = (
    os.environ.get("PW_CORE_DIR")
    or str(Path(__file__).resolve().parents[1] / "node_modules" / "playwright-core")
)
CHROMIUM_BIN = os.environ.get("PW_CHROMIUM_BIN") or str(
    Path.home()
    / ".cache"
    / "ms-playwright"
    / "chromium_headless_shell-1223"
    / "chrome-headless-shell-linux64"
    / "chrome-headless-shell"
)


def _run_pw(script: str, cfg: dict[str, Any], *, timeout: float = 120.0) -> dict[str, Any]:
    if not (Path(NODE_BIN).exists() and Path(PW_CORE_DIR).exists() and Path(CHROMIUM_BIN).exists()):
        pytest.skip("Playwright/Chromium binaries not available; set PW_CORE_DIR")
    env = {
        **os.environ,
        "PW_CORE_DIR": PW_CORE_DIR,
        "PW_CHROMIUM_BIN": CHROMIUM_BIN,
        "PW_CFG": json.dumps(cfg),
    }
    proc = subprocess.run(
        [NODE_BIN, "-e", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Playwright script failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"Playwright script produced no JSON output:\nSTDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


_CSV_EXPORT_E2E_JS = r"""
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
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      acceptDownloads: true,
    });
    const page = await context.newPage();
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });

    // 1. Empty project: a table pane offers the table picker and no Export CSV button.
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", as: "table" }]));
    await page.waitForFunction(() => (document.querySelector("#panes")?.textContent || "").includes("No tables yet"), null, { timeout: 15000 });
    const emptyBtnState = await page.evaluate(() => ({
      exportButtons: document.querySelectorAll("#table-export-csv-btn").length,
    }));

    const reads = [];
    page.on("request", req => { if (/\/(row|text)\?/.test(req.url())) reads.push(req.url()); });
    // 2. Upload tricky CSV via shell file picker and open it in a table pane
    await page.setInputFiles("#shell-file-picker", [cfg.csvPath]);
    await page.waitForFunction(
      () => window.marquis.workspace().panes.some((p) => p.kind === "table" && p.table === "tricky_records"),
      null,
      { timeout: 20000 }
    );
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "tricky_records", as: "table" }]));
    await page.waitForFunction(
      (expectedRows) =>
        document.querySelector("#table-view")?.dataset.table === "tricky_records" &&
        document.querySelectorAll("#records-table .tt-row").length === expectedRows &&
        document.querySelector("#table-export-csv-btn")?.disabled === false &&
        document.querySelector("#table-export-csv-btn")?.hidden === false,
      cfg.expectedRowCount,
      { timeout: 15000 }
    );

    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.getByText("Read full notes", {exact:true}).click();
    await page.locator("#cell-reader").getByText("Next", {exact:true}).click();
    await page.waitForFunction(() => document.querySelector("#cell-reader")?.text.endsWith("END"));
    if (reads.length !== 2 || !reads.every(url => url.includes("/laceleaf/text?"))) throw Error(JSON.stringify(reads));
    await page.locator("#cell-dialog button").first().click();

    const activeBtnState = await page.evaluate(() => {
      const btn = document.querySelector("#table-export-csv-btn");
      return {
        hidden: Boolean(btn?.hidden),
        disabled: Boolean(btn?.disabled),
        text: btn?.textContent?.trim() || "",
      };
    });

    // 3. Click #table-export-csv-btn and capture the download
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.click("#table-export-csv-btn"),
    ]);
    const suggestedFilename = download.suggestedFilename();
    await download.saveAs(cfg.downloadPath);

    // 4. Create a table with internal columns, accented text ("Peña"), and 2 rows where 1 is flagged,
    //    then filter to Flagged and verify Export CSV exports ONLY the shown flagged row + review_status + review_note.
    await page.evaluate(async () => {
      const res = await fetch("/api/tables/internal_filter_test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          key: ["id"],
          rows: [
            {
              id: "r1",
              input_unit_ref: "in-1",
              cite: "",
              vendor_cite: "",
              _internal: "hidden-val",
              vendor: "Peña, Co.",
              note: "Line A\nLine \"B\"",
              tags: ["alpha", "beta"],
            },
            {
              id: "r2",
              input_unit_ref: "in-2",
              cite: "",
              vendor_cite: "",
              _internal: "hidden-val-2",
              vendor: "Unflagged LLC",
              note: "Ignore me",
              tags: ["gamma"],
            },
          ],
        }),
      });
      if (!res.ok) throw new Error(`Failed to seed internal_filter_test: ${res.status} ${await res.text()}`);
      const qRes = await fetch("/api/sql", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sql: "SELECT unit_ref FROM internal_filter_test WHERE id = 'r1'" }),
      });
      const qData = await qRes.json();
      const recId = qData?.rows?.[0]?.unit_ref || "r1";
      const rFlag = await fetch("/api/tables/review_flags", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          key: ["table_name", "record_id"],
          rows: [
            { table_name: "internal_filter_test", record_id: recId, status: "flagged", note: "Check amendment" },
          ],
        }),
      });
      if (!rFlag.ok) throw new Error(`Failed to seed review_flags: ${rFlag.status} ${await rFlag.text()}`);
    });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "internal_filter_test", as: "table" }]));
    await page.waitForFunction(
      () =>
        document.querySelector("#table-view")?.dataset.table === "internal_filter_test" &&
        document.querySelectorAll("#records-table .tt-row").length === 2 &&
        document.querySelector("#table-export-csv-btn")?.disabled === false,
      null,
      { timeout: 15000 }
    );
    // Filter to Flagged via #review-filter
    await page.locator("#review-filter select").selectOption("flagged");
    await page.waitForFunction(
      () => document.querySelector("#records-table")?.shownCount === 1,
      null,
      { timeout: 10000 }
    );
    const [filteredDownload] = await Promise.all([
      page.waitForEvent("download"),
      page.click("#table-export-csv-btn"),
    ]);
    const filteredFilename = filteredDownload.suggestedFilename();
    await filteredDownload.saveAs(cfg.filteredDownloadPath);

    console.log(JSON.stringify({
      ok: true,
      emptyBtnState,
      activeBtnState,
      suggestedFilename,
      filteredFilename,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_table_csv_export_round_trip_and_empty_state(tmp_path: Path) -> None:
    expected_columns = ["vendor", "quote", "notes", "amount", "optional_tag", "review_status"]
    expected_rows = [
        {
            "vendor": "Acme, Inc.",
            "quote": 'Approved "phase 1" work',
            "notes": "First line\nSecond line" + "😀" * 20100 + "END",
            "amount": "42500",
            "optional_tag": "",
            "review_status": "approved",
        },
        {
            "vendor": 'Harbor, "North" Builders',
            "quote": "Plain text value",
            "notes": 'Item 1, "quoted"\nItem 2',
            "amount": "0",
            "optional_tag": "priority",
            "review_status": "pending",
        },
        {
            "vendor": "Simple Vendor",
            "quote": '""Double"" quotes',
            "notes": "",
            "amount": "18900",
            "optional_tag": "",
            "review_status": "",
        },
    ]

    csv_path = tmp_path / "tricky_records.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=expected_columns)
        writer.writeheader()
        writer.writerows(expected_rows)

    download_path = tmp_path / "downloaded_tricky_records.csv"
    filtered_download_path = tmp_path / "downloaded_internal_filter_test.csv"
    proj = tmp_path / "proj"

    with ShellRuntime(proj) as rt, ShellServer(rt) as srv:
        out = _run_pw(
            _CSV_EXPORT_E2E_JS,
            {
                "url": srv.url,
                "csvPath": str(csv_path),
                "expectedRowCount": len(expected_rows),
                "downloadPath": str(download_path),
                "filteredDownloadPath": str(filtered_download_path),
            },
        )

    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []

    # Empty state: with no tables the pane shows the table picker, so no Export CSV button is offered
    assert out["emptyBtnState"] == {"exportButtons": 0}

    # Active table state and downloaded file round-trip
    assert out["activeBtnState"] == {"hidden": False, "disabled": False, "text": "Export CSV"}
    assert out["suggestedFilename"] == "tricky_records.csv"
    assert download_path.is_file()

    raw_bytes = download_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel compatibility
    downloaded_text = raw_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(downloaded_text, newline=""))
    assert reader.fieldnames == [*expected_columns, "marquis_review_status"]
    parsed_rows = list(reader)
    assert parsed_rows == [{**r, "marquis_review_status": ""} for r in expected_rows]

    # Filtered view exports ONLY shown flagged rows + review_status + review_note, preserves Peña, and drops internal cols
    assert out["filteredFilename"] == "internal_filter_test.csv"
    assert filtered_download_path.is_file()
    filtered_bytes = filtered_download_path.read_bytes()
    assert filtered_bytes.startswith(b"\xef\xbb\xbf")
    filtered_text = filtered_bytes.decode("utf-8-sig")
    filtered_reader = csv.DictReader(io.StringIO(filtered_text, newline=""))
    assert filtered_reader.fieldnames == ["id", "vendor", "note", "tags", "review_status", "review_note"]
    assert list(filtered_reader) == [
        {
            "id": "r1",
            "vendor": "Peña, Co.",
            "note": 'Line A\nLine "B"',
            "tags": '["alpha","beta"]',
            "review_status": "flagged",
            "review_note": "Check amendment",
        },
    ]
