"""Chromium E2E for the action dialog's fields editor, turn_id passthrough, list and dict prefills, and the Table
column popover's description line and Edit & re-run item."""
from __future__ import annotations

import os
from pathlib import Path

from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _run_pw

SHOT_DIR = os.environ.get("W4_DIALOG_SHOT_DIR", "")


def _shot(name: str) -> str:
    return str(Path(SHOT_DIR) / name) if SHOT_DIR else ""


_PRELUDE = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const EXTRACT_META = { name: "extract", title: "Extract fields with citations", params: [
  { name: "table", type: "text", label: "Output table name", required: true },
  { name: "fields", type: "fields", label: "Fields", required: true,
    field_types: ["str", "int", "float", "bool", "list[str]", "list[float]"],
    field_type_aliases: { varchar: "str", double: "float", boolean: "bool" } },
  { name: "instruction", type: "textarea", label: "Extraction instructions" },
] };
const setup = async (browser) => {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  const pageErrors = [], posts = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  await page.route("**/api/actions/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === "POST") {
      posts.push({ path: url.pathname, search: url.search, turnId: url.searchParams.get("turn_id"), body: req.postDataJSON() });
      await route.fulfill({ json: { job_id: `fake_${posts.length}`, status: "running" } });
      return;
    }
    if (url.pathname === "/api/actions/extract") { await route.fulfill({ json: EXTRACT_META }); return; }
    await route.continue();
  });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  return { page, pageErrors, posts };
};
// A second dialog built from the module export, opened the way app.js calls it: openAction(name, prefills, opts).
const openDialog = (page, name, prefills, opts) => page.evaluate(async ({ name, prefills, opts }) => {
  const { createActionDialog } = await import("/shell/action_dialog.js");
  document.getElementById("w4-dialog")?.remove();
  const el = document.createElement("dialog");
  el.id = "w4-dialog";
  el.className = "shell-modal";
  document.body.append(el);
  window.__w4 = createActionDialog({ dialogEl: el, getTables: () => ({}), getSecrets: () => [], setSecrets() {},
    runSql: async () => ({ rows: [] }), onJobStarted() {}, onError() {} });
  window.__w4.openAction(name, prefills, opts);
}, { name, prefills, opts });
const waitForm = (page, name) => page.waitForFunction((n) => {
  const f = document.querySelector(`#w4-dialog form[data-action-name="${n}"]`);
  return f && f.querySelectorAll(".shell-field").length > 1;
}, name, { timeout: 10000 });
const fieldRows = (page) => page.evaluate(() => [...document.querySelectorAll("#w4-dialog [data-field-row]")].map((r) => ({
  name: r.querySelector('[data-part="name"]').value, type: r.querySelector('[data-part="type"]').value,
  choices: r.querySelector('[data-part="choices"]').value, description: r.querySelector('[data-part="description"]').value })));
const waitPosts = (posts, n) => new Promise((resolve, reject) => {
  const t0 = Date.now();
  const tick = () => posts.length >= n ? resolve() : Date.now() - t0 > 10000 ? reject(new Error("no POST")) : setTimeout(tick, 50);
  tick();
});
const run = (body) => (async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM_BIN, headless: true, args: ["--no-sandbox"] });
  try { console.log(JSON.stringify(await body(browser))); } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exit(1); });
"""

_FIELDS_JS = _PRELUDE + r"""
run(async (browser) => {
  const { page, pageErrors, posts } = await setup(browser);
  const out = {};
  await openDialog(page, "extract", { table: "parties", fields: {
    sender: { type: "str", description: "Who signed it" },
    amount: { type: "DOUBLE", choices: [1, 2] },
  } }, { turnId: "t1" });
  await waitForm(page, "extract");
  out.prefilled = await fieldRows(page);
  out.typeOptions = await page.evaluate(() => [...document.querySelector('#w4-dialog [data-field-row="0"] [data-part="type"]').options].map((o) => o.value));
  // Edit sender, add a new field, remove amount.
  await page.fill('#w4-dialog [data-field-row="0"] [data-part="description"]', "Person who signed");
  await page.selectOption('#w4-dialog [data-field-row="0"] [data-part="type"]', "list[str]");
  await page.click("#w4-dialog [data-fields-add]");
  await page.fill('#w4-dialog [data-field-row="2"] [data-part="name"]', "category");
  await page.fill('#w4-dialog [data-field-row="2"] [data-part="choices"]', "letter, invoice ,");
  await page.click('#w4-dialog [data-field-row="1"] [data-part="remove"]');
  await page.click("#w4-dialog [data-fields-add]");
  out.edited = await fieldRows(page);
  if (cfg.shot) await page.locator("#w4-dialog .shell-modal-inner").screenshot({ path: cfg.shot });
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 1);
  out.post = posts[0];

  // Duplicate names are refused with a visible message and no POST.
  await openDialog(page, "extract", { table: "parties", fields: [{ name: "a" }, "b:int"] }, {});
  await waitForm(page, "extract");
  out.arrayPrefill = await fieldRows(page);
  await page.fill('#w4-dialog [data-field-row="1"] [data-part="name"]', "A");
  await page.click("#w4-dialog #action-run-btn");
  await page.waitForSelector("#w4-dialog #action-modal-error", { timeout: 5000 });
  out.dupError = await page.textContent("#w4-dialog #action-modal-error");
  out.postsAfterDup = posts.length;

  // A JSON string prefill fills the rows; non-JSON text stays in a raw textarea and is sent back as written.
  await openDialog(page, "extract", { table: "parties", fields: JSON.stringify({ vendor: "varchar", paid: { type: "boolean" } }) }, {});
  await waitForm(page, "extract");
  out.jsonPrefill = await fieldRows(page);
  await openDialog(page, "extract", { table: "parties", fields: "{not json" }, {});
  await waitForm(page, "extract");
  out.raw = await page.evaluate(() => document.querySelector("#w4-dialog [data-fields-raw]")?.value ?? null);
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 2);
  out.rawPost = posts[1];
  out.pageErrors = pageErrors;
  return out;
});
"""


def test_fields_editor_prefill_edit_submit_and_turn_id(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_FIELDS_JS, {"url": srv.url.rstrip("/") + "/", "shot": _shot("fields-editor.png")})
    assert out["pageErrors"] == []
    assert out["prefilled"] == [
        {"name": "sender", "type": "str", "choices": "", "description": "Who signed it"},
        {"name": "amount", "type": "float", "choices": "1, 2", "description": ""},
    ]
    assert out["typeOptions"] == ["str", "int", "float", "bool", "list[str]", "list[float]"]
    assert [r["name"] for r in out["edited"]] == ["sender", "category", ""]
    post = out["post"]
    assert post["path"] == "/api/actions/extract"
    assert post["turnId"] == "t1" and "background=1" in post["search"]
    assert post["body"]["params"]["table"] == "parties"
    assert post["body"]["params"]["fields"] == {
        "sender": {"type": "list[str]", "description": "Person who signed"},
        "category": {"type": "str", "choices": ["letter", "invoice"]},
    }
    assert out["arrayPrefill"] == [
        {"name": "a", "type": "str", "choices": "", "description": ""},
        {"name": "b", "type": "int", "choices": "", "description": ""},
    ]
    assert out["dupError"] == 'Field name "A" is used more than once.'
    assert out["postsAfterDup"] == 1
    assert out["jsonPrefill"] == [
        {"name": "vendor", "type": "str", "choices": "", "description": ""},
        {"name": "paid", "type": "bool", "choices": "", "description": ""},
    ]
    assert out["raw"] == "{not json"
    assert out["rawPost"]["body"]["params"]["fields"] == "{not json"
    assert out["rawPost"]["turnId"] is None


_CLASSIFY_JS = _PRELUDE + r"""
run(async (browser) => {
  const { page, pageErrors, posts } = await setup(browser);
  const out = {};
  const prefills = { table: "tags", labels: ["a", "b"], source_columns: ["vendor", "notes"], instruction: "Sort them",
    label_descriptions: { a: "first kind", b: "second kind" } };
  await openDialog(page, "classify", prefills);
  await waitForm(page, "classify");
  out.labels = await page.inputValue("#w4-dialog #action-field-labels");
  out.sourceColumns = await page.inputValue("#w4-dialog #action-field-source_columns");
  out.ldescField = await page.evaluate(() => document.querySelector("#w4-dialog #action-field-label_descriptions")?.value ?? null);
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 1);
  out.post = posts[0];
  out.pageErrors = pageErrors;
  return out;
});
"""


def test_classify_rerun_keeps_lists_and_editable_label_descriptions(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_CLASSIFY_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == []
    assert out["labels"] == "a, b"
    assert out["sourceColumns"] == "vendor, notes"
    assert out["ldescField"] == '{\n  "a": "first kind",\n  "b": "second kind"\n}'
    params = out["post"]["body"]["params"]
    # Untouched list prefills go back as the same lists, and declared label_descriptions submits as editable JSON.
    assert params["labels"] == ["a", "b"]
    assert params["source_columns"] == ["vendor", "notes"]
    assert params["instruction"] == "Sort them"
    assert params["label_descriptions"] == out["ldescField"]
    assert out["post"]["turnId"] is None


_POPOVER_JS = _PRELUDE + r"""
run(async (browser) => {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  const pageErrors = [], actionGets = [];
  page.on("pageerror", (e) => pageErrors.push(e?.message || String(e)));
  page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.startsWith("/api/actions/") && r.method() === "GET") actionGets.push(u.pathname); });
  await page.route("**/api/tables/contracts/rows*", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    if (body.rows) body.column_meta = { ...(body.column_meta || {}),
      risk: { description: "Model's read of contract risk", type: "VARCHAR", choices: ["low", "high"], action: "classify",
        action_params: { table: "contracts_risk", source_table: "contracts", labels: ["low", "high"], instruction: "Rate the risk",
          label_descriptions: { low: "routine", high: "unusual terms" } } },
      vendor: { description: "Company name" } };
    await route.fulfill({ response: res, json: body });
  });
  await page.goto(cfg.url);
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
  await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length > 0, null, { timeout: 15000 });
  const menuOf = async (c) => {
    await page.click(`#records-table [data-col="${c}"] .tabulator-header-popup-button`);
    await page.waitForSelector(".tabulator-menu .tabulator-menu-item", { timeout: 5000 });
    return page.evaluate(() => ({
      desc: document.querySelector(".tabulator-menu .tabulator-menu-item-disabled")?.textContent.trim() ?? null,
      items: [...document.querySelectorAll(".tabulator-menu .tabulator-menu-item:not(.tabulator-menu-item-disabled)")].map((b) => b.textContent.trim()),
    }));
  };
  const out = {};
  out.vendor = await menuOf("vendor");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector(".tabulator-menu"), null, { timeout: 5000 });
  out.amount = await menuOf("amount");
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector(".tabulator-menu"), null, { timeout: 5000 });
  out.risk = await menuOf("risk");
  if (cfg.shot) await page.screenshot({ path: cfg.shot, clip: await page.evaluate(() => {
    const r = document.querySelector(".tabulator-menu").getBoundingClientRect();
    return { x: Math.max(0, r.x - 120), y: Math.max(0, r.y - 60), width: r.width + 240, height: r.height + 80 };
  }) });
  await page.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Edit & re-run" }).click();
  await page.waitForFunction(() => document.querySelector('#shell-modal form[data-action-name="classify"] #action-field-instruction'), null, { timeout: 10000 });
  out.menuOpen = await page.evaluate(() => Boolean(document.querySelector(".tabulator-menu")));
  out.dialog = await page.evaluate(() => ({
    instruction: document.querySelector("#shell-modal #action-field-instruction").value,
    labels: document.querySelector("#shell-modal #action-field-labels").value,
    table: document.querySelector("#shell-modal #action-field-table").value,
  }));
  out.actionGets = actionGets;
  out.pageErrors = pageErrors;
  return out;
});
"""


def test_table_popover_shows_description_and_edit_rerun(tmp_path: Path) -> None:
    rows = [{"id": i, "vendor": f"Vendor {i}", "amount": float(i), "risk": ["low", "high"][i % 2]} for i in range(5)]
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table("contracts", rows)
        with ShellServer(rt) as srv:
            out = _run_pw(_POPOVER_JS, {"url": srv.url.rstrip("/") + "/", "shot": _shot("popover-rerun.png")})
    assert out["pageErrors"] == []
    assert out["vendor"]["desc"] == "Company name"
    assert "Edit & re-run" not in out["vendor"]["items"]
    assert out["amount"]["desc"] is None
    assert out["risk"]["desc"] == "Model's read of contract risk"
    assert "Edit & re-run" in out["risk"]["items"]
    assert out["menuOpen"] is False
    assert out["actionGets"] == ["/api/actions/classify"]
    assert out["dialog"] == {"instruction": "Rate the risk", "labels": "low, high", "table": "contracts_risk"}


_COMMA_JS = _PRELUDE + r"""
run(async (browser) => {
  const { page, pageErrors, posts } = await setup(browser);
  const out = {};
  // Untouched: a label with its own comma survives an unrelated edit.
  await openDialog(page, "classify", { table: "places", labels: ["City, State", "Other"], instruction: "Sort" });
  await waitForm(page, "classify");
  out.labelsShown = await page.inputValue("#w4-dialog #action-field-labels");
  await page.fill("#w4-dialog #action-field-instruction", "Sort the places");
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 1);
  // Edited in its JSON form: still read as a list.
  await openDialog(page, "classify", { table: "places", labels: ["City, State", "Other"], instruction: "Sort" });
  await waitForm(page, "classify");
  await page.fill("#w4-dialog #action-field-labels", '["City, State", "Other", "Abroad"]');
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 2);
  // Field choices with a comma round-trip through the fields editor.
  await openDialog(page, "extract", { table: "places_out", fields: { place: { type: "str", choices: ["New York, NY", "Other"] } } });
  await waitForm(page, "extract");
  out.choicesShown = await page.inputValue('#w4-dialog [data-part="choices"]');
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 3);
  out.posts = posts.map((p) => p.body.params);
  out.pageErrors = pageErrors;
  return out;
});
"""


def test_list_values_with_commas_keep_their_shape(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_COMMA_JS, {"url": srv.url.rstrip("/") + "/", "classifyDeclares": True})
    assert out["pageErrors"] == []
    assert out["labelsShown"] == '["City, State","Other"]'
    first, second, third = out["posts"]
    assert first["labels"] == ["City, State", "Other"] and first["instruction"] == "Sort the places"
    assert second["labels"] == ["City, State", "Other", "Abroad"]
    assert out["choicesShown"] == '["New York, NY","Other"]'
    assert third["fields"] == {"place": {"type": "str", "choices": ["New York, NY", "Other"]}}


_RAW_JS = _PRELUDE + r"""
run(async (browser) => {
  const { page, pageErrors, posts } = await setup(browser);
  await page.route("**/api/actions/custom_tool", (route) => route.request().method() === "GET"
    ? route.fulfill({ json: { name: "custom_tool", title: "Custom tool", params: [] } }) : route.fallback());
  await openDialog(page, "custom_tool", { table: "notes", depth: 2 }, {});
  await page.waitForSelector('#w4-dialog form[data-action-name="custom_tool"] #action-raw-params', { timeout: 10000 });
  const shown = await page.inputValue("#w4-dialog #action-raw-params");
  await page.click("#w4-dialog #action-run-btn");
  await waitPosts(posts, 1);
  return { shown, params: posts[0].body.params, pageErrors };
});
"""


def test_action_without_params_reopens_with_its_settings_as_json(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        out = _run_pw(_RAW_JS, {"url": srv.url.rstrip("/") + "/"})
    assert out["pageErrors"] == []
    assert out["shown"] == '{\n  "table": "notes",\n  "depth": 2\n}'
    assert out["params"] == {"table": "notes", "depth": 2}
