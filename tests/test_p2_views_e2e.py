"""Chromium E2E for view defects found by recorded user flows: time citations from Table playing in a source pane,
the Table pane layout and per-field sources, and search boxes on the matched word."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

from fixtures_corpus import _build_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _make_wav, _run_pw

SHOT_DIR = os.environ.get("P2_SHOT_DIR", "")

def _shot(name: str) -> str:
    return str(Path(SHOT_DIR) / name) if SHOT_DIR else ""


_TABLE_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const pageErrors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    const badResponses = [];
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "clips", as: "table" }]));
    await page.waitForFunction(() => document.querySelector("#records-table")?.shownCount === 82 && document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });

    const layout = await page.evaluate(() => {
      const slot = document.querySelector("#records-table-slot");
      const holder = document.querySelector("#records-table .tabulator-tableholder") || slot;
      const cell = document.querySelector("#records-table .tt-row .tabulator-cell:nth-of-type(3)");
      return {
        overflowX: getComputedStyle(holder).overflowX,
        scrolls: holder.scrollWidth > holder.clientWidth,
        clipped: slot.getBoundingClientRect().right < (document.querySelector("#records-table .tabulator-table")?.getBoundingClientRect().right ?? 0),
        cellHeight: cell.getBoundingClientRect().height,
      };
    });

    // A row far down: scroll to the bottom of the virtualized list, click S81, and open the record pane with Space.
    await page.click('#records-table [data-col="id"]');
    await page.waitForFunction(() => document.querySelector('#records-table [data-col="id"]')?.getAttribute("aria-sort") === "ascending", null, { timeout: 10000 });
    await page.evaluate(() => {
      const g = document.querySelector("#records-table");
      g.scrollToRow(g.rows.at(-1).unit_ref);
    });
    await page.waitForFunction(() =>
      [...document.querySelectorAll("#records-table .tt-row")].some((tr) => tr.textContent.includes("S81")), null, { timeout: 10000 });
    await page.locator("#records-table .tt-row", { hasText: "S81" }).click();
    await page.keyboard.press(" ");
    await page.waitForFunction(() =>
      document.querySelector('#record-inspector tr.ti-field[data-name="speaker"] .ti-value')?.value === "S81", null, { timeout: 10000 });
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(200);
    const stage = await page.evaluate(() => {
      const st = document.querySelector("#table-view").closest(".pane-body");
      return {
        scrollTop: st.scrollTop,
        overflow: st.scrollHeight - st.clientHeight,
        sortTop: document.querySelector("#review-filter").getBoundingClientRect().top,
        stageTop: st.getBoundingClientRect().top,
      };
    });
    const pane = await page.evaluate(() => {
      const r = document.querySelector("#record-inspector").getBoundingClientRect();
      const sources = (name) => {
        const el = document.querySelector(`#record-inspector tr.ti-field[data-name="${name}"] .ti-sources`);
        return (getComputedStyle(el, "::before").content.replace(/^"|"$/g, "").replace(/^none$/, "") + el.textContent).trim();
      };
      return { top: r.top, bottom: r.bottom, vh: window.innerHeight, speaker: sources("speaker"), reason: sources("reason") };
    });

    await page.click('#record-inspector tr.ti-field[data-name="speaker"] .ti-name');
    await page.waitForSelector("#record-inspector laceleaf-citation.ti-evidence .tc-play", { timeout: 10000 });
    if (cfg.shot) {
      await page.evaluate(() => { const h = document.querySelector("#records-table .tabulator-tableholder"); if (h) h.scrollLeft = 0; });
      await page.screenshot({ path: cfg.shot, fullPage: false });
    }
    // A time citation plays in a source pane beside the table, at the cited range.
    await page.click("#record-inspector laceleaf-citation.ti-evidence .tc-play");
    await page.waitForFunction(() => window.marquis.workspace().panes.some((p) => p.kind === "source") &&
      (document.querySelector(".source-note")?.textContent || "").includes("tone.wav"), null, { timeout: 10000 });
    const timeOk = await page.waitForFunction((t0) => {
      const p = document.querySelector('.pane laceleaf-player:not([hidden])');
      return p && p.media && p.media.readyState >= 1 && Math.abs(p.time - t0) < 1.0;
    }, cfg.t0, { timeout: 10000 }).then(() => true, () => false);
    const source = await page.evaluate(() => ({
      time: document.querySelector(".pane laceleaf-player:not([hidden])")?.time ?? null,
      note: document.querySelector(".source-note")?.textContent?.trim() || "",
      panes: window.marquis.workspace().panes.map((p) => p.kind),
    }));
    console.log(JSON.stringify({ ok: true, layout, stage, pane, timeOk, source, badResponses, pageErrors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_table_layout_sources_and_time_citation_opens_source_pane(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    _make_wav(src / "tone.wav", duration_s=8.0)
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([src / "tone.wav"])
        ref = rt.bucket.sql("SELECT unit_ref FROM files WHERE file = 'tone.wav'").rows()[0]["unit_ref"]
        cite_a = rt.bucket.cite(ref, t0=3.0, t1=5.0).ref
        cite_b = rt.bucket.cite(ref, t0=6.0, t1=7.0).ref
        reason = "The speaker explains at length why the permit was denied, citing zoning, traffic, and noise. " * 4
        rows = [
            {"id": i, "speaker": f"S{i}", "reason": reason, "tags": [f"tag{j}" for j in range(8)],
             "extra_a": "a" * 40, "extra_b": "b" * 40, "extra_c": "c" * 40, "cite": [cite_a]}
            for i in range(81)
        ]
        # The last row has two sources; only `speaker` has its own.
        rows.append({"id": 81, "speaker": "S81", "reason": reason, "tags": ["x"], "extra_a": "a", "extra_b": "b",
                     "extra_c": "c", "cite": [cite_a, cite_b], "speaker_cite": [cite_a]})
        rt.bucket.add_table("clips", rows)
        with ShellServer(rt) as srv:
            out = _run_pw(_TABLE_JS, {"url": srv.url.rstrip("/") + "/", "t0": 3.0, "shot": _shot("table-audio-cite.png")})
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    lay = out["layout"]
    assert lay["overflowX"] == "auto" and lay["scrolls"] is True
    assert lay["cellHeight"] < 90  # a long reason is clamped to a few lines
    # The view fits the stage and only its panes scroll, so focusing a row far down never scrolls the toolbar away.
    stage = out["stage"]
    assert stage["overflow"] <= 1 and stage["scrollTop"] == 0 and stage["sortTop"] >= stage["stageTop"], stage
    pane = out["pane"]
    assert pane["top"] < pane["vh"] and pane["bottom"] > 0 and pane["top"] >= 0
    assert pane["speaker"] == "Sources: 1"
    assert pane["reason"] == "Sources: none"
    assert out["timeOk"] is True, out["source"]
    assert out["source"]["panes"] == ["table", "source"]
    assert out["source"]["note"] == "tone.wav at 0:03–0:05"


_SEARCH_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const pageErrors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    if (cfg.linesOnly) {
      // Model OCR (for example Gemini through LiteLLM) returns line boxes and no word boxes.
      await page.route("**/api/search?**", async (route) => {
        const res = await route.fetch();
        const body = await res.json();
        for (const h of body.hits || []) {
          const rows = new Map();
          for (const w of h.words || []) {
            const key = Math.round(w.y0 * 200);
            const r = rows.get(key) || { text: [], x0: 1, y0: 1, x1: 0, y1: 0 };
            r.text.push(w.text);
            r.x0 = Math.min(r.x0, w.x0); r.y0 = Math.min(r.y0, w.y0); r.x1 = Math.max(r.x1, w.x1); r.y1 = Math.max(r.y1, w.y1);
            rows.set(key, r);
          }
          h.lines = [...rows.values()].map((r) => ({ ...r, text: r.text.join(" ") }));
          h.words = [];
        }
        await route.fulfill({ response: res, json: body });
      });
    }
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "search", q: "zebra" }]));
    await page.waitForFunction(() => {
      const img = document.querySelector("#search-viewer .laceleaf-page-image");
      return img && img.complete && img.naturalWidth > 0 && document.querySelectorAll("#search-viewer .laceleaf-page-box").length > 0;
    }, null, { timeout: 15000 });
    await page.waitForTimeout(300);
    const boxes = await page.evaluate(() => {
      const img = document.querySelector("#search-viewer .laceleaf-page-image").getBoundingClientRect();
      return Array.from(document.querySelectorAll("#search-viewer .laceleaf-page-box")).map((b) => {
        const r = b.getBoundingClientRect();
        return { x0: (r.left - img.left) / img.width, x1: (r.right - img.left) / img.width,
                 y0: (r.top - img.top) / img.height, y1: (r.bottom - img.top) / img.height };
      });
    });
    if (cfg.shot) await page.screenshot({ path: cfg.shot, fullPage: false });
    console.log(JSON.stringify({ ok: true, boxes, pageErrors }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


@pytest.mark.parametrize("lines_only", [False, True], ids=["word-boxes", "line-boxes-only"])
def test_search_hit_box_lands_on_the_matched_word(tmp_path: Path, lines_only: bool) -> None:
    lines = ["Vendor Acme Paving invoice", "Totally unrelated words here and more", "Amount 4,250.00 zebra"]
    ops = [(60, 720 - 30 * i, 12, "F1", line, (0, 0, 0)) for i, line in enumerate(lines)]
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": ops}]))
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([pdf])
        wait_for_text_reading(rt)
        with ShellServer(rt) as srv:
            out = _run_pw(_SEARCH_JS, {"url": srv.url.rstrip("/") + "/", "linesOnly": lines_only,
                                       "shot": _shot("search-line-box.png" if lines_only else "search-word-box.png")})
    assert out["pageErrors"] == []
    assert len(out["boxes"]) == 1, out["boxes"]
    box = out["boxes"][0]
    if lines_only:
        # Only the matched line "Amount 4,250.00 zebra" (x about 0.10-0.30, y 0.156-0.167), not the whole text block.
        assert 0.13 < box["y0"] < 0.2 and box["y1"] - box["y0"] < 0.05 and box["x1"] < 0.4, box
    else:
        # "zebra" sits at about x 0.25-0.30, y 0.156-0.167 of the page.
        assert box["x1"] - box["x0"] < 0.1 and 0.2 < box["x0"] < 0.3 and 0.13 < box["y0"] < 0.2, box


_TRANSCRIPT_FIELDS_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const pageErrors = [];
  try {
    const out = {};
    const counts = {};
    for (const field of cfg.fields) {
      // A fresh tab each time: panes and selection persist per tab across reloads.
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
      await page.goto(cfg.url);
      await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
      await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "clips", as: "table" }]));
      await page.click("#records-table .tt-row .row-open");
      await page.click(`#record-inspector tr.ti-field[data-name="${field}"] .ti-name`);
      counts[field] = await page.evaluate(() => Object.fromEntries(
        [...document.querySelectorAll("#record-inspector tr.ti-field")].map((tr) => {
          const text = tr.querySelector(".ti-sources")?.textContent?.trim() || "";
          const n = tr.hasAttribute("data-uncited") ? 0 : (parseInt(text, 10) || 0);
          return [tr.dataset.name, n];
        })
      ));
      await page.waitForFunction((f) => [...document.querySelectorAll("#record-inspector .tc-item")]
        .some((i) => i.querySelector(".tc-label")?.textContent.trim() === f && i.querySelector(".tc-play")), field, { timeout: 10000 });
      await page.evaluate((f) => [...document.querySelectorAll("#record-inspector .tc-item")]
        .find((i) => i.querySelector(".tc-label")?.textContent.trim() === f).querySelector(".tc-play").click(), field);
      await page.waitForFunction(() => (document.querySelector(".source-note")?.textContent || "").includes(" at "), null, { timeout: 10000 });
      out[field] = await page.evaluate(() => document.querySelector(".source-note").textContent.trim());
      await page.close();
    }
    console.log(JSON.stringify({ out, counts, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _transcript_extract(tmp_path: Path, found: list[dict], fields_to_click: list[str]) -> dict:
    import laceleaf_tools as lt
    from marquis.actions.assets import extract_fields

    def asr(path):
        return [{"text": "Opening remarks", "t0": 0.0, "t1": 2.0}, {"text": "Meeting adjourned", "t0": 4.0, "t1": 6.0}]

    def model(system_prompt, user_content):
        return {"found": found}

    engine = f"p2_views_ext_{len(found)}"
    lt.register_transcriber("p2_views_asr", asr, version="1")
    lt.register_extractor(engine, model, version="1")
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([_make_wav(tmp_path / "tone.wav", duration_s=8)])
        rt.bucket["files"].run(lt.transcribe_audio(engine="p2_views_asr"), into="transcripts")
        res = extract_fields.run(rt.bucket, {"source_table": "transcripts", "fields": ["opening", "closing"], "table": "clips", "engine": engine})
        assert res["rows"] == 1
        with ShellServer(rt) as srv:
            out = _run_pw(_TRANSCRIPT_FIELDS_JS, {"url": srv.url, "fields": fields_to_click})
    assert out["pageErrors"] == []
    return out


_OPENING = {"field": "opening", "quote": "Opening remarks", "value": "Opening remarks"}
_CLOSING = {"field": "closing", "quote": "Meeting adjourned", "value": "Meeting adjourned"}


def test_chromium_transcript_extract_partial_answer_stays_on_its_field(tmp_path: Path) -> None:
    out = _transcript_extract(tmp_path, [_CLOSING], ["closing"])
    # The one answer belongs to closing; the unanswered opening field shows no source.
    assert out["counts"]["closing"]["opening"] == 0
    assert out["counts"]["closing"]["closing"] == 1
    assert out["out"]["closing"] == "tone.wav at 0:04–0:06"


def test_chromium_transcript_extract_fields_play_their_own_clip(tmp_path: Path) -> None:
    out = _transcript_extract(tmp_path, [_OPENING, _CLOSING], ["closing", "opening"])
    # Each field plays the segment its own quote came from, not every source of the row.
    assert out["out"]["closing"] == "tone.wav at 0:04–0:06"
    assert out["out"]["opening"] == "tone.wav at 0:00–0:02"


_FIT_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: cfg.viewport });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  try {
    await page.goto(cfg.url);
    await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "checks", as: "table" }]));
    await page.waitForSelector("#records-table .tt-row", { timeout: 15000 });
    const chatOpen = await page.evaluate(() => !!document.querySelector("#chat-log")?.offsetParent);
    if (!chatOpen) await page.click("#chat-toggle");
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.waitForFunction(() => {
      const img = document.querySelector("#record-viewer:not([hidden]) img, #record-viewer:not([hidden]) .laceleaf-page-image");
      return img && img.complete && img.naturalWidth > 0;
    }, null, { timeout: 15000 });
    await page.waitForTimeout(500);
    await page.click("#records-table .tt-row:nth-child(3)");
    await page.waitForTimeout(500);
    const s = await page.evaluate(() => {
      const st = document.querySelector("#table-view").closest(".pane-body");
      const rect = (sel) => Math.round(document.querySelector(sel).getBoundingClientRect().height);
      return { overflow: st.scrollHeight - st.clientHeight, scrollTop: st.scrollTop,
               view: rect("#table-view"), grid: rect(".table-split"), slot: rect("#records-table-slot"), pane: rect(".record-pane"),
               slotClipped: document.querySelector("#records-table-slot").scrollHeight > document.querySelector("#records-table-slot").clientHeight + 1,
               toolbarTop: document.querySelector("#table-view").getBoundingClientRect().top, stageTop: st.getBoundingClientRect().top,
               chat: !!document.querySelector("#chat-log")?.offsetParent };
    });
    console.log(JSON.stringify({ s, pageErrors }));
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.parametrize("size", [(1440, 900), (1024, 600)], ids=["1440x900", "1024x600"])
def test_table_with_page_image_and_chat_open_fits_the_stage(tmp_path: Path, size: tuple[int, int]) -> None:
    img = tmp_path / "check.png"
    Image.new("RGB", (1200, 1600), "white").save(img)
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([img])
        ref = rt.bucket.sql("SELECT unit_ref FROM files WHERE file = 'check.png'").rows()[0]["unit_ref"]
        cite = rt.bucket.cite(ref).ref
        rows = [{"id": i, "file": "check.png", "vendor": f"Vendor {i}", "amount": 100.0 + i, "date": "08/27/2024",
                 "gl_codes": ["GL-1", "GL-2"], "cite": [cite]} for i in range(3)]
        rt.bucket.add_table("checks", rows)
        with ShellServer(rt) as srv:
            out = _run_pw(_FIT_JS, {"url": srv.url.rstrip("/") + "/", "viewport": {"width": size[0], "height": size[1]}})
    assert out["pageErrors"] == []
    s = out["s"]
    assert s["chat"] is True
    assert s["scrollTop"] == 0 and s["toolbarTop"] >= s["stageTop"], s
    if size == (1440, 900):
        # F11: a tall record pane (page image plus fields) scrolls inside the view, not pushing the toolbar out of the pane.
        assert s["overflow"] <= 1, s
    else:
        # A short, narrow stage stacks the panes; the table keeps a usable height and the stage scrolls for the rest.
        assert (not s["slotClipped"] or s["slot"] >= 240) and s["pane"] >= 240, s
