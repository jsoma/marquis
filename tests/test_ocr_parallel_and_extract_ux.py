"""Behavior tests for parallel Vision OCR (#16217), honest scan status in Files (#16217),
and optional instructions input in Extract (#16148).
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from fixtures_corpus import _build_pdf, _write_scanned_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer
from browser_helpers import _install_child_sitecustomize, _run_pw


def _make_clean_pdf(dest: Path, text: str = "Harbor dredging invoice #401 for Acme Paving ($42,500)") -> Path:
    dest.write_bytes(
        _build_pdf(
            [
                {
                    "width": 612,
                    "height": 792,
                    "text_ops": [(60, 720, 12, "F1", text, (0, 0, 0))],
                }
            ]
        )
    )
    return dest


def _make_multipage_scan_pdf(dest: Path, pages: int = 2) -> Path:
    imgs = [Image.new("RGB", (400, 500), (248, 248, 245)) for _ in range(pages)]
    imgs[0].save(dest, "PDF", resolution=72.0, save_all=True, append_images=imgs[1:])
    return dest


# ---------------------------------------------------------------------------
# 1. Parallel Vision OCR (`read_pages.py`, #16217)
# ---------------------------------------------------------------------------


def test_read_pages_parallel_defaults_override_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ocr_log = tmp_path / "ocr_calls.jsonl"
    monkeypatch.setenv("MARQUIS_TEST_OCR_LOG", str(ocr_log))
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "import json, os, types\n"
            "from pathlib import Path\n"
            "import laceleaf_tools\n"
            "_log = Path(os.environ['MARQUIS_TEST_OCR_LOG'])\n"
            "def _fake_ocr(bucket, collection='files', *, engine='rapidocr', pages=None, reuse=True, parallel=None, on_progress=None, **kw):\n"
            "    with _log.open('a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps({'engine': engine, 'parallel': parallel, 'reuse': reuse}) + '\\n')\n"
            "    summary = types.SimpleNamespace(failed=0, processed=1, reused=0, failures=[])\n"
            "    return types.SimpleNamespace(summary=summary, count=lambda: 1)\n"
            "laceleaf_tools.ocr = _fake_ocr\n"
        ),
    )

    scan = tmp_path / "scan.pdf"
    _write_scanned_pdf(scan, "INVOICE", ["Vendor: Northstar", "Amount: $42,500"])

    with ShellRuntime(tmp_path / "proj", ocr_model="gemini/gemini-2.5-flash") as rt, ShellServer(rt) as srv:
        rt.upload_files([scan])
        wait_for_text_reading(rt)
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # 1. litellm:* engine defaults to parallel=8
            r_litellm = client.post(
                "/api/actions/read_pages",
                json={"params": {"engine": "litellm:gemini/gemini-2.5-flash"}},
            )
            assert r_litellm.status_code == 200
            assert r_litellm.json()["result"]["reread"] == 1

            # 2. Local rapidocr engine defaults to parallel=None (Laceleaf default 1)
            r_rapid = client.post(
                "/api/actions/read_pages",
                json={"params": {"engine": "rapidocr"}},
            )
            assert r_rapid.status_code == 200
            assert r_rapid.json()["result"]["reread"] == 1

            # 3. Explicit parallel=4 overrides default
            r_override = client.post(
                "/api/actions/read_pages",
                json={"params": {"engine": "litellm:gemini/gemini-2.5-flash", "parallel": 4}},
            )
            assert r_override.status_code == 200

            # 4. Omitted engine uses ShellRuntime ocr_model -> resolves to litellm:* -> defaults to parallel=8
            r_env = client.post("/api/actions/read_pages", json={"params": {}})
            assert r_env.status_code == 200

            # 5. Invalid parallel values (0, negative, string, bool) -> 400 invalid_argument
            for bad_val in (0, -3, "bad", True, 2.5):
                r_bad = client.post(
                    "/api/actions/read_pages",
                    json={"params": {"engine": "litellm:gemini/gemini-2.5-flash", "parallel": bad_val}},
                )
                assert r_bad.status_code == 400, f"expected 400 for parallel={bad_val!r}, got {r_bad.status_code}"
                assert r_bad.json()["code"] == "invalid_argument"

    calls = [json.loads(ln) for ln in ocr_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [(c["engine"], c["parallel"]) for c in calls] == [
        ("litellm:gemini/gemini-2.5-flash", 8),
        ("rapidocr", None),
        ("litellm:gemini/gemini-2.5-flash", 4),
        ("litellm:gemini/gemini-2.5-flash", 8),
    ]


# ---------------------------------------------------------------------------
# 2. Extract optional instruction / instructions alias (`extract.py`, #16148)
# ---------------------------------------------------------------------------


def test_extract_forwards_instruction_and_instructions_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_log = tmp_path / "extract_calls.jsonl"
    monkeypatch.setenv("MARQUIS_TEST_EXTRACT_LOG", str(ext_log))
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "import json, os\n"
            "from pathlib import Path\n"
            "import laceleaf_tools\n"
            "from laceleaf_tools import register_extractor\n"
            "_log = Path(os.environ['MARQUIS_TEST_EXTRACT_LOG'])\n"
            "_orig_extract = laceleaf_tools.extract\n"
            "def _wrapped_extract(*args, **kwargs):\n"
            "    with _log.open('a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps({'instruction': kwargs.get('instruction'), 'source': kwargs.get('source'), 'input': kwargs.get('input')}) + '\\n')\n"
            "    return _orig_extract(*args, **kwargs)\n"
            "laceleaf_tools.extract = _wrapped_extract\n"
            "def _stub_ext(system_prompt, user_content, **_):\n"
            "    text = str(user_content or '')\n"
            "    if 'hydrant' in text:\n"
            "        return {'found': [{'field': 'issue', 'quote': 'broken hydrant', 'value': 'hydrant', 'column': 'notes'}]}\n"
            "    if 'Acme Paving' in text:\n"
            "        return {'found': [{'field': 'vendor', 'quote': 'Acme Paving', 'value': 'Acme Paving', 'page': 1}]}\n"
            "    return {'found': []}\n"
            "register_extractor('gf_ext_instr', _stub_ext)\n"
        ),
    )

    csv_path = tmp_path / "complaints.csv"
    csv_path.write_text("id,notes\nc1,Resident reported broken hydrant yesterday.\n", encoding="utf-8")
    pdf_path = _make_clean_pdf(tmp_path / "invoice.pdf")

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([csv_path, pdf_path])
        wait_for_text_reading(rt)
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # 1. Explicit `instruction` on tabular source (whitespace trimmed)
            r1 = client.post(
                "/api/actions/extract_fields",
                json={
                    "params": {
                        "table": "ext_one",
                        "fields": ["issue"],
                        "source_table": "complaints",
                        "engine": "gf_ext_instr",
                        "instruction": "  Focus only on infrastructure defects  ",
                    }
                },
            )
            assert r1.status_code == 200
            assert r1.json()["result"]["rows"] == 1

            # 2. `instructions` alias on tabular source
            r2 = client.post(
                "/api/actions/extract_fields",
                json={
                    "params": {
                        "table": "ext_two",
                        "fields": ["issue"],
                        "source_table": "complaints",
                        "engine": "gf_ext_instr",
                        "instructions": "  Use lowercase labels  ",
                    }
                },
            )
            assert r2.status_code == 200
            assert r2.json()["result"]["rows"] == 1

            # 3. `instructions` alias on page_text (document) branch
            r3 = client.post(
                "/api/actions/extract_fields",
                json={
                    "params": {
                        "table": "ext_docs",
                        "fields": {"vendor": "VARCHAR"},
                        "engine": "gf_ext_instr",
                        "instructions": "  Extract vendor legal name  ",
                    }
                },
            )
            assert r3.status_code == 200
            assert r3.json()["result"]["rows"] == 1

            # 4. Blank instruction -> empty string
            r4 = client.post(
                "/api/actions/extract_fields",
                json={
                    "params": {
                        "table": "ext_blank",
                        "fields": ["issue"],
                        "source_table": "complaints",
                        "engine": "gf_ext_instr",
                        "instruction": "   ",
                    }
                },
            )
            assert r4.status_code == 200

    calls = [json.loads(ln) for ln in ext_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [c["instruction"] for c in calls] == [
        "Focus only on infrastructure defects",
        "Use lowercase labels",
        "Extract vendor legal name",
        "",
    ]


# ---------------------------------------------------------------------------
# 3. Chromium E2E: OCR a file from the selection bar, then read its text layer
# ---------------------------------------------------------------------------


_OCR_TEXT_LAYER_JS = r"""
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
  const actionPosts = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/api/actions/")) actionPosts.push({ url: req.url(), body: req.postDataJSON() });
    });
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // Before OCR the scan has no text, so Search finds nothing
    const hitsBeforeOcr = await page.evaluate(async () =>
      (await fetch("/api/search?q=Approved").then((r) => r.json())).hits?.length ?? null);

    // Select the scanned file and run OCR on it from the selection bar
    await page.evaluate((ref) => window.marquis.selectRow("files", ref), cfg.fileRef);
    await page.click("#selbar .sel-file-actions");
    await page.click('#selbar .menu button[data-action="read_pages"]');
    await page.waitForFunction(() => document.querySelector("#shell-modal")?.open && document.querySelector("#action-run-btn"), null, { timeout: 15000 });
    await page.click("#action-run-btn");
    await page.waitForFunction(() =>
      Boolean(document.querySelector('#job-toasts .job-toast[data-action="read_pages"][data-status="done"]')),
      null, { timeout: 30000 });

    // Search now finds the OCR'd line; the hit's page viewer shows the new text layer
    await page.evaluate(() => window.marquis.openPanes([{ kind: "search", q: "Municipal" }]));
    await page.waitForFunction(() => document.querySelectorAll("#search-results .tt-row").length === 1, null, { timeout: 15000 });
    await page.waitForFunction(() => {
      const words = Array.from(document.querySelectorAll("#search-viewer .laceleaf-page-text > span:not(.laceleaf-page-sep)")).map((el) => el.textContent);
      return words.includes("Approved") && words.includes("9042");
    }, null, { timeout: 15000 });
    const afterWords = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#search-viewer .laceleaf-page-text > span:not(.laceleaf-page-sep)")).map((el) => el.textContent)
    );

    // Drag-select across the newly OCR'd line ("Approved Municipal Contract 9042") on the page image.
    // The search highlight box sits over "Municipal", inside the drag, so the drag starts and ends on plain words.
    const dragBox = await page.evaluate(() => {
      const words = Array.from(document.querySelectorAll("#search-viewer .laceleaf-page-text > span:not(.laceleaf-page-sep)"));
      const startEl = words.find((el) => el.textContent === "Approved") || words[0];
      const endEl = words.find((el) => el.textContent === "9042") || words[words.length - 1];
      startEl.scrollIntoView({ block: "center" });
      const first = startEl.getBoundingClientRect();
      const last = endEl.getBoundingClientRect();
      return { x1: first.left + 2, y1: first.top + first.height / 2, x2: last.right - 2, y2: last.top + last.height / 2 };
    });
    await page.mouse.move(dragBox.x1, dragBox.y1);
    await page.mouse.down();
    await page.mouse.move(dragBox.x2, dragBox.y2, { steps: 10 });
    await page.mouse.up();
    const selectedText = await page.evaluate(() => (window.getSelection()?.toString() || "").replace(/\s+/g, " ").trim());

    console.log(JSON.stringify({
      ok: true,
      hitsBeforeOcr,
      actionPosts,
      afterWords,
      selectedText,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_ocr_from_selection_bar_fills_text_layer(tmp_path: Path) -> None:
    scan_pdf = tmp_path / "scanned_contract.pdf"
    _write_scanned_pdf(scan_pdf, "SCANNED CONTRACT", ["Approved Municipal Contract 9042"])

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([scan_pdf])
        wait_for_text_reading(rt)
        file_ref = rt.run_sql("SELECT unit_ref FROM files WHERE file = 'scanned_contract.pdf'")["rows"][0]["unit_ref"]
        out = _run_pw(_OCR_TEXT_LAYER_JS, {"url": srv.url, "fileRef": file_ref})

    assert out["ok"] is True
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    assert out["hitsBeforeOcr"] == 0
    [post] = [p for p in out["actionPosts"] if "/api/actions/read_pages" in p["url"]]
    assert post["body"]["params"]["files"] == ["scanned_contract.pdf"]
    assert "Approved" in out["afterWords"] and "9042" in out["afterWords"]
    assert "Approved Municipal Contract 9042" in out["selectedText"]


def test_extract_discovery_configured_model_and_empty_result(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from marquis.agent import AgentDeps, create_agent

    _install_child_sitecustomize(monkeypatch, tmp_path, """
import laceleaf_tools
from laceleaf_tools import register_extractor
original = laceleaf_tools.extract
def checked(**kwargs):
    assert kwargs["model"] == "test/configured"
    return original(**kwargs)
def unmatched(system_prompt, user_content, **kwargs):
    return {"found": []}
laceleaf_tools.extract = checked
register_extractor("unmatched", unmatched)
""")
    with ShellRuntime(tmp_path / "project", extract_model="test/configured") as rt:
        rt.upload_files([_make_clean_pdf(tmp_path / "a.pdf")])
        wait_for_text_reading(rt)
        tools = create_agent("test")._function_toolset.tools
        ctx = SimpleNamespace(deps=AgentDeps(rt))
        info = tools["describe_action"].function(ctx, "extract_fields")
        assert info["default_model"] == "test/configured"
        assert {p["name"] for p in info["params"] if p.get("required")} == {"fields", "table"}
        run = tools["run_action"].function
        params = {"fields": "sender, recipient", "table": "letters", "engine": "unmatched"}
        missing = run(ctx, "extract_fields", {**params, "files": ["missing.pdf"]}, wait=True)
        assert missing["result"]["rows"] == 0
        assert "No matching document text" in missing["result"]["message"]
        assert "letters" not in rt.bucket.names()
        empty = run(ctx, "extract_fields", {**params, "files": ["a.pdf"]}, wait=True)
        assert empty["result"]["rows"] == 1, empty
        assert "No matching fields" in empty["result"]["message"]
        assert rt.jobs.get_job(empty["job_id"])["rows"] == 1
        assert rt.jobs.get_job(empty["job_id"])["message"] == empty["result"]["message"]
