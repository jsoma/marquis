"""Filtered map endpoints (`/api/tables/{name}/tiles/*`) and real-Chromium E2E tests."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

import laceleaf
from starlette.testclient import TestClient

from browser_helpers import _run_pw
from marquis.server import ShellRuntime, ShellServer, create_app

_CAPITALS = [
    ("Iceland", "Reykjavik", 64.1466, -21.9426),
    ("Japan", "Tokyo", 35.6762, 139.6503),
    ("Brazil", "Brasilia", -15.7939, -47.8828),
    ("Kenya", "Nairobi", -1.2921, 36.8219),
]

_SHARED_CHICAGO = (41.881832, -87.623177)
_CHAMPAIGN = (40.116420, -88.243383)


def _seed_capitals(rt: ShellRuntime) -> None:
    rt.bucket.add_table(
        "geo_sites",
        [
            {"country": country, "capital": capital, "location": laceleaf.Point(lat, lon)}
            for country, capital, lat, lon in _CAPITALS
        ],
        key="country",
        types={"location": laceleaf.Point},
    )
    rt.bucket.set_bindings("geo_sites", {"geo": {"kind": "geo", "column": "location"}})


def _seed_shared_fixture(rt: ShellRuntime) -> dict[str, str]:
    rows = [
        {
            "id": "row_a_chi",
            "category": "cat_a",
            "label": "Alpha Chicago",
            "point": laceleaf.Point(*_SHARED_CHICAGO),
        },
        {
            "id": "row_b_chi",
            "category": "cat_b",
            "label": "Beta Chicago",
            "point": laceleaf.Point(*_SHARED_CHICAGO),
        },
        {
            "id": "row_a_chm",
            "category": "cat_a",
            "label": "Alpha Champaign",
            "point": laceleaf.Point(*_CHAMPAIGN),
        },
    ]
    rt.bucket.add_table("shared_sites", rows, key="id", types={"point": laceleaf.Point})
    rt.bucket.set_bindings(
        "shared_sites",
        {
            "geo": {"kind": "geo", "column": "point"},
            "txt": {"kind": "text", "column": "label"},
        },
    )
    return {
        r["id"]: r["unit_ref"]
        for r in rt.bucket.sql("SELECT id, unit_ref FROM shared_sites").rows()
    }


# ---------------------------------------------------------------------------
# Unit tests for Query._filtered_map_source and table_data parity
# ---------------------------------------------------------------------------


def test_filtered_map_source_matches_table_data_and_skips_unfiltered_subquery(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        rt.bucket.add_table(
            "review_flags",
            [{"table_name": "geo_sites", "record_id": rt.bucket.sql(
                "SELECT unit_ref FROM geo_sites WHERE country = 'Iceland'"
            ).fetchone()[0], "status": "verified", "note": "checked"}],
            key=["table_name", "record_id"],
        )

        with rt.ops.lock:
            sql_none, params_none = rt.ops._filtered_map_source("geo_sites", {})
        assert sql_none is None
        assert params_none == ()

        with rt.ops.lock:
            sql_filt, params_filt = rt.ops._filtered_map_source("geo_sites", {"filter": "country:Iceland"})
        assert sql_filt is not None and sql_filt.startswith("SELECT t.* FROM ")
        rows = rt.bucket.sql(sql_filt, params=list(params_filt)).to_records(citations=False)
        assert [r["country"] for r in rows] == ["Iceland"]

        with rt.ops.lock:
            sql_rev, params_rev = rt.ops._filtered_map_source("geo_sites", {"review": "verified"})
        assert sql_rev is not None
        rev_rows = rt.bucket.sql(sql_rev, params=list(params_rev)).to_records(citations=False)
        assert [r["country"] for r in rev_rows] == ["Iceland"]

        # table_data preserves exact row filtering and unfiltered_total_rows
        td = rt.ops.table_data("geo_sites", {"filter": "country:Iceland"})
        assert td["total_rows"] == 1
        assert td["unfiltered_total_rows"] == 4
        assert [r["country"] for r in td["rows"]] == ["Iceland"]


# ---------------------------------------------------------------------------
# Backend HTTP tests for /api/tables/{name}/tiles/{meta,points,z/x/y.mvt}
# ---------------------------------------------------------------------------


def test_http_filtered_map_iceland_meta_tile_and_points(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        client = TestClient(create_app(rt))

        unfiltered = client.get("/api/tables/geo_sites/tiles/meta")
        assert unfiltered.status_code == 200
        assert unfiltered.headers["cache-control"] == "no-store"
        u_meta = unfiltered.json()
        assert u_meta["filtered"] is False
        assert u_meta["mapped_rows"] == 4
        assert u_meta["unfiltered_mapped_rows"] == 4
        assert u_meta["unfiltered_total_rows"] == 4

        filtered = client.get("/api/tables/geo_sites/tiles/meta?filter=country:Iceland")
        assert filtered.status_code == 200
        assert filtered.headers["cache-control"] == "no-store"
        f_meta = filtered.json()
        assert f_meta["filtered"] is True
        assert f_meta["total_rows"] == 1
        assert f_meta["mapped_rows"] == 1
        assert f_meta["unique_locations"] == 1
        assert f_meta["unfiltered_total_rows"] == 4
        assert f_meta["unfiltered_mapped_rows"] == 4
        assert f_meta["tile_version"] != u_meta["tile_version"]
        assert abs(f_meta["bounds"]["min_lat"] - 64.1466) < 1e-4
        assert abs(f_meta["bounds"]["max_lat"] - 64.1466) < 1e-4

        t_unfiltered = client.get(f"/api/tables/geo_sites/tiles/0/0/0.mvt?v={u_meta['tile_version']}")
        assert t_unfiltered.status_code == 200
        assert "immutable" in t_unfiltered.headers["cache-control"]

        t_filtered = client.get(
            f"/api/tables/geo_sites/tiles/0/0/0.mvt?filter=country:Iceland&v={f_meta['tile_version']}"
        )
        assert t_filtered.status_code == 200
        assert "immutable" in t_filtered.headers["cache-control"]
        assert t_filtered.headers["content-type"] == "application/vnd.mapbox-vector-tile"
        assert t_filtered.content != t_unfiltered.content
        assert b"Reykjavik" in t_filtered.content or b"Iceland" in t_filtered.content
        assert b"Tokyo" not in t_filtered.content

        # Stale version header falls back to no-cache
        t_stale = client.get(
            f"/api/tables/geo_sites/tiles/0/0/0.mvt?filter=country:Iceland&v={u_meta['tile_version']}"
        )
        assert t_stale.status_code == 200
        assert t_stale.headers["cache-control"] == "no-cache"

        # Points at Reykjavik returns only Iceland; points at Tokyo returns 0 under Iceland filter
        pts_is = client.get(
            "/api/tables/geo_sites/tiles/points?"
            + urlencode({"lat": 64.1466, "lon": -21.9426, "filter": "country:Iceland"})
        )
        assert pts_is.status_code == 200
        assert pts_is.headers["cache-control"] == "no-store"
        body_is = pts_is.json()
        assert body_is["total_rows"] == 1
        assert [r["capital"] for r in body_is["rows"]] == ["Reykjavik"]

        pts_jp = client.get(
            "/api/tables/geo_sites/tiles/points?"
            + urlencode({"lat": 35.6762, "lon": 139.6503, "filter": "country:Iceland"})
        )
        assert pts_jp.status_code == 200
        assert pts_jp.json()["total_rows"] == 0
        assert pts_jp.json()["rows"] == []


def test_http_shared_coordinate_filter_switch_without_cache_collision(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_shared_fixture(rt)
        rev_start = rt.ops.head_revision()
        client = TestClient(create_app(rt))

        meta_a = client.get("/api/tables/shared_sites/tiles/meta?filter=category:cat_a").json()
        meta_b = client.get("/api/tables/shared_sites/tiles/meta?filter=category:cat_b").json()

        assert meta_a["filtered"] is True
        assert meta_a["mapped_rows"] == 2 and meta_a["unique_locations"] == 2
        assert meta_a["unfiltered_mapped_rows"] == 3
        assert meta_b["filtered"] is True
        assert meta_b["mapped_rows"] == 1 and meta_b["unique_locations"] == 1
        assert meta_b["unfiltered_mapped_rows"] == 3
        assert meta_a["tile_version"] != meta_b["tile_version"]
        assert meta_a["bounds"]["min_lat"] < 40.5
        assert meta_b["bounds"]["min_lat"] > 41.5

        tile_a1 = client.get(
            f"/api/tables/shared_sites/tiles/0/0/0.mvt?filter=category:cat_a&v={meta_a['tile_version']}"
        )
        tile_b = client.get(
            f"/api/tables/shared_sites/tiles/0/0/0.mvt?filter=category:cat_b&v={meta_b['tile_version']}"
        )
        tile_a2 = client.get(
            f"/api/tables/shared_sites/tiles/0/0/0.mvt?filter=category:cat_a&v={meta_a['tile_version']}"
        )
        assert tile_a1.status_code == 200 and tile_b.status_code == 200 and tile_a2.status_code == 200
        assert tile_a1.content != tile_b.content
        assert tile_a1.content == tile_a2.content
        assert "immutable" in tile_a2.headers["cache-control"]

        lat, lon = _SHARED_CHICAGO
        pts_all = client.get(f"/api/tables/shared_sites/tiles/points?lat={lat}&lon={lon}").json()
        pts_a = client.get(
            f"/api/tables/shared_sites/tiles/points?lat={lat}&lon={lon}&filter=category:cat_a"
        ).json()
        pts_b = client.get(
            f"/api/tables/shared_sites/tiles/points?lat={lat}&lon={lon}&filter=category:cat_b"
        ).json()

        assert pts_all["total_rows"] == 2
        assert {r["id"] for r in pts_all["rows"]} == {"row_a_chi", "row_b_chi"}
        assert pts_a["total_rows"] == 1 and [r["id"] for r in pts_a["rows"]] == ["row_a_chi"]
        assert pts_b["total_rows"] == 1 and [r["id"] for r in pts_b["rows"]] == ["row_b_chi"]
        assert rt.ops.head_revision() == rev_start


def test_http_filtered_map_review_flags_join_and_refresh(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        refs = {
            r["country"]: r["unit_ref"]
            for r in rt.bucket.sql("SELECT country, unit_ref FROM geo_sites").rows()
        }
        rt.bucket.add_table(
            "review_flags",
            [{"table_name": "geo_sites", "record_id": refs["Iceland"], "status": "verified", "note": "ok"}],
            key=["table_name", "record_id"],
        )
        client = TestClient(create_app(rt))

        meta1 = client.get("/api/tables/geo_sites/tiles/meta?review=verified").json()
        assert meta1["filtered"] is True
        assert meta1["mapped_rows"] == 1
        assert meta1["unfiltered_mapped_rows"] == 4

        pts1 = client.get("/api/tables/geo_sites/tiles/points?lat=64.1466&lon=-21.9426&review=verified").json()
        assert pts1["total_rows"] == 1 and [r["country"] for r in pts1["rows"]] == ["Iceland"]
        pts_jp1 = client.get("/api/tables/geo_sites/tiles/points?lat=35.6762&lon=139.6503&review=verified").json()
        assert pts_jp1["total_rows"] == 0

        # Updating review_flags advances revision, updates tile_version, and includes Japan.
        rt.bucket.add_table(
            "review_flags",
            [{"table_name": "geo_sites", "record_id": refs["Japan"], "status": "verified", "note": "also ok"}],
            key=["table_name", "record_id"],
        )
        meta2 = client.get("/api/tables/geo_sites/tiles/meta?review=verified").json()
        assert meta2["mapped_rows"] == 2
        assert meta2["unfiltered_mapped_rows"] == 4
        assert meta2["tile_version"] != meta1["tile_version"]

        pts_jp2 = client.get("/api/tables/geo_sites/tiles/points?lat=35.6762&lon=139.6503&review=verified").json()
        assert pts_jp2["total_rows"] == 1 and [r["country"] for r in pts_jp2["rows"]] == ["Japan"]


def test_http_filtered_map_error_handling(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        client = TestClient(create_app(rt))

        # Unknown table -> 404
        assert client.get("/api/tables/does_not_exist/tiles/meta").status_code == 404
        assert client.get("/api/tables/does_not_exist/tiles/points?lat=0&lon=0").status_code == 404
        assert client.get("/api/tables/does_not_exist/tiles/0/0/0.mvt").status_code == 404

        # Unknown filter column -> 400
        assert client.get("/api/tables/geo_sites/tiles/meta?filter=nope:1").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/points?lat=0&lon=0&filter=nope:1").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/0/0/0.mvt?filter=nope:1").status_code == 400

        # Invalid tile coordinates -> 400; non-.mvt suffix -> 404
        assert client.get("/api/tables/geo_sites/tiles/-1/0/0.mvt").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/abc/0/0.mvt").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/0/0/1.5.mvt").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/0/0/0.png").status_code == 404

        # Missing or non-numeric lat/lon/offset/limit -> 400
        assert client.get("/api/tables/geo_sites/tiles/points").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/points?lat=64.1").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/points?lat=abc&lon=0").status_code == 400
        assert client.get("/api/tables/geo_sites/tiles/points?lat=0&lon=0&offset=bad").status_code == 400


# ---------------------------------------------------------------------------
# Playwright Chromium E2E tests
# ---------------------------------------------------------------------------

_E2E_HEADER = r"""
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

async function openShell(browser, errors) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.route("https://tile.openstreetmap.org/**", (route) =>
    route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }),
  );
  page.on("console", (m) => { if (m.type() === "error") errors.consoleErrors.push(m.text()); });
  page.on("pageerror", (err) => errors.pageErrors.push(err?.message || String(err)));
  page.on("response", (res) => { if (res.status() >= 400) errors.badResponses.push({ status: res.status(), url: res.url() }); });
  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  return page;
}

const pointSelect = (page, lat, lon) => page.evaluate(([la, lo]) => {
  const m = document.querySelector(".pane-body laceleaf-map");
  m.dispatchEvent(new CustomEvent("point-select", {
    detail: { lat: la, lon: lo, point_count: 1, label: "" },
    bubbles: true,
    composed: true,
    cancelable: true,
  }));
}, [lat, lon]);
"""

_ICELAND_PREVIEW_AND_PANE_JS = _E2E_HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);
    await page.waitForFunction(
      () => (document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"] laceleaf-map .tm-meta')?.textContent || "").includes("1 of 4 mapped")
        && (document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"] .chat-preview-coverage')?.textContent || "").includes("1 of 4 mapped"),
      null,
      { timeout: 20000 },
    );
    const preview = await page.evaluate(() => {
      const card = document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"]');
      const tm = card?.querySelector("laceleaf-map");
      return {
        coverage: card?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
        tmMeta: (tm?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        foot: card?.querySelector(".chat-preview-foot")?.textContent?.trim() || "",
        prefix: tm?.getAttribute("prefix") || "",
        query: tm?.getAttribute("query") || "",
      };
    });

    await page.locator('#chat-log .chat-preview-card[data-preview-as="map"] button[data-preview-action="side"]').click();
    await page.waitForFunction(
      () => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("1 of 4 mapped"),
      null,
      { timeout: 20000 },
    );
    const pane = await page.evaluate(() => {
      const tm = document.querySelector(".pane-body laceleaf-map");
      return {
        tmMeta: (tm?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        prefix: tm?.getAttribute("prefix") || "",
        query: tm?.getAttribute("query") || "",
      };
    });

    // Picking Reykjavik selects the single matching Iceland row
    await pointSelect(page, 64.1466, -21.9426);
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.icelandRef, { timeout: 10000 });
    const afterReykjavik = await page.evaluate(() => ({
      selection: window.marquis.workspace().selection,
      selbar: document.querySelector("#selbar .what")?.textContent || "",
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
    }));

    // Picking Tokyo (filtered out) leaves selection on Reykjavik and stack hidden
    await pointSelect(page, 35.6762, 139.6503);
    await page.waitForTimeout(300);
    const afterTokyo = await page.evaluate(() => ({
      selection: window.marquis.workspace().selection,
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
    }));

    console.log(JSON.stringify({ ok: true, preview, pane, afterReykjavik, afterTokyo, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.log(JSON.stringify({ fatal: String(err?.stack || err) })); process.exit(1); });
"""


def test_chromium_filtered_map_preview_and_open_to_side_iceland(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        _seed_capitals(rt)
        iceland_ref = rt.bucket.sql("SELECT unit_ref FROM geo_sites WHERE country = 'Iceland'").fetchone()[0]
        turn = rt.store.create_turn("Show Iceland sites on a map")
        pane = {"kind": "table", "table": "geo_sites", "as": "map", "filter": {"filter": ["country:Iceland"]}}
        rt.store.append_event(turn["id"], "preview", {"pane": pane, **pane})
        rt.complete_turn(turn["id"], "Here is the Iceland map.")
        with ShellServer(rt) as srv:
            out = _run_pw(_ICELAND_PREVIEW_AND_PANE_JS, {"url": srv.url, "icelandRef": iceland_ref}, timeout=120)

    assert "fatal" not in out, out.get("fatal")
    assert out["ok"] is True
    assert out["consoleErrors"] == [] and out["pageErrors"] == [] and out["badResponses"] == [], out
    assert out["preview"]["coverage"] == "1 of 4 mapped", out["preview"]
    assert out["preview"]["tmMeta"].startswith("1 of 4 mapped · 1 unique"), out["preview"]
    assert out["preview"]["foot"] == "", out["preview"]
    assert out["preview"]["prefix"] == "/api", out["preview"]
    assert out["pane"]["tmMeta"].startswith("1 of 4 mapped · 1 unique"), out["pane"]
    assert out["pane"]["prefix"] == "/api", out["pane"]
    assert out["afterReykjavik"]["selection"]["key"] == iceland_ref
    assert out["afterReykjavik"]["stackHidden"] is True
    assert out["afterTokyo"]["selection"]["key"] == iceland_ref
    assert out["afterTokyo"]["stackHidden"] is True


_LIVE_FILTER_SWITCH_JS = _E2E_HEADER + r"""
(async () => {
  const browser = await launch();
  const errors = { consoleErrors: [], pageErrors: [], badResponses: [] };
  try {
    const page = await openShell(browser, errors);
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "shared_sites", as: "map" }]));
    await page.waitForFunction(
      () => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("3 mapped · 2 unique"),
      null,
      { timeout: 20000 },
    );

    // Capture the mounted <laceleaf-map> element so we prove in-place updates without remounting
    await page.evaluate(() => { window.__origMap = document.querySelector(".pane-body laceleaf-map"); });

    // 1. Open point picker on the shared Chicago point (2 rows: Alpha Chicago + Beta Chicago)
    await pointSelect(page, cfg.chicago[0], cfg.chicago[1]);
    await page.waitForFunction(
      () => !document.querySelector(".pane-body .map-stack")?.hidden
        && (document.querySelector(".pane-body .map-stack")?.textContent || "").includes("2 rows at this point"),
      null,
      { timeout: 10000 },
    );
    const beforeFilter = await page.evaluate(() => ({
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
      stackText: document.querySelector(".pane-body .map-stack")?.textContent || "",
      tmMeta: (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
    }));

    // 2. Live filter on the already-mounted map to cat_a (without changing DB revision)
    await page.fill(".pane .pane-filter", "cat_a");
    await page.locator(".pane .pane-filter").dispatchEvent("change");
    await page.waitForFunction(
      () => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("2 of 3 mapped · 2 unique"),
      null,
      { timeout: 20000 },
    );
    const afterCatA = await page.evaluate(() => {
      const m = document.querySelector(".pane-body laceleaf-map");
      return {
        sameElement: m === window.__origMap,
        stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
        stackChildren: document.querySelector(".pane-body .map-stack")?.children.length ?? -1,
        tmMeta: (m?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        bounds: m?.meta?.bounds || null,
      };
    });

    // Picking the shared Chicago coordinate now returns ONLY Alpha Chicago (row_a_chi)
    await pointSelect(page, cfg.chicago[0], cfg.chicago[1]);
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.refs.row_a_chi, { timeout: 10000 });
    const pickCatA = await page.evaluate(() => ({
      selection: window.marquis.workspace().selection,
      selbar: document.querySelector("#selbar .what")?.textContent || "",
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
    }));

    // 3. Switch the same already-mounted map to cat_b (1 of 3 mapped, bounds collapse to Chicago)
    await page.fill(".pane .pane-filter", "cat_b");
    await page.locator(".pane .pane-filter").dispatchEvent("change");
    await page.waitForFunction(
      () => (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("1 of 3 mapped · 1 unique"),
      null,
      { timeout: 20000 },
    );
    const afterCatB = await page.evaluate(() => {
      const m = document.querySelector(".pane-body laceleaf-map");
      return {
        sameElement: m === window.__origMap,
        stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
        tmMeta: (m?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
        bounds: m?.meta?.bounds || null,
      };
    });

    // Picking the shared Chicago coordinate now returns ONLY Beta Chicago (row_b_chi)
    await pointSelect(page, cfg.chicago[0], cfg.chicago[1]);
    await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.refs.row_b_chi, { timeout: 10000 });
    const pickCatB = await page.evaluate(() => ({
      selection: window.marquis.workspace().selection,
      selbar: document.querySelector("#selbar .what")?.textContent || "",
      stackHidden: Boolean(document.querySelector(".pane-body .map-stack")?.hidden),
    }));

    console.log(JSON.stringify({ ok: true, beforeFilter, afterCatA, pickCatA, afterCatB, pickCatB, ...errors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.log(JSON.stringify({ fatal: String(err?.stack || err) })); process.exit(1); });
"""


def test_chromium_live_filter_switch_clears_picker_updates_bounds_and_points(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        refs = _seed_shared_fixture(rt)
        rev_before = rt.ops.head_revision()
        with ShellServer(rt) as srv:
            out = _run_pw(
                _LIVE_FILTER_SWITCH_JS,
                {"url": srv.url, "chicago": list(_SHARED_CHICAGO), "refs": refs},
                timeout=120,
            )
        rev_after = rt.ops.head_revision()

    assert "fatal" not in out, out.get("fatal")
    assert out["ok"] is True
    assert out["consoleErrors"] == [] and out["pageErrors"] == [] and out["badResponses"] == [], out
    assert rev_before == rev_after

    assert out["beforeFilter"]["stackHidden"] is False
    assert "2 rows at this point" in out["beforeFilter"]["stackText"]

    assert out["afterCatA"]["sameElement"] is True
    assert out["afterCatA"]["stackHidden"] is True
    assert out["afterCatA"]["stackChildren"] == 0
    assert out["afterCatA"]["tmMeta"].startswith("2 of 3 mapped · 2 unique"), out["afterCatA"]
    assert out["afterCatA"]["bounds"]["min_lat"] < 40.5 and out["afterCatA"]["bounds"]["max_lat"] > 41.5
    assert out["pickCatA"]["selection"]["key"] == refs["row_a_chi"]
    assert "Alpha Chicago" in out["pickCatA"]["selbar"]
    assert out["pickCatA"]["stackHidden"] is True

    assert out["afterCatB"]["sameElement"] is True
    assert out["afterCatB"]["stackHidden"] is True
    assert out["afterCatB"]["tmMeta"].startswith("1 of 3 mapped · 1 unique"), out["afterCatB"]
    assert out["afterCatB"]["bounds"]["min_lat"] > 41.5 and out["afterCatB"]["bounds"]["max_lat"] > 41.5
    assert out["pickCatB"]["selection"]["key"] == refs["row_b_chi"]
    assert "Beta Chicago" in out["pickCatB"]["selbar"]
    assert out["pickCatB"]["stackHidden"] is True
