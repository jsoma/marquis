"""Parity tests for canonical pane filter normalization and shared pane helpers (#18643, #18644)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import laceleaf

from browser_helpers import _run_pw
from marquis.server import ShellRuntime, ShellServer

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "marquis" / "shell" / "assets"

_CAPITALS = [
    ("Iceland", "Reykjavik", 64.1466, -21.9426, "North Atlantic"),
    ("Norway", "Oslo", 59.9139, 10.7522, "Fjord capital"),
    ("Norway", "Bergen", 60.3913, 5.3221, None),
    ("Japan", "Tokyo", 35.6762, 139.6503, "Pacific hub"),
]


def _seed_capitals(rt: ShellRuntime) -> None:
    rt.bucket.add_table(
        "capitals",
        [
            {
                "id": capital.lower(),
                "country": country,
                "capital": capital,
                "notes": notes,
                "location": laceleaf.Point(lat, lon),
            }
            for country, capital, lat, lon, notes in _CAPITALS
        ],
        key="id",
        types={"location": laceleaf.Point},
    )
    rt.bucket.set_bindings(
        "capitals",
        {
            "geo": {"kind": "geo", "column": "location"},
            "txt": {"kind": "text", "column": "capital"},
        },
    )


def _run_node_esm(script: str) -> dict:
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Pure Node ESM unit tests for pane_helpers.js
# ---------------------------------------------------------------------------


def test_pane_helpers_filter_normalization_and_serialization() -> None:
    helpers_url = (_ASSETS_DIR / "pane_helpers.js").resolve().as_uri()
    script = f"""
import * as h from {json.dumps(helpers_url)};

const cases = {{
  topLevelQ: h.normalizePaneFilter({{ kind: "table", table: "capitals", as: "table", q: "  Reykjavik " }}),
  bareString: h.normalizePaneFilter({{ kind: "table", table: "capitals", filter: " Oslo " }}),
  rawString: h.normalizePaneFilter(" Bergen "),
  repeatedFilter: h.normalizePaneFilter({{
    kind: "table",
    table: "capitals",
    filter: {{ filter: ["country:Iceland", "country:Norway"] }},
  }}),
  aliases: h.normalizePaneFilter({{
    kind: "table",
    table: "capitals",
    filter: {{
      q: "Nordic",
      q_col: "notes",
      review: "verified",
      filters: {{ country: ["Iceland", "Norway"] }},
      ranges: {{ pop: [100, 500] }},
      blanks: ["notes"],
      missing: "notes",
    }},
  }}),
  rangesArray: h.normalizePaneFilter({{
    ranges: [{{ col: "pop", min: 10, max: 99 }}],
    blank: "notes",
    review: "all",
  }}),
  topLevelMissing: h.normalizePaneFilter({{ kind: "table", table: "capitals", missing: "notes" }}),
  filterBeatsTopLevel: h.normalizePaneFilter({{
    kind: "table",
    table: "capitals",
    q: "Ignored",
    missing: "ignored_col",
    filter: {{ q: "Kept", missing: "notes" }},
  }}),
  searchDoesNotPromoteQ: h.normalizePaneFilter({{ kind: "search", q: "hello" }}),
  emptyFilter: h.normalizePaneFilter({{ kind: "table", table: "capitals", filter: {{ review: "all", filter: [], blank: [] }} }}),
  rawFilterNotPane: h.normalizePaneFilter({{ filter: ["country:Iceland"], q: "foo" }}),
}};

const mixedKeyOrderA = h.normalizePaneFilter({{
  kind: "table",
  table: "capitals",
  q: "Reykjavik",
  filter: {{ review: "verified" }},
}});
const mixedKeyOrderB = h.normalizePaneFilter({{
  kind: "table",
  table: "capitals",
  filter: {{ review: "verified", q: "Reykjavik" }},
}});
const fullCanonicalOrder = h.normalizePaneFilter({{
  kind: "table",
  table: "capitals",
  missing: "notes",
  q: "Reykjavik",
  filter: {{
    blank: ["notes"],
    max: ["pop:500"],
    min: ["pop:100"],
    filter: ["country:Iceland"],
    review: "verified",
    q_col: "capital",
  }},
}});

// Preview, pane, and map all serialize identical filter params (including repeated values).
const multiPane = {{
  kind: "table",
  table: "capitals",
  as: "map",
  q: "Nordic",
  filter: {{
    q_col: "notes",
    review: "verified",
    filters: {{ country: ["Iceland", "Norway"] }},
    ranges: {{ pop: [100, 500] }},
    blanks: ["notes"],
    sort: "capital",
    dir: "desc",
  }},
}};
const canonical = h.normalizePaneFilter(multiPane, {{ kind: "table" }});
const previewRows = h.filterToQuery(multiPane, {{ includeSort: true }});
const previewMap = h.filterToQuery(multiPane, {{ map: true }});
const paneRows = h.filterToQuery(canonical);
const paneMap = h.filterQuery(canonical);

const bindingsChecks = {{
  pointColByBindingName: h.resolvePointColumn({{ as: "map:geo" }}, {{
    bindings: {{ geo: {{ kind: "geo", column: "location" }} }},
  }}),
  pointColByColumnName: h.resolvePointColumn({{ as: "map:location" }}, {{
    bindings: {{ geo: {{ kind: "geo", column: "location" }} }},
  }}),
  pointColFallback: h.resolvePointColumn({{ as: "map" }}, {{
    point_columns: ["coords"],
  }}),
  groupLabelMap: h.resolveGroupLabel("faces", "42", new Map([["faces\\u000042", "Alice"]])),
  groupLabelStateArray: h.resolveGroupLabel("faces", "42", {{ labels: [{{ source_table: "faces", group_id: "42", label: "Bob" }}] }}),
  groupLabelDefault: h.resolveGroupLabel("faces", "42", null),
  groupLabelPaneStyle: h.resolveGroupLabel("faces", "abc", null, {{ prefix: "group", alwaysPrefix: true }}),
  groupLabelUngrouped: h.resolveGroupLabel("faces", "-1", null),
  fmtDash: h.fmtTimeRange(5, 65),
  fmtEnDash: h.fmtTimeRange(5, 65, "–"),
  boundColsFiltered: h.boundColsFor({{
    columns: ["id", "location"],
    key: "id",
    bindings: {{ geo: {{ kind: "geo", column: "location" }}, stale: {{ kind: "text", column: "gone" }} }},
  }}),
  boundColsUnfiltered: h.boundColsFor({{
    columns: ["id", "location"],
    key: "id",
    bindings: {{ geo: {{ kind: "geo", column: "location" }}, stale: {{ kind: "text", column: "gone" }} }},
  }}, [], {{ filterKnown: false }}),
}};

const sharedHelpers = {{
  canonEq: h.canonicalSpec({{ b: 2, a: {{ z: 1, y: undefined, x: [3, {{ d: 4, c: 5 }}] }} }})
    === h.canonicalSpec({{ a: {{ x: [3, {{ c: 5, d: 4 }}], z: 1 }}, b: 2 }}),
  boxValid: h.boxOf({{ bindings: {{ b: {{ kind: "box", columns: ["x0", "y0", "x1", "y1"] }} }} }}, {{ x0: "1", y0: 2, x1: 10.5, y1: 20 }}),
  boxInvalid: h.boxOf({{ bindings: {{ b: {{ kind: "box", columns: ["x0", "y0", "x1", "y1"] }} }} }}, {{ x0: 1, y0: "nope", x1: 10, y1: 20 }}),
  timeBound: h.extractTimeSpan({{ bindings: {{ t: {{ kind: "time", columns: ["t0", "t1"] }} }} }}, {{ t0: 5, t1: 15 }}),
  timeNoFallback: h.extractTimeSpan({{}}, {{ t0: 5, t1: 15 }}),
  timeFallback: h.extractTimeSpan({{}}, {{ start_s: 12, end_s: 25 }}, {{ fallbackCols: true }}),
  includeSortWithDir: h.normalizePaneFilter({{ sort: "amount", dir: "DESC", q: "tx" }}, {{ includeSort: true }}),
  includeSortStrayDir: h.normalizePaneFilter({{ dir: "desc", q: "tx" }}, {{ includeSort: true }}),
  galleryDirect: h.assembleGalleryItems(
    {{ key: "id", bindings: {{ img: {{ kind: "image", column: "pic" }}, txt: {{ kind: "text", column: "caption" }} }} }},
    [{{ id: "p1", pic: "u1", caption: "Harbor" }}],
    {{ table: "photos" }},
  ),
  galleryLinked: h.assembleGalleryItems(
    {{
      key: "id",
      bindings: {{
        b: {{ kind: "box", columns: ["x0", "y0", "x1", "y1"], ref: "frame_id", to: "frames.id" }},
        g: {{ kind: "group", column: "cluster" }},
      }},
    }},
    [{{ id: "f1", frame_id: "fr1", x0: 1, y0: 2, x1: 3, y1: 4, cluster: "7" }}],
    {{
      table: "faces",
      tables: {{
        frames: {{
          key: "id",
          bindings: {{ img: {{ kind: "image", column: "img_ref" }}, t: {{ kind: "time", columns: ["t0", "t1"] }} }},
        }},
      }},
      linked: new Map([["fr1", {{ id: "fr1", img_ref: "frame_u1", t0: 5, t1: 10 }}]]),
      labels: new Map([["faces\\u00007", "Ada"]]),
      timeSep: "–",
      includeRow: true,
    }},
  ),
  clipBound: h.clipSummaryOf(
    {{ key: "id", bindings: {{ t: {{ kind: "time", columns: ["t0", "t1"], source: "src" }}, img: {{ kind: "image", column: "thumb" }} }} }},
    {{ id: "c1", t0: 10, t1: 20, src: "vid1", thumb: "th1" }},
    {{ mediaNames: new Map([["vid1", "hearing.mp4"]]), timeSep: "–" }},
  ),
  clipFallback: h.clipSummaryOf(
    {{}},
    {{ start: 3, end: 8, transcript: "Budget vote passed" }},
    {{ fallbackCols: true, maxText: 12 }},
  ),
  bmMap: h.bookmarkNameFor({{ kind: "table", table: "contracts", as: "map", filter: {{ filter: ["state:TX"] }} }}),
  bmSort: h.bookmarkNameFor({{ kind: "table", table: "contracts", as: "table", filter: {{ sort: "amount", dir: "desc" }} }}),
  bmSearch: h.bookmarkNameFor({{ kind: "search", q: "water" }}),
  cleanSearch: h.cleanSearchFilter({{ kind: " pages ", file: "a.pdf", col: " ", bogus: "x" }}),
  specExplicitTable: h.normalizePaneSpec({{ kind: "table", table: "sites", as: "table" }}, {{ defaultAs: () => "map" }}),
  specGalleryDefaultOv: h.normalizePaneSpec({{ kind: "table", table: "frames", as: "gallery", overlays: ["faces"] }}, {{ defaultOverlays: () => ["faces"] }}),
  specGalleryEmptyCustom: h.normalizePaneSpec({{ kind: "table", table: "frames", as: "gallery", overlays: [] }}, {{ defaultOverlays: () => ["faces"] }}),
  specGalleryEmptyDefault: h.normalizePaneSpec({{ kind: "table", table: "photos", as: "gallery", overlays: [] }}, {{ defaultOverlays: () => [] }}),
  specGallerySortedOv: h.normalizePaneSpec({{ kind: "table", table: "frames", as: "gallery", overlays: ["b", "a", "b"] }}, {{ defaultOverlays: () => ["c"] }}),
  specNonGalleryDropsOv: h.normalizePaneSpec({{ kind: "table", table: "frames", as: "table", overlays: ["faces"] }}, {{ defaultOverlays: () => ["faces"] }}),
  specSearchTrimQ: h.normalizePaneSpec({{ kind: "search", q: "  water  ", filter: {{ file: " a.pdf ", nope: "1" }} }}),
}};

console.log(JSON.stringify({{
  cases,
  mixedKeyOrderAKeys: Object.keys(mixedKeyOrderA),
  mixedKeyOrderAJson: JSON.stringify(mixedKeyOrderA),
  mixedKeyOrderBJson: JSON.stringify(mixedKeyOrderB),
  fullCanonicalOrderKeys: Object.keys(fullCanonicalOrder),
  canonical,
  previewRowsQs: previewRows.qs.toString(),
  previewMapQs: previewMap.qs.toString(),
  paneRowsQs: paneRows.qs.toString(),
  paneMapQs: paneMap.toString(),
  hasFilter: previewRows.hasFilter,
  filterCount: h.filterCount(multiPane),
  hasActiveEmpty: h.hasActiveFilter({{ review: "all", q_col: "notes" }}),
  hasActiveQ: h.hasActiveFilter({{ kind: "table", table: "capitals", q: "Reykjavik" }}),
  bindingsChecks,
  sharedHelpers,
}}));
"""
    out = _run_node_esm(script)
    c = out["cases"]
    assert c["topLevelQ"] == {"q": "Reykjavik"}
    assert c["bareString"] == {"q": "Oslo"}
    assert c["rawString"] == {"q": "Bergen"}
    assert c["repeatedFilter"] == {"filter": ["country:Iceland", "country:Norway"]}
    assert c["aliases"] == {
        "q": "Nordic",
        "q_col": "notes",
        "review": "verified",
        "missing": "notes",
        "filter": ["country:Iceland", "country:Norway"],
        "min": ["pop:100"],
        "max": ["pop:500"],
        "blank": ["notes"],
    }
    assert c["rangesArray"] == {"min": ["pop:10"], "max": ["pop:99"], "blank": ["notes"]}
    assert c["topLevelMissing"] == {"missing": "notes"}
    assert c["filterBeatsTopLevel"] == {"q": "Kept", "missing": "notes"}
    assert c["searchDoesNotPromoteQ"] == {}
    assert c["emptyFilter"] == {}
    assert c["rawFilterNotPane"] == {"q": "foo", "filter": ["country:Iceland"]}
    assert out["mixedKeyOrderAKeys"] == ["q", "review"]
    assert out["mixedKeyOrderAJson"] == out["mixedKeyOrderBJson"]
    assert out["fullCanonicalOrderKeys"] == ["q", "q_col", "review", "missing", "filter", "min", "max", "blank"]

    # Identical query serialization across preview map, pane rows, and pane map (with repeated values preserved)
    assert out["previewMapQs"] == out["paneRowsQs"] == out["paneMapQs"]
    assert "filter=country%3AIceland&filter=country%3ANorway" in out["previewMapQs"]
    assert "sort=" not in out["previewMapQs"]
    assert "sort=capital&dir=desc" in out["previewRowsQs"]
    assert out["hasFilter"] is True
    assert out["filterCount"] == 5  # 2 filter + 1 min + 1 max + 1 blank
    assert out["hasActiveEmpty"] is False
    assert out["hasActiveQ"] is True

    b = out["bindingsChecks"]
    assert b["pointColByBindingName"] == "location"
    assert b["pointColByColumnName"] == "location"
    assert b["pointColFallback"] == "coords"
    assert b["groupLabelMap"] == "Alice"
    assert b["groupLabelStateArray"] == "Bob"
    assert b["groupLabelDefault"] == "Group 42"
    assert b["groupLabelPaneStyle"] == "group abc"
    assert b["groupLabelUngrouped"] == "Ungrouped"
    assert b["fmtDash"] == "0:05 - 1:05"
    assert b["fmtEnDash"] == "0:05–1:05"
    assert b["boundColsFiltered"] == ["id", "location"]
    assert b["boundColsUnfiltered"] == ["id", "location", "gone"]

    sh = out["sharedHelpers"]
    assert sh["canonEq"] is True
    assert sh["boxValid"] == {"x0": 1, "y0": 2, "x1": 10.5, "y1": 20}
    assert sh["boxInvalid"] is None
    assert sh["timeBound"] == [5, 15]
    assert sh["timeNoFallback"] is None
    assert sh["timeFallback"] == [12, 25]
    assert sh["includeSortWithDir"] == {"q": "tx", "sort": "amount", "dir": "desc"}
    assert sh["includeSortStrayDir"] == {"q": "tx"}
    assert sh["galleryDirect"]["hasCrops"] is False
    assert sh["galleryDirect"]["items"] == [
        {"key": "p1", "src": "/laceleaf/file/u1", "label": "Harbor", "sublabel": "", "boxes": []}
    ]
    assert sh["galleryLinked"]["hasCrops"] is True
    linked_item = sh["galleryLinked"]["items"][0]
    assert linked_item["src"] == "/laceleaf/file/frame_u1"
    assert linked_item["label"] == "0:05–0:10"
    assert linked_item["sublabel"] == "Ada"
    assert linked_item["boxes"][0]["x0"] == 1 and linked_item["boxes"][0]["id"] == "f1"
    assert sh["clipBound"] == {"time": "0:10–0:20", "text": "hearing.mp4", "thumb": "/laceleaf/file/th1"}
    assert sh["clipFallback"] == {"time": "0:03 - 0:08", "text": "Budget vote…", "thumb": ""}
    assert sh["bmMap"] == "contracts map, state: TX"
    assert sh["bmSort"] == "contracts, sort: amount desc"
    assert sh["bmSearch"] == "search: water"
    assert sh["cleanSearch"] == {"kind": "pages", "file": "a.pdf"}
    assert sh["specExplicitTable"] == {"kind": "table", "table": "sites", "as": "table"}
    assert sh["specGalleryDefaultOv"] == {"kind": "table", "table": "frames", "as": "gallery"}
    assert sh["specGalleryEmptyCustom"] == {"kind": "table", "table": "frames", "as": "gallery", "overlays": []}
    assert sh["specGalleryEmptyDefault"] == {"kind": "table", "table": "photos", "as": "gallery"}
    assert sh["specGallerySortedOv"] == {"kind": "table", "table": "frames", "as": "gallery", "overlays": ["a", "b"]}
    assert sh["specNonGalleryDropsOv"] == {"kind": "table", "table": "frames", "as": "table"}
    assert sh["specSearchTrimQ"] == {"kind": "search", "q": "water", "filter": {"file": "a.pdf"}}


# ---------------------------------------------------------------------------
# Real-Chromium E2E parity test (#18644): preview card vs opened pane
# ---------------------------------------------------------------------------

_PARITY_E2E_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");
const FILTER_KEYS = ["q", "q_col", "review", "missing", "filter", "min", "max", "blank"];

function extractFilterParams(urlStr) {
  const u = new URL(urlStr);
  const out = {};
  for (const k of FILTER_KEYS) {
    const vals = u.searchParams.getAll(k).filter((v) => !(k === "review" && v === "all"));
    if (vals.length) out[k] = vals;
  }
  return out;
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];
  const reqLog = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await page.route("https://tile.openstreetmap.org/**", (route) =>
      route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }),
    );
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });
    page.on("request", (req) => {
      const url = req.url();
      if (url.includes("/api/tables/capitals/rows") || url.includes("/api/tables/capitals/tiles/meta")) {
        reqLog.push({
          kind: url.includes("/tiles/meta") ? "tiles_meta" : "rows",
          url,
          filters: extractFilterParams(url),
        });
      }
    });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // Wait for all 5 preview cards to finish loading their coverage badges.
    await page.waitForFunction(
      (expected) => {
        const cards = [...document.querySelectorAll("#chat-log .chat-preview-card")];
        if (cards.length !== expected) return false;
        return cards.every((c) => {
          const cov = (c.querySelector(".chat-preview-coverage")?.textContent || "").trim();
          if (!cov.length || c.querySelector(".chat-preview-loading")) return false;
          if (c.dataset.previewAs === "map") {
            return (c.querySelector("laceleaf-map .tm-meta")?.textContent || "").includes(cov);
          }
          return true;
        });
      },
      cfg.cases.length,
      { timeout: 25000 },
    );

    const previewCards = await page.evaluate(() =>
      [...document.querySelectorAll("#chat-log .chat-preview-card")].map((card) => ({
        caption: card.querySelector(".chat-preview-caption")?.textContent?.trim() || "",
        as: card.dataset.previewAs || "",
        coverage: card.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
        gridRows: card.querySelectorAll("laceleaf-table .tt-row").length,
        mapMeta: (card.querySelector("laceleaf-map .tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        mapQuery: card.querySelector("laceleaf-map")?.getAttribute("query") || "",
      })),
    );

    // Map preview requests by caption-order matching their expected filter params.
    const previewReqs = reqLog.slice();
    const results = [];

    for (let i = 0; i < cfg.cases.length; i++) {
      const spec = cfg.cases[i];
      // Reset workspace to centered chat so every card opens cleanly beside chat.
      await page.evaluate(() => window.marquis.openPanes([], true));
      await page.waitForFunction(() => window.marquis.workspace().panes.length === 0, null, { timeout: 10000 });

      const startIdx = reqLog.length;
      const cardLocator = page.locator("#chat-log .chat-preview-card").nth(i);
      await cardLocator.locator('button[data-preview-action="side"]').click();

      if (spec.as === "map") {
        await page.waitForFunction(
          (needle) => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes(needle),
          spec.expectedPaneCountText,
          { timeout: 20000 },
        );
      } else {
        await page.waitForFunction(
          (expectedRows) => {
            const pane = document.querySelector(".pane");
            if (!pane) return false;
            const rows = pane.querySelectorAll("#records-table .tt-row");
            const rc = (pane.querySelector("#row-count")?.textContent || "").trim();
            return rows.length === expectedRows && rc.length > 0;
          },
          spec.expectedCount,
          { timeout: 20000 },
        );
      }

      const paneReqs = reqLog.slice(startIdx);
      const primaryPaneReq = spec.as === "map"
        ? paneReqs.find((r) => r.kind === "tiles_meta")
        : paneReqs.find((r) => r.kind === "rows");

      const paneState = await page.evaluate((asMode) => {
        const ws = window.marquis.workspace();
        if (asMode === "map") {
          const tm = document.querySelector(".pane-body laceleaf-map");
          return {
            paneSpec: ws.panes[0] || null,
            mapMeta: (tm?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
            mapQuery: tm?.getAttribute("query") || "",
          };
        }
        return {
          paneSpec: ws.panes[0] || null,
          rowCountText: (document.querySelector(".pane #row-count")?.textContent || "").replace(/\s+/g, " ").trim(),
          gridRows: document.querySelectorAll(".pane #records-table .tt-row").length,
          missingBanner: (document.querySelector(".pane #missing-banner")?.textContent || "").replace(/\s+/g, " ").trim(),
        };
      }, spec.as);

      results.push({
        name: spec.name,
        previewCard: previewCards[i],
        paneReqFilters: primaryPaneReq ? primaryPaneReq.filters : null,
        paneReqKind: primaryPaneReq ? primaryPaneReq.kind : null,
        paneState,
      });
    }

    console.log(JSON.stringify({
      ok: true,
      previewReqs,
      results,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.log(JSON.stringify({ fatal: String(err?.stack || err) })); process.exit(1); });
"""


def test_chromium_preview_and_opened_pane_send_identical_filters(tmp_path: Path) -> None:
    cases = [
        {
            "name": "top_level_q_table",
            "as": "table",
            "pane": {"kind": "table", "table": "capitals", "as": "table", "q": "Reykjavik"},
            "expectedFilters": {"q": ["Reykjavik"]},
            "expectedCount": 1,
            "expectedCoverage": "1 of 4 filtered",
            "expectedPaneSpecFilter": {"q": "Reykjavik"},
        },
        {
            "name": "repeated_filter_values",
            "as": "table",
            "pane": {
                "kind": "table",
                "table": "capitals",
                "as": "table",
                "filter": {"filter": ["country:Iceland", "country:Norway"]},
            },
            "expectedFilters": {"filter": ["country:Iceland", "country:Norway"]},
            "expectedCount": 3,
            "expectedCoverage": "3 of 4 filtered",
            "expectedPaneSpecFilter": {"filter": ["country:Iceland", "country:Norway"]},
        },
        {
            "name": "top_level_q_map",
            "as": "map",
            "pane": {"kind": "table", "table": "capitals", "as": "map", "q": "Reykjavik"},
            "expectedFilters": {"q": ["Reykjavik"]},
            "expectedCount": 1,
            "expectedCoverage": "1 of 4 mapped",
            "expectedPaneCountText": "1 of 4 mapped",
            "expectedPaneSpecFilter": {"q": "Reykjavik"},
        },
        {
            "name": "bare_string_filter",
            "as": "table",
            "pane": {"kind": "table", "table": "capitals", "as": "table", "filter": "Oslo"},
            "expectedFilters": {"q": ["Oslo"]},
            "expectedCount": 1,
            "expectedCoverage": "1 of 4 filtered",
            "expectedPaneSpecFilter": {"q": "Oslo"},
        },
        {
            "name": "top_level_missing",
            "as": "table",
            "pane": {"kind": "table", "table": "capitals", "as": "table", "missing": "notes"},
            "expectedFilters": {"missing": ["notes"]},
            "expectedCount": 1,
            "expectedCoverage": "1 of 4 filtered",
            "expectedPaneSpecFilter": {"missing": "notes"},
        },
    ]

    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        turn = rt.store.create_turn("Show filtered capital previews")
        for c in cases:
            rt.store.append_event(turn["id"], "preview", {"pane": c["pane"], "caption": c["name"]})
        rt.complete_turn(turn["id"], "Here are the filtered previews.")
        with ShellServer(rt) as srv:
            out = _run_pw(
                _PARITY_E2E_JS,
                {
                    "url": srv.url,
                    "cases": [
                        {
                            "name": c["name"],
                            "as": c["as"],
                            "expectedCount": c["expectedCount"],
                            "expectedPaneCountText": c.get("expectedPaneCountText", ""),
                        }
                        for c in cases
                    ],
                },
                timeout=120,
            )

    assert "fatal" not in out, out.get("fatal")
    assert out["ok"] is True
    assert out["consoleErrors"] == [] and out["pageErrors"] == [] and out["badResponses"] == [], out

    preview_rows_filters = [r["filters"] for r in out["previewReqs"] if r["kind"] == "rows"]
    preview_map_filters = [r["filters"] for r in out["previewReqs"] if r["kind"] == "tiles_meta"]

    for spec, res in zip(cases, out["results"]):
        expected_filters = spec["expectedFilters"]

        # 1. Preview card requested the exact expected filter params and rendered the expected filtered count.
        if spec["as"] == "map":
            assert expected_filters in preview_map_filters, (spec["name"], preview_map_filters)
            assert res["previewCard"]["coverage"] == spec["expectedCoverage"], res
            assert res["previewCard"]["mapMeta"].startswith(spec["expectedCoverage"]), res
        else:
            assert expected_filters in preview_rows_filters, (spec["name"], preview_rows_filters)
            assert res["previewCard"]["coverage"] == spec["expectedCoverage"], res
            assert res["previewCard"]["gridRows"] == spec["expectedCount"], res

        # 2. Opened pane sent the EXACT SAME filter query params (including repeated values in order).
        assert res["paneReqFilters"] == expected_filters, (spec["name"], res)

        # 3. Opened pane normalized to canonical agent.py shape (no top-level q or missing on table panes).
        pane_spec = res["paneState"]["paneSpec"]
        assert pane_spec["kind"] == "table" and pane_spec["table"] == "capitals", pane_spec
        assert "q" not in pane_spec and "missing" not in pane_spec, pane_spec
        assert pane_spec.get("filter") == spec["expectedPaneSpecFilter"], (spec["name"], pane_spec)

        # 4. Opened pane rendered the exact same filtered count as the preview card.
        if spec["as"] == "map":
            assert res["paneState"]["mapQuery"] == res["previewCard"]["mapQuery"], res
            assert res["paneState"]["mapMeta"].startswith(spec["expectedCoverage"]), res
        else:
            assert res["paneState"]["gridRows"] == spec["expectedCount"], res
            if spec["name"] == "top_level_missing":
                assert "Showing rows missing notes" in res["paneState"]["missingBanner"], res
