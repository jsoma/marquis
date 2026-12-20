"""Real-Chromium E2E tests for the action dialog from a pane's "…" menu, job toasts, and the map shape of a table
whose `geo` binding names a Point column."""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pyarrow as pa
import pytest
import laceleaf

from conftest import fake_action
from fixtures_corpus import _build_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

_GEO = {"geo": {"kind": "geo", "column": "point"}}

# Opens the shell in a fresh tab. Basemap tiles from openstreetmap.org are answered locally with a blank PNG so the
# map panes never reach the network.
_HEADER = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

async function launch() {
  return chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
}

async function openShell(browser, errors, { init } = {}) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  if (init) await page.addInitScript(init);
  await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }));
  page.on("console", (m) => { if (m.type() === "error") errors.consoleErrors.push(m.text()); });
  page.on("pageerror", (err) => errors.pageErrors.push(err?.message || String(err)));
  page.on("response", (res) => { if (res.status() >= 400) errors.badResponses.push({ status: res.status(), url: res.url() }); });
  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: cfg.readyTimeout || 15000 });
  return page;
}

const openPanes = (page, panes) => page.evaluate((p) => window.marquis.openPanes(p), panes);

// Opens an action from the topbar Actions picker; the focused table pane pre-fills the action's table.
async function menuAction(page, name) {
  await page.click("#shell-actions-btn");
  await page.waitForSelector(`#shell-modal [data-modal="actions-picker"] button[data-action="${name}"]`, { timeout: 10000 });
  const label = (await page.textContent(`#shell-modal [data-modal="actions-picker"] button[data-action="${name}"] .actions-picker-item-title`)) || "";
  await page.click(`#shell-modal [data-modal="actions-picker"] button[data-action="${name}"]`);
  await page.waitForSelector(`[data-modal="action-runner"][data-action-name="${name}"]`, { timeout: 10000 });
  return label.trim();
}

const waitMap = (page, table, unique, timeout = 20000) => page.waitForFunction(([t, u]) => {
  const m = document.querySelector(".pane-body laceleaf-map");
  return m && m.getAttribute("table") === t && m.meta && String(m.meta.unique_locations) === String(u) && Boolean(m.querySelector("canvas"));
}, [table, unique], { timeout });
const mapMetaText = async (page) => {
  await page.waitForFunction(() => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("mapped"), null, { timeout: 10000 });
  return page.evaluate(() => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").replace(/\s+/g, " ").trim());
};
const pointSelect = (page, lat, lon) => page.evaluate(([la, lo]) => {
  const m = document.querySelector(".pane-body laceleaf-map");
  m.dispatchEvent(new CustomEvent("point-select", { detail: { lat: la, lon: lo, point_count: 1, label: "" }, bubbles: true, composed: true, cancelable: true }));
}, [lat, lon]);
"""


def _errors_clean(out: dict) -> None:
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []


# ---------------------------------------------------------------------------
# Map shape: a shared location with 5,000 rows and a single-row location
# ---------------------------------------------------------------------------

_MAP_SHARED_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);
    await openPanes(page, [{ kind: "table", table: "permits_geo", as: "map" }]);
    await waitMap(page, "permits_geo", 2);
    const tabs = await page.$$eval(".pane .tabs button", (els) => els.map((b) => [b.textContent.trim(), b.getAttribute("aria-selected")]));
    const counts = await mapMetaText(page);
    const mapLoaded = await page.evaluate(() => ({ hasMapLibre: Boolean(window.maplibregl), hasCanvas: Boolean(document.querySelector(".pane-body laceleaf-map canvas")) }));

    // The 1-row Champaign location selects its row directly.
    await pointSelect(page, 40.11642, -88.243383);
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.refs.p_5000, { timeout: 10000 });
    const single = await page.evaluate(() => ({
      selbar: document.querySelector("#selbar .what")?.textContent || "",
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
    }));

    // The shared Chicago location offers a picker of its rows and selects the first.
    await pointSelect(page, 41.881832, -87.623177);
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k &&
      !document.querySelector(".pane-body .map-stack")?.hidden, cfg.refs.p_0000, { timeout: 10000 });
    const stackText = await page.evaluate(() => document.querySelector(".pane-body .map-stack")?.textContent || "");
    await page.selectOption(".pane-body .map-stack select", "102");
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.refs.p_0102, { timeout: 10000 });
    const picked = await page.evaluate(() => document.querySelector("#selbar .what")?.textContent || "");
    console.log(JSON.stringify({ ok: true, tabs, counts, mapLoaded, single, stackText, picked, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _permits_geo(rt: ShellRuntime) -> dict[str, str]:
    n_shared = 5_000
    rows = [{"id": f"p_{i:04d}", "address": "121 N LaSalle St, Chicago, IL", "point": laceleaf.Point(41.881832, -87.623177)}
            for i in range(n_shared)]
    rows.append({"id": "p_5000", "address": "102 N Neil St, Champaign, IL", "point": laceleaf.Point(40.116420, -88.243383)})
    rt.bucket.add_table("permits_geo", rows, key="id", bindings=_GEO)
    picked = ("p_0000", "p_0102", "p_5000")
    return {r["id"]: r["unit_ref"] for r in rt.bucket.sql(
        "SELECT id, unit_ref FROM permits_geo WHERE id IN (?, ?, ?)", params=list(picked)).rows()}


def test_chromium_map_pane_shared_location_and_single_point(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        refs = _permits_geo(rt)
        out = _run_pw(_MAP_SHARED_JS, {"url": srv.url, "refs": refs})

    assert out["ok"] is True
    _errors_clean(out)
    assert ["map", "true"] in out["tabs"] and ["table", "false"] in out["tabs"]
    assert out["counts"].startswith("5,001 mapped · 2 unique")
    assert out["mapLoaded"] == {"hasMapLibre": True, "hasCanvas": True}
    assert out["single"]["stackHidden"] is True and out["single"]["selbar"].startswith("permits_geo · ")
    assert "rows at this point" in out["stackText"]
    assert out["picked"].startswith("permits_geo · ") and out["picked"] != out["single"]["selbar"]


def test_chromium_map_pane_shared_location_reports_all_rows(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_MAP_SHARED_JS, {"url": srv.url, "refs": _permits_geo(rt)})
    assert out["ok"] is True
    assert out["stackText"].startswith(("5000 rows at this point", "5,000 rows at this point")), out["stackText"][:40]


# ---------------------------------------------------------------------------
# Map shape: 250,000 distinct points through vector tiles
# ---------------------------------------------------------------------------

_MAP_250K_JS = _HEADER + r"""
const webglProbe = () => {
  window.__webglCreated = 0;
  window.__webglLost = 0;
  const origGetCtx = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function(type, ...rest) {
    const ctx = origGetCtx.call(this, type, ...rest);
    if (ctx && (type === "webgl" || type === "webgl2" || type === "experimental-webgl")) {
      window.__webglCreated += 1;
      const origGetExt = ctx.getExtension.bind(ctx);
      ctx.getExtension = (name) => {
        const ext = origGetExt(name);
        if (name === "WEBGL_lose_context" && ext && !ext.__wrapped) {
          const origLose = ext.loseContext.bind(ext);
          ext.loseContext = () => { window.__webglLost += 1; return origLose(); };
          ext.__wrapped = true;
        }
        return ext;
      };
    }
    return ctx;
  };
};

(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  let maxSqlBytes = 0, mvtOkCount = 0, mvtImmutableCount = 0, maxMvtBytes = 0;
  try {
    const page = await openShell(browser, errors, { init: webglProbe });
    page.on("response", async (res) => {
      if (res.url().includes("/api/sql")) {
        try { const buf = await res.body(); if (buf.length > maxSqlBytes) maxSqlBytes = buf.length; } catch {}
      }
      if (res.url().includes(".mvt")) {
        const cc = (res.headers()["cache-control"] || "").toLowerCase();
        if (cc.includes("immutable")) mvtImmutableCount += 1;
        if (res.status() === 200) {
          mvtOkCount += 1;
          try { const buf = await res.body(); if (buf.length > maxMvtBytes) maxMvtBytes = buf.length; } catch {}
        }
      }
    });
    await openPanes(page, [{ kind: "table", table: "big_geo", as: "map" }]);
    await waitMap(page, "big_geo", cfg.expectedUnique, 45000);
    // Wait until MapLibre actually decodes and renders MVT features from /laceleaf/tables/.../tiles
    await page.waitForFunction(() => {
      const m = document.querySelector(".pane-body laceleaf-map");
      return m && (m.fallback === true || (m.queryRenderedFeatures?.() || []).length > 0);
    }, null, { timeout: 25000 });

    // Drag pan on the canvas
    const box = await page.locator(".pane-body laceleaf-map canvas").first().boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 + 120, box.y + box.height / 2 + 60, { steps: 6 });
    await page.mouse.up();
    await page.waitForTimeout(250);

    const gridState = await page.evaluate(() => {
      const m = document.querySelector(".pane-body laceleaf-map");
      const feats = m?.queryRenderedFeatures?.() || [];
      return {
        countsText: (m?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        fallback: Boolean(m?.fallback),
        renderedCount: feats.length,
        hasBins: feats.some((f) => f.is_bin === true || f.is_bin === "true"),
      };
    });

    // Zoom into z=14 -> the tile server switches to exact points (is_bin === false)
    await page.evaluate(() => document.querySelector(".pane-body laceleaf-map").zoomTo(-119.84, 30.06, 14));
    await page.waitForFunction(() => {
      const m = document.querySelector(".pane-body laceleaf-map");
      if (m?.fallback) return true;
      const feats = m?.queryRenderedFeatures?.() || [];
      return feats.length > 0 && feats.some((f) => f.is_bin === false);
    }, null, { timeout: 20000 });
    const exactState = await page.evaluate(() => {
      const feats = document.querySelector(".pane-body laceleaf-map")?.queryRenderedFeatures?.() || [];
      return { renderedCount: feats.length, exactCount: feats.filter((f) => f.is_bin === false).length };
    });

    // Switch the pane Map -> Table -> Map 4 times; each removed map releases its WebGL context
    for (let i = 0; i < 4; i++) {
      await page.click('.pane .tabs button:text-is("table")');
      await page.waitForSelector(".pane #records-table", { timeout: 15000 });
      await page.click('.pane .tabs button:text-is("map")');
      await page.waitForFunction(() => Boolean(document.querySelector(".pane-body laceleaf-map canvas")), null, { timeout: 15000 });
    }
    const webgl = await page.evaluate(() => ({ created: window.__webglCreated, lost: window.__webglLost }));
    console.log(JSON.stringify({ ok: true, maxSqlBytes, mvtOkCount, mvtImmutableCount, maxMvtBytes, gridState, exactState, webgl, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_map_250k_distinct_points(tmp_path: Path) -> None:
    n = 250_000
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        # 500 x 500 grid of distinct coordinates across the continental US
        rel = rt.bucket.sql(
            "SELECT i AS id, {'lat': (30.0 + (i // 500) * 0.03)::DOUBLE, 'lon': (-120.0 + (i % 500) * 0.08)::DOUBLE} AS point "
            f"FROM range({n}) t(i)"
        )
        rt.bucket.add_table("big_geo", rel, types={"point": "point"}, bindings=_GEO)
        out = _run_pw(_MAP_250K_JS, {"url": srv.url, "expectedUnique": n, "readyTimeout": 45000}, timeout=150.0)

    assert out["ok"] is True
    _errors_clean(out)
    assert out["maxSqlBytes"] == 0
    assert out["gridState"]["countsText"].startswith("250,000 mapped · 250,000 unique")
    if not out["gridState"]["fallback"]:
        assert out["mvtOkCount"] >= 1
        assert out["mvtImmutableCount"] >= 1
        assert 0 < out["maxMvtBytes"] < 120_000
        assert out["gridState"]["renderedCount"] >= 1
        assert out["gridState"]["hasBins"] is True
        assert out["exactState"]["exactCount"] >= 1
        assert out["webgl"]["created"] >= 5
        assert out["webgl"]["created"] - out["webgl"]["lost"] <= 1


# ---------------------------------------------------------------------------
# Action dialog from the "…" menu: secret field, Open toast, API keys modal
# ---------------------------------------------------------------------------

_ACTION_DIALOG_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  const actionPayloads = [];
  try {
    const page = await openShell(browser, errors);
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/api/actions/geocode")) actionPayloads.push(req.postData() || "");
    });
    await openPanes(page, [{ kind: "table", table: "permits", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });
    const menuLabel = await menuAction(page, "geocode");
    await page.waitForSelector("#action-field-table", { timeout: 10000 });
    const prefilledTable = await page.$eval("#action-field-table", (el) => el.value);

    await page.waitForFunction(() => {
      const sel = document.querySelector("#action-field-address_column");
      return sel && Array.from(sel.options).some((o) => o.value === "address");
    }, null, { timeout: 10000 });
    await page.selectOption("#action-field-address_column", "address");
    await page.selectOption("#action-field-provider", "geocodio");
    await page.waitForSelector("#action-field-api_key", { timeout: 5000 });
    await page.fill("#action-field-api_key", cfg.secretValue);
    await page.fill("#action-field-output_table", "permits_tagged");
    await page.waitForFunction(() => (document.querySelector("#action-scope-box")?.textContent || "").includes("10 rows"), null, { timeout: 10000 });

    // Run -> the dialog closes at once and the finished job offers to open its result
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
    await page.waitForSelector('#job-toasts .job-toast[data-status="done"] .job-open-btn', { timeout: 15000 });
    const openBtnLabel = await page.textContent('#job-toasts .job-toast[data-status="done"] .job-open-btn');
    const panesBeforeOpen = await page.evaluate(() => window.marquis.workspace().panes.map((p) => p.table || p.kind));
    await page.click('#job-toasts .job-toast[data-status="done"] .job-open-btn');
    await page.waitForFunction(() => window.marquis.workspace().panes.some((p) => p.table === "permits_tagged"), null, { timeout: 15000 });
    await page.waitForFunction(() => [...document.querySelectorAll("#table-view")].some((v) => v.dataset.table === "permits_tagged"), null, { timeout: 15000 });
    const taggedRowCount = await page.evaluate(() => {
      const v = [...document.querySelectorAll("#table-view")].find((x) => x.dataset.table === "permits_tagged");
      return v?.querySelector("#row-count")?.textContent || "";
    });

    // API keys modal lists GEOCODIO_API_KEY (value never shown), then removes it
    await page.click("#shell-secrets-btn");
    await page.waitForSelector('[data-secret-name="GEOCODIO_API_KEY"]', { timeout: 10000 });
    const secretsModalText = await page.textContent("#shell-modal");
    await page.click('[data-secret-name="GEOCODIO_API_KEY"] button');
    await page.waitForFunction(() => !document.querySelector('[data-secret-name="GEOCODIO_API_KEY"]'), null, { timeout: 10000 });

    console.log(JSON.stringify({
      ok: true, menuLabel, prefilledTable, actionPayloads, openBtnLabel: (openBtnLabel || "").trim(), panesBeforeOpen,
      taggedRowCount: (taggedRowCount || "").trim(), secretsModalText, ...errors,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""

# Stands in for the geocode child: checks the key reached the subprocess and writes the output table.
_FAKE_GEOCODE = (
    "import os\n"
    "def run(bucket, params):\n"
    "    assert os.environ.get('GEOCODIO_API_KEY'), 'missing GEOCODIO_API_KEY in subprocess env'\n"
    "    rows = bucket[params['table']].to_records(citations=False)\n"
    "    out = params['output_table']\n"
    "    tagged = [{'id': r['id'], 'addr': r[params['address_column']], 'provider': params['provider']} for r in rows]\n"
    "    bucket.add_table(out, tagged, key='id', mode='replace')\n"
    "    return {'table': out, 'rows': len(tagged)}\n"
)


def test_chromium_action_dialog_from_pane_menu_with_secret(tmp_path: Path, monkeypatch) -> None:
    secrets_file = tmp_path / "secrets.env"
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(secrets_file))
    secret_val = "top-secret-xyz-99"

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.bucket.add_table(
            "permits",
            pa.table({"id": [f"r{i}" for i in range(10)], "address": [f"{100 + i} Main St" for i in range(10)]}),
            key="id",
        )
        fake_action(rt, "geocode", _FAKE_GEOCODE)
        out = _run_pw(_ACTION_DIALOG_JS, {"url": srv.url, "secretValue": secret_val})
        tagged = rt.bucket["permits_tagged"].count()

    assert out["ok"] is True
    _errors_clean(out)
    assert out["menuLabel"] == "Geocode addresses"
    assert out["prefilledTable"] == "permits"
    # The secret value never appears in the action POST payload or the API keys modal text
    assert len(out["actionPayloads"]) == 1
    assert secret_val not in out["actionPayloads"][0]
    assert secret_val not in (out["secretsModalText"] or "")
    assert out["openBtnLabel"] == "Open permits_tagged"
    assert "10 rows" in out["taggedRowCount"]
    assert tagged == 10
    assert (secrets_file.stat().st_mode & 0o777) == 0o600


# ---------------------------------------------------------------------------
# Geocode from the "…" menu writes a Point column; Open Map shows it in the pane's map shape
# ---------------------------------------------------------------------------

class _PhotonStub(http.server.BaseHTTPRequestHandler):
    coords = {
        "121 n lasalle st, chicago, il": (-87.623177, 41.881832),
        "102 n neil st, champaign, il": (-88.243383, 40.116420),
    }
    hits: list[str] = []

    def do_GET(self) -> None:
        q = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0].strip().lower()
        self.hits.append(q)
        lon_lat = self.coords.get(q)
        feats = ([{"type": "Feature", "geometry": {"type": "Point", "coordinates": list(lon_lat)}, "properties": {"name": q}}]
                 if lon_lat else [])
        body = json.dumps({"type": "FeatureCollection", "features": feats}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def _permits_with_flags(rt: ShellRuntime) -> None:
    rt.bucket.add_table(
        "permits",
        pa.table({
            "id": ["p1", "p2", "p3", "p4", "p5"],
            "address": [
                "121 N LaSalle St, Chicago, IL",
                "102 N Neil St, Champaign, IL",
                "999 Unflagged Ave, Peoria, IL",
                "888 Unflagged Rd, Decatur, IL",
                "777 Unflagged Ln, Rockford, IL",
            ],
        }),
        key="id",
    )
    rows = rt.bucket["permits"].to_records(citations=False)
    rt.bucket.add_table(
        "review_flags",
        [{"table_name": "permits", "record_id": rows[i]["unit_ref"], "status": "flagged", "note": "check"} for i in (0, 1)],
        key=["table_name", "record_id"],
    )


_GEOCODE_TO_MAP_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);
    await openPanes(page, [{ kind: "table", table: "permits", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });
    await menuAction(page, "geocode");
    await page.waitForFunction(() => (document.querySelector("#action-scope-box")?.textContent || "").includes("5 rows"), null, { timeout: 10000 });
    await page.selectOption("#action-field-address_column", "address");
    await page.selectOption("#action-field-provider", "photon");
    await page.waitForSelector("#action-field-base_url", { timeout: 5000 });
    await page.fill("#action-field-base_url", cfg.photonUrl);
    await page.fill("#action-field-output_table", "permits_geo");
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
    await page.waitForSelector('#job-toasts .job-toast[data-status="done"] .job-open-btn', { timeout: 20000 });
    const openBtnLabel = (await page.textContent('#job-toasts .job-toast[data-status="done"] .job-open-btn') || "").trim();
    await page.click('#job-toasts .job-toast[data-status="done"] .job-open-btn');
    await waitMap(page, "permits_geo", 2);
    const counts = await mapMetaText(page);
    const spec = await page.evaluate(() => window.marquis.workspace().panes.find((p) => p.table === "permits_geo") || null);
    await pointSelect(page, 40.11642, -88.243383);
    await page.waitForFunction(() => window.marquis.workspace().selection?.table === "permits_geo", null, { timeout: 10000 });
    const selection = await page.evaluate(() => window.marquis.workspace().selection);
    console.log(JSON.stringify({ ok: true, openBtnLabel, counts, spec, selection, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_geocode_from_pane_menu_to_map(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    _PhotonStub.hits = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PhotonStub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
            _permits_with_flags(rt)
            out = _run_pw(_GEOCODE_TO_MAP_JS, {"url": srv.url, "photonUrl": f"http://127.0.0.1:{httpd.server_port}"})
            point_types = rt.bucket.sql("SELECT DISTINCT typeof(point) AS t FROM permits_geo").rows()
            bindings = rt.get_state()["tables"]["permits_geo"].get("bindings")
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert out["ok"] is True
    _errors_clean(out)
    assert out["openBtnLabel"] == "Open Map"
    assert out["counts"].startswith("2 mapped · 2 unique")
    assert out["spec"]["kind"] == "table" and out["spec"]["as"] == "map"
    assert out["selection"]["table"] == "permits_geo"
    assert sorted(_PhotonStub.hits) == sorted(a.lower() for a in [
        "121 N LaSalle St, Chicago, IL", "102 N Neil St, Champaign, IL", "999 Unflagged Ave, Peoria, IL",
        "888 Unflagged Rd, Decatur, IL", "777 Unflagged Ln, Rockford, IL"])
    assert point_types == [{"t": "STRUCT(lat DOUBLE, lon DOUBLE)"}]
    assert any(b.get("kind") == "geo" and b.get("column") == "point" for b in (bindings or {}).values())


# ---------------------------------------------------------------------------
# A table pane's review filter scopes the action it opens
# ---------------------------------------------------------------------------

_REVIEW_SCOPE_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  const actionPosts = [];
  try {
    const page = await openShell(browser, errors);
    await page.route("**/api/actions/*?background=1", async (route) => {
      actionPosts.push(JSON.parse(route.request().postData() || "{}"));
      await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify({ id: "stub-job", name: "stub", status: "running" }) });
    });
    await openPanes(page, [{ kind: "table", table: "permits", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });

    // Verified shows 0 rows: Run is disabled on the empty filtered scope
    await page.selectOption("#review-filter select", "verified");
    await page.waitForFunction(() => (document.querySelector("#row-count")?.textContent || "").startsWith("0 "), null, { timeout: 10000 });
    await menuAction(page, "geocode");
    await page.waitForFunction(() => (document.querySelector("#action-scope-box")?.textContent || "").includes("0 verified"), null, { timeout: 10000 });
    const emptyFilterRunDisabled = await page.isDisabled("#action-run-btn");
    await page.keyboard.press("Escape");

    // Flagged shows 2 of 5 rows: Find is scoped to them, and switching the table resets the scope to all rows
    await page.selectOption("#review-filter select", "flagged");
    await page.waitForFunction(() => (document.querySelector("#row-count")?.textContent || "").startsWith("2 "), null, { timeout: 10000 });
    await menuAction(page, "find");
    await page.waitForFunction(() => (document.querySelector("#action-scope-box")?.textContent || "").includes("2 flagged"), null, { timeout: 10000 });
    await page.selectOption("#action-field-table", "other");
    await page.waitForFunction(() => (document.querySelector("#action-scope-box")?.textContent || "").includes('3 rows of "other"'), null, { timeout: 10000 });
    const otherScopeText = await page.textContent("#action-scope-box");
    const otherHasRadio = await page.evaluate(() => Boolean(document.querySelector('input[name="__scope_review"]')));
    await page.fill("#action-field-what", "needle");
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
    console.log(JSON.stringify({ ok: true, emptyFilterRunDisabled, otherScopeText, otherHasRadio, actionPosts, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_pane_review_filter_scopes_menu_action(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _permits_with_flags(rt)
        rt.bucket.add_table("other", pa.table({"id": ["o1", "o2", "o3"], "address": ["1 First", "2 Second", "3 Third"]}), key="id")
        out = _run_pw(_REVIEW_SCOPE_JS, {"url": srv.url})

    assert out["ok"] is True
    _errors_clean(out)
    assert out["emptyFilterRunDisabled"] is True
    assert out["otherHasRadio"] is False
    assert "flagged" not in out["otherScopeText"].lower()
    params = out["actionPosts"][0].get("params", out["actionPosts"][0])
    assert params["table"] == "other" and params["review"] == "all"


# ---------------------------------------------------------------------------
# Action dialog regressions: wide column search, configured keys never re-saved
# ---------------------------------------------------------------------------

_DIALOG_REGRESSIONS_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  const actionPosts = [];
  const secretPosts = [];
  try {
    const page = await openShell(browser, errors);
    await page.route("**/api/actions/*?background=1", async (route) => {
      actionPosts.push(JSON.parse(route.request().postData() || "{}"));
      await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify({ id: "stub-job", name: "stub", status: "running" }) });
    });
    await page.route("**/api/secrets", async (route) => {
      if (route.request().method() === "POST") secretPosts.push(JSON.parse(route.request().postData() || "{}"));
      await route.continue();
    });

    // A column picked beyond the first 50 stays selected after the column search is cleared
    await openPanes(page, [{ kind: "table", table: "wide_tbl", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });
    await menuAction(page, "geocode");
    await page.waitForSelector('input[placeholder="Search columns…"]', { timeout: 10000 });
    await page.fill('input[placeholder="Search columns…"]', "col_55");
    await page.waitForFunction(() => Array.from(document.querySelectorAll("#action-field-address_column option")).some((o) => o.value === "col_55"), null, { timeout: 10000 });
    await page.selectOption("#action-field-address_column", "col_55");
    await page.fill('input[placeholder="Search columns…"]', "");
    await page.waitForTimeout(300);
    const wideColSelected = await page.$eval("#action-field-address_column", (el) => el.value);
    await page.keyboard.press("Escape");

    // Configured provider: Replace key -> type a draft -> Keep saved key -> Run -> no secret POST
    await openPanes(page, [{ kind: "table", table: "permits", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });
    await menuAction(page, "geocode");
    await page.waitForSelector("#action-field-provider", { timeout: 10000 });
    await page.selectOption("#action-field-address_column", "address");
    await page.selectOption("#action-field-provider", "google");
    await page.waitForSelector('[data-secret-configured="GOOGLE_MAPS_API_KEY"]', { timeout: 10000 });
    await page.click('[data-secret-toggle="GOOGLE_MAPS_API_KEY"]');
    await page.waitForSelector("#action-field-api_key", { timeout: 5000 });
    await page.fill("#action-field-api_key", "dummy-cancelled-draft");
    await page.click('[data-secret-toggle="GOOGLE_MAPS_API_KEY"]');
    await page.waitForFunction(() => !document.querySelector("#action-field-api_key"), null, { timeout: 5000 });
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });

    // Unconfigured Geocodio draft -> switch to configured Google -> Run -> no secret POST
    await menuAction(page, "geocode");
    await page.waitForSelector("#action-field-provider", { timeout: 10000 });
    await page.selectOption("#action-field-address_column", "address");
    await page.selectOption("#action-field-provider", "geocodio");
    await page.waitForSelector("#action-field-api_key", { timeout: 10000 });
    await page.fill("#action-field-api_key", "dummy-geocodio-draft-never-save-to-google");
    await page.selectOption("#action-field-provider", "google");
    await page.waitForSelector('[data-secret-configured="GOOGLE_MAPS_API_KEY"]', { timeout: 5000 });
    await page.waitForFunction(() => !document.querySelector("#action-field-api_key"), null, { timeout: 5000 });
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
    console.log(JSON.stringify({ ok: true, wideColSelected, actionPosts, secretPosts, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_action_dialog_regressions(tmp_path: Path, monkeypatch) -> None:
    from marquis import secrets as secrets_mod

    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    secrets_mod.save("GOOGLE_MAPS_API_KEY", "dummy-saved-google-key")
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.bucket.add_table("permits", pa.table({"id": ["p1", "p2"], "address": ["100 Main St", "200 Oak Ave"]}), key="id")
        wide_cols = {"id": ["w1"]}
        for i in range(60):
            wide_cols[f"col_{i:02d}"] = [f"v{i}"]
        rt.bucket.add_table("wide_tbl", pa.table(wide_cols), key="id")
        out = _run_pw(_DIALOG_REGRESSIONS_JS, {"url": srv.url})

    assert out["ok"] is True
    _errors_clean(out)
    assert out["wideColSelected"] == "col_55"
    assert len(out["actionPosts"]) == 2
    assert all(p["params"]["provider"] == "google" for p in out["actionPosts"])
    assert out["secretPosts"] == []
    assert secrets_mod.load().get("GOOGLE_MAPS_API_KEY") == "dummy-saved-google-key"
    assert "GEOCODIO_API_KEY" not in secrets_mod.load()


# ---------------------------------------------------------------------------
# Find with "Selected files" and none picked cannot run
# ---------------------------------------------------------------------------

_FIND_EMPTY_FILES_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  const actionPosts = [];
  try {
    const page = await openShell(browser, errors);
    await page.route("**/api/actions/*?background=1", async (route) => {
      actionPosts.push(JSON.parse(route.request().postData() || "{}"));
      await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify({ id: "stub-find-job", job_id: "stub-find-job", name: "find", status: "running" }) });
    });
    // A search pane has no table, so Find offers its Documents field.
    await openPanes(page, [{ kind: "search" }]);
    await page.waitForSelector(".pane #search-form", { timeout: 15000 });
    await menuAction(page, "find");
    await page.waitForSelector("#action-field-what", { timeout: 10000 });
    await page.fill("#action-field-what", "harbor");
    await page.click('input[name="action-field-files-mode"][value="pick"]');
    await page.waitForFunction(() => document.querySelectorAll('.shell-files-box input[type="checkbox"]').length === 2, null, { timeout: 10000 });
    const runDisabledWhenZero = await page.isDisabled("#action-run-btn");
    // A programmatic submit with 0 files selected is rejected with a clear error and no POST
    await page.evaluate(() => {
      document.querySelector('[data-modal="action-runner"]').dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
    });
    await page.waitForSelector("#action-modal-error", { timeout: 5000 });
    const zeroFilesError = ((await page.textContent("#action-modal-error")) || "").trim();
    const postsAfterZeroSubmit = actionPosts.length;
    await page.locator(".shell-files-box label.shell-scope-radio", { hasText: "alpha.pdf" }).locator('input[type="checkbox"]').check();
    await page.waitForFunction(() => !document.querySelector("#action-run-btn")?.disabled, null, { timeout: 5000 });
    const runDisabledAfterPick = await page.isDisabled("#action-run-btn");
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
    console.log(JSON.stringify({ ok: true, runDisabledWhenZero, zeroFilesError, postsAfterZeroSubmit, runDisabledAfterPick, actionPosts, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _two_pdfs(tmp_path: Path, rt: ShellRuntime, a_text: str, b_text: str) -> None:
    alpha, beta = tmp_path / "alpha.pdf", tmp_path / "beta.pdf"
    alpha.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 14, "F1", a_text, (0.1, 0.1, 0.1))]}]))
    beta.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 14, "F1", b_text, (0.1, 0.1, 0.1))]}]))
    rt.upload_files([alpha, beta])
    wait_for_text_reading(rt)


def test_chromium_find_empty_selected_files(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _two_pdfs(tmp_path, rt, "Harbor harbor harbor alpha docket", "Harbor beta inspection memo")
        out = _run_pw(_FIND_EMPTY_FILES_JS, {"url": srv.url})

    assert out["ok"] is True
    _errors_clean(out)
    assert out["runDisabledWhenZero"] is True
    assert "Pick at least one file" in out["zeroFilesError"]
    assert out["postsAfterZeroSubmit"] == 0
    assert out["runDisabledAfterPick"] is False
    assert len(out["actionPosts"]) == 1
    params = out["actionPosts"][0].get("params", {})
    assert params.get("what") == "harbor"
    assert params.get("files") == ["alpha.pdf"]


# ---------------------------------------------------------------------------
# Small fixes: Laceleaf error format, map zoom across data_changed, a late action-start error after Escape
# ---------------------------------------------------------------------------

_SMALL_FIXES_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);

    // apiJson reads Laceleaf's nested {"error": {"code", "message"}} format
    const laceleafErr = await page.evaluate(async () => {
      const api = await import("/shell/api.js");
      try {
        await api.apiJson("/laceleaf/tables/nope/tiles/points?lat=0&lon=0", { label: "Tiles" });
        return { ok: true };
      } catch (err) {
        return { ok: false, message: err.message, status: err.status, code: err.code || null };
      }
    });
    errors.badResponses = errors.badResponses.filter((r) => !r.url.includes("/laceleaf/tables/nope/"));
    errors.consoleErrors = errors.consoleErrors.filter((t) => !t.includes("404"));

    // 7. Escape during "Starting..." still surfaces a late action-start error as a chat note
    await page.route("**/api/actions/find?background=1", async (route) => {
      await new Promise((r) => setTimeout(r, 150));
      await route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ ok: false, error: "boom after escape" }) });
    });
    await openPanes(page, [{ kind: "table", table: "permits_geo", as: "table" }]);
    await page.waitForSelector(".pane #records-table .tt-row", { timeout: 15000 });
    await menuAction(page, "find");
    await page.waitForSelector("#action-field-what", { timeout: 10000 });
    await page.fill("#action-field-what", "harbor");
    await page.click("#action-run-btn");
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => Array.from(document.querySelectorAll('#chat-log .chat-note[data-kind="error"] .chat-reply')).some((n) => (n.textContent || "").includes("boom after escape")), null, { timeout: 10000 });
    const escapeErrorText = await page.evaluate(() => Array.from(document.querySelectorAll('#chat-log .chat-note[data-kind="error"] .chat-reply')).map((n) => n.textContent || "").join("\n"));
    errors.badResponses = errors.badResponses.filter((r) => !r.url.includes("/api/actions/find"));
    errors.consoleErrors = errors.consoleErrors.filter((t) => !t.includes("500"));
    console.log(JSON.stringify({ ok: true, laceleafErr, escapeErrorText: escapeErrorText.trim(), ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _small_geo(rt: ShellRuntime) -> None:
    rt.bucket.add_table(
        "permits_geo",
        [{"id": "a", "address": "100 N State St", "point": laceleaf.Point(41.8832, -87.6278)},
         {"id": "b", "address": "200 S Michigan Ave", "point": laceleaf.Point(41.8796, -87.6244)}],
        key="id", bindings=_GEO,
    )


def test_chromium_laceleaf_error_format_and_late_action_error(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _small_geo(rt)
        out = _run_pw(_SMALL_FIXES_JS, {"url": srv.url}, timeout=60.0)

    assert out["ok"] is True
    _errors_clean(out)
    assert out["laceleafErr"]["ok"] is False
    assert out["laceleafErr"]["status"] == 404
    assert "[object Object]" not in out["laceleafErr"]["message"]
    assert "nope" in out["laceleafErr"]["message"].lower() or "table" in out["laceleafErr"]["message"].lower()
    assert "boom after escape" in out["escapeErrorText"]


_MAP_ZOOM_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);
    await openPanes(page, [{ kind: "table", table: "permits_geo", as: "map" }]);
    await waitMap(page, "permits_geo", 2);
    await page.waitForFunction(() => {
      const el = document.querySelector(".pane-body laceleaf-map");
      return Boolean(el?.fallback) || Boolean(el?._map?.loaded());
    }, null, { timeout: 20000 });
    const zoomInfo = await page.evaluate(() => {
      const el = document.querySelector(".pane-body laceleaf-map");
      el.dataset.probe = "first";
      const map = el?._map;
      if (!map) return { fallback: true };
      map.jumpTo({ center: [-87.6298, 41.8781], zoom: 10 });
      return { fallback: false, before: map.getZoom() };
    });
    // Updating source groups publishes data_changed without changing permits_geo rows
    await page.evaluate(() => fetch("/api/groups", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_kind: "table", item_name: "permits_geo", group_name: "watched" }),
    }));
    await page.waitForTimeout(600);
    const after = await page.evaluate(() => {
      const el = document.querySelector(".pane-body laceleaf-map");
      return { sameElement: el?.dataset.probe === "first", zoom: el?._map ? el._map.getZoom() : null };
    });
    console.log(JSON.stringify({ ok: true, zoomInfo, after, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_map_pane_keeps_zoom_across_data_changed(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _small_geo(rt)
        out = _run_pw(_MAP_ZOOM_JS, {"url": srv.url}, timeout=60.0)

    assert out["ok"] is True
    _errors_clean(out)
    assert out["after"]["sameElement"] is True
    if not out["zoomInfo"]["fallback"]:
        assert abs(out["after"]["zoom"] - out["zoomInfo"]["before"]) < 0.05


# ---------------------------------------------------------------------------
# OCR pages dialog and failure-toast dedup
# ---------------------------------------------------------------------------

_OCR_DIALOG_AND_JOB_PILLS_JS = _HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  const actionPosts = [];
  try {
    const page = await openShell(browser, errors);
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/api/actions/read_pages")) actionPosts.push(JSON.parse(req.postData() || "{}"));
    });
    await openPanes(page, [{ kind: "search" }]);
    await page.waitForSelector(".pane #search-form", { timeout: 15000 });

    // 1. OCR pages: no duplicate blank option; pages="all" forces picking files
    const cardTitle = await menuAction(page, "read_pages");
    await page.waitForSelector('#action-field-pages option[value="all"]', { state: "attached", timeout: 10000 });
    const pageOptions = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#action-field-pages option")).map((o) => ({ value: o.value, label: o.textContent.trim() })));
    await page.selectOption("#action-field-pages", "all");
    await page.waitForSelector('.shell-files-box input[type="checkbox"]', { timeout: 10000 });
    const forcedPickState = await page.evaluate(() => ({
      allRadioDisabled: Boolean(document.querySelector('input[name="action-field-files-mode"][value="all"]')?.disabled),
      pickChecked: Boolean(document.querySelector('input[name="action-field-files-mode"][value="pick"]')?.checked),
      runDisabled: Boolean(document.querySelector("#action-run-btn")?.disabled),
    }));
    await page.evaluate(() => document.querySelector('[data-modal="action-runner"]')?.dispatchEvent(new Event("submit", { cancelable: true })));
    await page.waitForSelector("#action-modal-error", { timeout: 5000 });
    const zeroPosts = actionPosts.length;
    await page.locator(".shell-files-box label", { hasText: "alpha.pdf" }).locator("input").check();
    await page.waitForFunction(() => !document.querySelector("#action-run-btn")?.disabled, null, { timeout: 5000 });
    await page.click("#action-run-btn");
    await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });

    // 2. Three failures of one action show one failure toast (the latest); a later success clears it
    for (let i = 1; i <= 3; i += 1) {
      await page.evaluate((n) => fetch("/api/actions/flaky_retry", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: { attempt: n } }),
      }).catch(() => {}), i);
    }
    await page.waitForFunction(() =>
      document.querySelectorAll('#job-toasts .job-toast[data-status="error"]').length === 1 &&
      (document.querySelector('#job-toasts .job-toast[data-status="error"]')?.textContent || "").includes("attempt 3"),
      null, { timeout: 10000 });
    const errorPillCountAfter3Fails = await page.locator('#job-toasts .job-toast[data-status="error"]').count();
    const errorPillText = await page.textContent('#job-toasts .job-toast[data-status="error"]');
    await page.evaluate(() => fetch("/api/actions/flaky_retry", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: { attempt: 4, ok: true } }),
    }));
    await page.waitForFunction(() => document.querySelectorAll('#job-toasts .job-toast[data-status="error"]').length === 0, null, { timeout: 10000 });
    const errorPillCountAfterSuccess = await page.locator('#job-toasts .job-toast[data-status="error"]').count();
    console.log(JSON.stringify({
      ok: true, cardTitle, pageOptions, forcedPickState, zeroPosts, actionPosts, errorPillCountAfter3Fails,
      errorPillText: (errorPillText || "").trim(), errorPillCountAfterSuccess, pageErrors: errors.pageErrors,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_read_pages_dialog_and_job_pill_dedup(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _two_pdfs(tmp_path, rt, "Alpha text", "Beta text")
        fake_action(
            rt, "flaky_retry",
            'def run(bucket, params):\n'
            '    if params.get("ok"):\n'
            '        return {"ok": True}\n'
            '    raise RuntimeError(f"boom attempt {params.get(\'attempt\')}")\n',
        )
        out = _run_pw(_OCR_DIALOG_AND_JOB_PILLS_JS, {"url": srv.url}, timeout=60.0)

    assert out["ok"] is True
    assert out["pageErrors"] == []
    assert "OCR pages" in out["cardTitle"]
    assert [o["value"] for o in out["pageOptions"]] == ["", "pending", "all"]
    assert out["forcedPickState"] == {"allRadioDisabled": True, "pickChecked": True, "runDisabled": True}
    assert out["zeroPosts"] == 0
    assert len(out["actionPosts"]) == 1
    assert out["actionPosts"][0].get("params") == {"files": ["alpha.pdf"], "pages": "all"}
    assert out["errorPillCountAfter3Fails"] == 1
    assert "attempt 3" in out["errorPillText"]
    assert out["errorPillCountAfterSuccess"] == 0


def test_map_1m_distinct_points_vector_tiles_and_project_switch_cache(tmp_path: Path) -> None:
    """Verify mounted /laceleaf MVT tiles stay tiny/fast on 1M distinct locations and bust cache across reopened projects."""
    import time
    from urllib.request import urlopen

    with ShellRuntime(tmp_path / "proj_1m") as rt, ShellServer(rt) as srv:
        rel = rt.bucket.sql(
            """SELECT i AS id,
                      30.0 + (i // 1000) * 0.015 AS lat,
                      -120.0 + (i % 1000) * 0.04 AS lon
               FROM range(1000000) t(i)"""
        )
        rt.bucket.add_table("million_geo", rel)
        base = srv.url.rstrip("/")
        t0 = time.monotonic()
        meta = json.loads(urlopen(f"{base}/laceleaf/tables/million_geo/tiles/meta").read())
        with urlopen(f"{base}/laceleaf/tables/million_geo/tiles/3/1/3.mvt?v={meta['tile_version']}") as resp:
            tile_bytes = resp.read()
            cc1 = resp.headers.get("Cache-Control", "")
        cold_s = time.monotonic() - t0
        t1 = time.monotonic()
        with urlopen(f"{base}/laceleaf/tables/million_geo/tiles/3/1/3.mvt?v={meta['tile_version']}") as resp2:
            tile_cached = resp2.read()
            cc2 = resp2.headers.get("Cache-Control", "")
        warm_s = time.monotonic() - t1

    assert meta["mapped_rows"] == 1_000_000
    assert meta["unique_locations"] == 1_000_000
    assert len(meta["top_locations"]) == 20
    assert 0 < len(tile_bytes) < 100_000
    assert tile_bytes == tile_cached
    assert "immutable" in cc1 and "immutable" in cc2
    assert cold_s < 5.0 and warm_s < 0.25

    # Same-port project switch test (#16969): same table name & revision, different coordinates
    with ShellRuntime(tmp_path / "proj_a") as rta:
        rta.bucket.add_table("parcels", pa.table({"id": ["a1"], "lat": [41.88], "lon": [-87.62]}), key="id")
        with ShellServer(rta, port=0) as srva:
            port = srva.port
            base_a = srva.url.rstrip("/")
            meta_a = json.loads(urlopen(f"{base_a}/laceleaf/tables/parcels/tiles/meta").read())
            with urlopen(f"{base_a}/laceleaf/tables/parcels/tiles/0/0/0.mvt?v={meta_a['tile_version']}") as resp_a:
                bytes_a = resp_a.read()
                cc_a = resp_a.headers.get("Cache-Control", "")

    with ShellRuntime(tmp_path / "proj_b") as rtb:
        rtb.bucket.add_table("parcels", pa.table({"id": ["b1"], "lat": [25.76], "lon": [-80.19]}), key="id")
        with ShellServer(rtb, port=port) as srvb:
            base_b = srvb.url.rstrip("/")
            meta_b = json.loads(urlopen(f"{base_b}/laceleaf/tables/parcels/tiles/meta").read())
            # Request with Project A's stale token -> MUST NOT be cached immutable, MUST return Project B's tile
            with urlopen(f"{base_b}/laceleaf/tables/parcels/tiles/0/0/0.mvt?v={meta_a['tile_version']}") as resp_stale:
                bytes_b_stale = resp_stale.read()
                cc_stale = resp_stale.headers.get("Cache-Control", "")
            with urlopen(f"{base_b}/laceleaf/tables/parcels/tiles/0/0/0.mvt?v={meta_b['tile_version']}") as resp_b:
                bytes_b = resp_b.read()
                cc_b = resp_b.headers.get("Cache-Control", "")

    assert meta_a["tile_version"] != meta_b["tile_version"]
    assert "immutable" in cc_a
    assert "immutable" in cc_b
    assert "no-cache" in cc_stale and "immutable" not in cc_stale
    assert bytes_a != bytes_b
    assert bytes_b_stale == bytes_b



_JOB_TOASTS_E2E_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const pageErrors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // 1. Determinate progress toast (35/105 pages, scoped to alpha.pdf) + indeterminate toast (total=0)
    await page.evaluate((u) => fetch(`${u}/emit-running`).then((r) => r.json()), cfg.ctrl);
    await page.waitForFunction(() =>
      document.querySelectorAll('#job-toasts .job-toast[data-status="running"]').length === 2,
      null, { timeout: 10000 }
    );

    const runningSnap = await page.evaluate(() => {
      const ocr = document.querySelector('#job-toasts .job-toast[data-job-id="job_ocr_1"]');
      const ext = document.querySelector('#job-toasts .job-toast[data-job-id="job_ext_1"]');
      return {
        ocrTitle: ocr?.querySelector(".job-toast-title")?.textContent?.trim(),
        ocrScope: ocr?.querySelector(".job-toast-scope")?.textContent?.trim(),
        ocrDetail: ocr?.querySelector(".job-toast-detail")?.textContent?.trim(),
        ocrValNow: ocr?.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow"),
        ocrWidth: ocr?.querySelector(".job-toast-fill")?.style?.width,
        ocrHasStop: Boolean(ocr?.querySelector("[data-stop-job]")),
        ocrElapsed: ocr?.querySelector(".job-toast-elapsed")?.textContent?.trim(),
        extTitle: ext?.querySelector(".job-toast-title")?.textContent?.trim(),
        extIndeterminate: Boolean(ext?.querySelector(".job-toast-fill.is-indeterminate")),
        extDetail: ext?.querySelector(".job-toast-detail")?.textContent?.trim(),
      };
    });

    // Change the panes -> persistent toasts stay visible
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "letter_metadata", as: "table" }, { kind: "search" }]));
    await page.waitForSelector(".pane #table-view", { timeout: 10000 });
    const countOnTable = await page.locator('#job-toasts .job-toast[data-status="running"]').count();

    // 2. Finish job_ext_1 with 0 rows in letter_metadata + fail job_ocr_1
    await page.evaluate((u) => fetch(`${u}/emit-finish`).then((r) => r.json()), cfg.ctrl);
    await page.waitForFunction(() =>
      document.querySelector('#job-toasts .job-toast[data-job-id="job_ext_1"][data-status="done"]') &&
      document.querySelector('#job-toasts .job-toast[data-job-id="job_ocr_1"][data-status="error"]'),
      null, { timeout: 10000 }
    );
    const finishSnap = await page.evaluate(() => ({
      extDetail: document.querySelector('#job-toasts .job-toast[data-job-id="job_ext_1"] .job-toast-detail')?.textContent?.trim(),
      extOpenLabel: document.querySelector('#job-toasts .job-toast[data-job-id="job_ext_1"] .job-open-btn')?.textContent?.trim(),
      ocrErr: document.querySelector('#job-toasts .job-toast[data-job-id="job_ocr_1"] .job-toast-detail')?.textContent?.trim(),
    }));

    // 3. Dismiss both toasts -> container hides
    await page.click('#job-toasts .job-toast[data-job-id="job_ext_1"] [data-dismiss-job]');
    await page.click('#job-toasts .job-toast[data-job-id="job_ocr_1"] [data-dismiss-job]');
    await page.waitForFunction(() => document.querySelector("#job-toasts")?.hidden === true, null, { timeout: 10000 });
    const hiddenAfterDismiss = await page.evaluate(() => Boolean(document.querySelector("#job-toasts")?.hidden));

    console.log(JSON.stringify({
      ok: true,
      runningSnap,
      countOnTable,
      finishSnap,
      hiddenAfterDismiss,
      pageErrors,
    }));
  } finally {
    await browser.close();
  }
})();
"""


def _run_job_toasts(tmp_path: Path) -> dict:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.bucket.add_table("letter_metadata", pa.table({"id": pa.array([], type=pa.string())}), key="id")

        class _CtrlHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/emit-running":
                    rt.events.publish("job_updated", {
                        "id": "job_ocr_1",
                        "job_id": "job_ocr_1",
                        "action": "read_pages",
                        "status": "running",
                        "done": 35,
                        "total": 105,
                        "files": ["alpha.pdf"],
                        "started_at": 1700000000.0,
                        "finished_at": None,
                    })
                    rt.events.publish("job_updated", {
                        "id": "job_ext_1",
                        "job_id": "job_ext_1",
                        "action": "extract_fields",
                        "status": "running",
                        "done": 0,
                        "total": 0,
                        "files": None,
                        "started_at": 1700000001.0,
                        "finished_at": None,
                    })
                elif self.path == "/emit-finish":
                    rt.events.publish("job_updated", {
                        "id": "job_ext_1",
                        "job_id": "job_ext_1",
                        "action": "extract_fields",
                        "status": "done",
                        "done": 10,
                        "total": 10,
                        "rows": 0,
                        "failed": 0,
                        "message": "No values matched",
                        "table": "letter_metadata",
                        "started_at": 1700000001.0,
                        "finished_at": 1700000012.0,
                    })
                    rt.events.publish("job_updated", {
                        "id": "job_ocr_1",
                        "job_id": "job_ocr_1",
                        "action": "read_pages",
                        "status": "error",
                        "done": 35,
                        "total": 105,
                        "error": "All 105 attempted unit(s) failed: missing GEMINI_API_KEY",
                        "started_at": 1700000000.0,
                        "finished_at": 1700000014.0,
                    })
                payload = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                return

        ctrl = http.server.HTTPServer(("127.0.0.1", 0), _CtrlHandler)
        threading.Thread(target=ctrl.serve_forever, daemon=True).start()
        try:
            out = _run_pw(
                _JOB_TOASTS_E2E_JS,
                {"url": srv.url, "ctrl": f"http://127.0.0.1:{ctrl.server_port}"},
                timeout=60.0,
            )
        finally:
            ctrl.shutdown()
            ctrl.server_close()

    return out


def test_chromium_job_progress_toasts(tmp_path: Path) -> None:
    out = _run_job_toasts(tmp_path)
    assert out["ok"] is True
    assert out["pageErrors"] == []
    assert out["runningSnap"]["ocrTitle"] == "OCR pages"
    assert out["runningSnap"]["ocrScope"] == "alpha.pdf"
    assert out["runningSnap"]["ocrDetail"] == "35 / 105 pages (33%)"
    assert out["runningSnap"]["ocrValNow"] == "33"
    assert out["runningSnap"]["ocrWidth"] == "33%"
    assert out["runningSnap"]["ocrHasStop"] is True
    assert out["runningSnap"]["ocrElapsed"]
    assert out["runningSnap"]["extIndeterminate"] is True
    assert out["countOnTable"] == 2
    assert out["finishSnap"]["extDetail"] == "0 rows in letter_metadata · No values matched"
    # 0 rows: the toast explains via its message and offers nothing to open.
    assert out["finishSnap"].get("extOpenLabel") is None
    assert "missing GEMINI_API_KEY" in out["finishSnap"]["ocrErr"]
    assert out["hiddenAfterDismiss"] is True


def test_chromium_job_toast_titles_extract_fields(tmp_path: Path) -> None:
    out = _run_job_toasts(tmp_path)
    assert out["runningSnap"]["extTitle"] == "Extract fields"
