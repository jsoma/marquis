"""Real-Chromium E2E tests for the Marquis split-pane shell: jobs tray and Stop, reconnect, uploads, Search,
the Table view in a pane, and recordings in a source pane."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import fake_action
from fixtures_corpus import _build_pdf, generate_messy_corpus, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer

from browser_helpers import _install_child_sitecustomize, _make_mp4, _make_multipage_pdf, _make_wav, _run_pw


# ---------------------------------------------------------------------------
# 1. Codex #15923: a running job stays in the jobs tray across pane changes; Stop kills its child
# ---------------------------------------------------------------------------


_CODEX_15923_JS = r"""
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
  const stopRequests = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => {
      if (res.url().includes("/api/jobs/") && res.url().endsWith("/stop")) {
        stopRequests.push({ url: res.url(), status: res.status() });
      }
    });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // Start the slow 2-unit job from the topbar Actions picker
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "files", as: "table" }]));
    await page.click("#shell-actions-btn");
    await page.click(`#shell-modal [data-modal="actions-picker"] button[data-action="${cfg.action}"]`);
    await page.waitForFunction(() => document.querySelector("#shell-modal")?.open && document.querySelector("#action-run-btn"), null, { timeout: 15000 });
    await page.click("#action-run-btn");

    // Wait for #job-toasts to show live progress (1 / 2) and a Stop button
    await page.waitForFunction(() => {
      const bar = document.querySelector("#job-toasts");
      const pill = bar?.querySelector('.job-toast[data-status="running"]');
      const prog = pill?.querySelector(".job-toast-detail")?.textContent || "";
      const stopBtn = pill?.querySelector("[data-stop-job]");
      return bar && !bar.hidden && pill && prog.includes("1 / 2") && Boolean(stopBtn);
    }, null, { timeout: 20000 });

    const jobId = await page.getAttribute('#job-toasts .job-toast[data-status="running"]', "data-job-id");
    const progressOnFiles = await page.textContent('#job-toasts .job-toast[data-status="running"] .job-toast-detail');

    const stoppable = (jid) => {
      const pill = document.querySelector(`#job-toasts .job-toast[data-job-id="${jid}"][data-status="running"]`);
      return Boolean(pill && pill.querySelector("[data-stop-job]") && !document.querySelector("#job-toasts").hidden);
    };

    // Replace the panes with Search, then with a split of two panes -> job stays visible and stoppable
    await page.evaluate(() => window.marquis.openPanes([{ kind: "search" }]));
    await page.waitForFunction(() => Boolean(document.querySelector(".pane #search-q")), null, { timeout: 10000 });
    const visibleOnSearch = await page.evaluate(stoppable, jobId);

    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "files", as: "table" }, { kind: "search" }]));
    await page.waitForFunction(() => document.querySelectorAll("#panes .pane").length === 2, null, { timeout: 10000 });
    const visibleOnSplit = await page.evaluate(stoppable, jobId);

    // A data_changed refresh while the job runs keeps it in the tray
    await page.evaluate(async () => {
      await fetch("/api/tables/ping_tbl", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: ["id"], rows: [{ id: "p1", v: 1 }] }),
      });
    });
    await page.waitForFunction(async () => Boolean((await fetch("/api/state").then((r) => r.json())).tables?.ping_tbl), null, { timeout: 10000 });
    await page.waitForTimeout(300);
    const visibleAfterRefresh = await page.evaluate(stoppable, jobId);

    // Click Stop on that exact job in #job-toasts and await the HTTP 200 stop response
    const [stopResp] = await Promise.all([
      page.waitForResponse((res) => res.url().includes(`/api/jobs/${jobId}/stop`)),
      page.click(`#job-toasts .job-toast[data-job-id="${jobId}"] [data-stop-job]`),
    ]);
    stopRequests.push({ url: stopResp.url(), status: stopResp.status() });
    await page.waitForFunction((jid) => {
      const pill = document.querySelector(`#job-toasts .job-toast[data-job-id="${jid}"]`);
      return pill && pill.dataset.status === "stopped";
    }, jobId, { timeout: 15000 });

    const stoppedPillText = await page.textContent(`#job-toasts .job-toast[data-job-id="${jobId}"]`);

    console.log(JSON.stringify({
      ok: true,
      jobId,
      progressOnFiles,
      visibleOnSearch,
      visibleOnSplit,
      visibleAfterRefresh,
      stopRequests,
      stoppedPillText,
      consoleErrors,
      pageErrors,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_codex_15923_jobs_tray_survives_pane_changes_and_stop(tmp_path: Path) -> None:
    wav1 = _make_wav(tmp_path / "1.wav", duration_s=0.5, freq_hz=440.0)
    wav2 = _make_wav(tmp_path / "2.wav", duration_s=0.5, freq_hz=660.0)
    pid_file = tmp_path / "child_pid.txt"
    proj = tmp_path / "proj"

    with ShellRuntime(proj) as rt:
        rt.upload_files([wav1, wav2])

        # Slow 2-unit Laceleaf action in place of transcribe: unit 1 commits cleanly, emits 1/2 progress,
        # records the child PID, then waits on unit 2
        fake_action(
            rt,
            "transcribe",
            (
                '"""Process 2 audio files in Laceleaf; pause on 2nd file when block=True."""\n'
                "import os, time\n"
                "from pathlib import Path\n"
                "import laceleaf\n"
                "from marquis.actions.helpers import progress_callback\n\n"
                "def run(bucket, params):\n"
                '    block = bool(params.get("block", True))\n'
                f'    pid_file = Path({str(pid_file)!r})\n'
                "    @laceleaf.tool(columns={'label': str}, version='1')\n"
                "    def tag_clip(doc):\n"
                "        name = doc.file\n"
                '        if name == "2.wav" and block:\n'
                '            pid_file.write_text(str(os.getpid()), encoding="utf-8")\n'
                "            for _ in range(600):\n"
                "                time.sleep(0.05)\n"
                '        return {"label": f"done:{name}"}\n'
                '    rel = bucket.run(tag_clip, over=bucket["files"].order("file"), into="audio_work", reuse=True, parallel=1, on_progress=progress_callback("audio_work"))\n'
                '    return {"processed": int(rel.summary.processed), "reused": int(rel.summary.reused), "rows": int(rel.count())}\n'
            ),
        )

        with ShellServer(rt) as srv:
            out = _run_pw(_CODEX_15923_JS, {"url": srv.url, "action": "transcribe"})

            assert out["ok"] is True
            assert out["pageErrors"] == []
            assert "1 / 2" in out["progressOnFiles"]
            assert out["visibleOnSearch"] is True
            assert out["visibleOnSplit"] is True
            assert out["visibleAfterRefresh"] is True

            # Clicking Stop in #job-toasts called POST /api/jobs/{job_id}/stop, killed child PID cleanly
            assert any(r["status"] == 200 and f"/api/jobs/{out['jobId']}/stop" in r["url"] for r in out["stopRequests"])
            assert "Stopped" in out["stoppedPillText"]

            assert pid_file.is_file()
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 5.0
            dead = False
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    dead = True
                    break
                time.sleep(0.05)
            assert dead, f"orphan action child PID {child_pid} still alive after Stop"

            # Re-running reuses Laceleaf's already-committed unit 1!
            rerun = rt.run_action("transcribe", {"block": False})
            assert rerun["ok"] is True
            assert rerun["result"]["reused"] == 1
            assert rerun["result"]["processed"] == 1
            assert rerun["result"]["rows"] == 2


# ---------------------------------------------------------------------------
# 2. Codex #15913: a clip playing in the source pane survives data_changed refreshes
# ---------------------------------------------------------------------------


_CODEX_15913_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
  });
  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // Select a sampled frame and play its clip in a source pane
    await page.evaluate(async (key) => {
      await window.marquis.openPanes([{ kind: "table", table: "frames", as: "clips" }]);
      await window.marquis.selectRow("frames", key);
    }, cfg.frameKey);
    await page.locator("#selbar button", { hasText: "Play clip" }).click();
    await page.waitForFunction(() => {
      const media = document.querySelector(".pane laceleaf-player")?.querySelector("audio, video");
      return media && media.readyState >= 1;
    }, null, { timeout: 15000 });
    // The frame's clip has played; the reporter scrubs on to 10s and keeps watching
    await page.evaluate(() => document.querySelector(".pane laceleaf-player").seek(10));
    await page.waitForFunction(() => {
      const media = document.querySelector(".pane laceleaf-player")?.querySelector("audio, video");
      return media && Math.abs(media.currentTime - 10) < 0.5;
    }, null, { timeout: 10000 });
    await page.evaluate(() => {
      const player = document.querySelector(".pane laceleaf-player");
      window.__origPlayer = player;
      window.__origMediaEl = player.querySelector("audio, video");
      window.__origSrc = player.src;
    });

    const perRefresh = [];
    for (let i = 1; i <= 3; i += 1) {
      const before = await page.evaluate(() => window.__origMediaEl.currentTime);
      await page.evaluate(async (idx) => {
        await fetch("/api/tables/unrelated_feed", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: ["id"], rows: [{ id: `row_${idx}`, val: idx }] }),
        });
      }, i);
      // The shell refetches /api/state on data_changed; wait for that and the redraw after it
      await page.waitForResponse((res) => res.url().endsWith("/api/state"), { timeout: 10000 });
      await page.waitForTimeout(300);
      const snap = await page.evaluate((prev) => {
        const player = document.querySelector(".pane laceleaf-player");
        const media = player?.querySelector("audio, video");
        return {
          samePlayer: player === window.__origPlayer,
          sameMediaNode: media === window.__origMediaEl,
          sameSrc: player?.src === window.__origSrc,
          keptPosition: Boolean(media && Math.abs(media.currentTime - prev) < 0.5),
          before: prev,
          after: media?.currentTime ?? null,
        };
      }, before);
      perRefresh.push(snap);
    }

    console.log(JSON.stringify({ ok: true, perRefresh, consoleErrors, pageErrors, badResponses }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_codex_15913_source_pane_playback_survives_data_changed(tmp_path: Path) -> None:
    mp4 = _make_mp4(tmp_path / "interview.mp4", duration_s=20)
    proj = tmp_path / "proj"

    with ShellRuntime(proj) as rt:
        rt.upload_files([mp4])
        assert rt.run_action("sample_frames", {"every": 5})["ok"] is True
        frame = rt.run_sql("SELECT unit_ref, t0 FROM frames ORDER BY t0 LIMIT 1")["rows"][0]
        with ShellServer(rt) as srv:
            out = _run_pw(_CODEX_15913_JS, {"url": srv.url, "frameKey": frame["unit_ref"], "t0": float(frame["t0"])})
            assert out["ok"] is True
            assert out["consoleErrors"] == []
            assert out["pageErrors"] == []
            assert out["badResponses"] == []
            assert len(out["perRefresh"]) == 3
            for item in out["perRefresh"]:
                assert item["samePlayer"] is True, item
                assert item["sameMediaNode"] is True, item
                assert item["sameSrc"] is True, item
                assert item["keptPosition"] is True, f"position {item['before']} -> {item['after']}"


# ---------------------------------------------------------------------------
# 3. Multi-tab reconnect recovery (Tab A offline mid-answer + Tab B turn + active jobs)
# ---------------------------------------------------------------------------


_MULTI_TAB_RECONNECT_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
// The chat panel lists every turn from every tab; read the reply of the turn whose prompt matches.
const replyFor = (prompt) => {
  const turn = Array.from(document.querySelectorAll("#chat-log .chat-turn"))
    .find((t) => t.querySelector(".chat-user")?.textContent === prompt);
  return (turn?.querySelector(".chat-reply")?.textContent || "").trim();
};

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const consoleErrors = [];
  const pageErrors = [];
  const tabARecoveryUrls = [];
  let tabAWentOffline = false;
  try {
    const ctxA = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const ctxB = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const pageA = await ctxA.newPage();
    const pageB = await ctxB.newPage();
    pageA.on("pageerror", (e) => pageErrors.push(`A:${e?.message || e}`));
    pageB.on("pageerror", (e) => pageErrors.push(`B:${e?.message || e}`));
    pageA.on("response", (res) => {
      const url = res.url();
      if (!tabAWentOffline || !res.ok()) return;
      if (url.includes("/api/turns/") || url.endsWith("/api/jobs") || url.endsWith("/api/state")) {
        tabARecoveryUrls.push(url);
      }
    });

    await pageA.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await pageA.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await pageA.evaluate(() => fetch("/test/mark-sse-a", { method: "POST" }));
    await pageB.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await pageB.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // Tab A opens the files table beside Search and selects the long report
    await pageA.evaluate(async (ref) => {
      await window.marquis.openPanes([{ kind: "table", table: "files", as: "table" }, { kind: "search", q: "report" }]);
      await window.marquis.selectRow("files", ref);
    }, cfg.fileRef);
    await pageA.waitForFunction(() => (document.querySelector("#selbar .what")?.textContent || "").includes("long_report.pdf"), null, { timeout: 10000 });
    const tabAId = await pageA.evaluate(() => window.marquis.tabId);

    // Tab A submits Question A and waits for POST /api/ask to return turn_id (button re-enabled)
    await pageA.fill("#prompt-input", "Question A from the report");
    await pageA.click("#prompt-submit");
    await pageA.waitForFunction(() =>
      Array.from(document.querySelectorAll("#chat-log .chat-turn")).some((t) =>
        !t.dataset.turnId.startsWith("local_") &&
        t.querySelector(".chat-user")?.textContent === "Question A from the report" &&
        (t.dataset.status === "queued" || t.dataset.status === "working")) &&
      document.querySelector("#prompt-submit")?.disabled === false,
      null, { timeout: 10000 }
    );

    // Take Tab A truly offline via CDP + drop Tab A's server-side SSE socket so Tab A misses all events while offline
    const cdpA = await ctxA.newCDPSession(pageA);
    await cdpA.send("Network.enable");
    tabAWentOffline = true;
    await cdpA.send("Network.emulateNetworkConditions", {
      offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0,
    });
    await pageB.evaluate(() => fetch("/test/drop-sse-a", { method: "POST" }));
    await pageA.waitForFunction(() => window.__marquisSseReady === false, null, { timeout: 10000 });

    // While Tab A is offline, Tab B submits Question B (server releases Turn A first, starts a background job, then completes Turn B)
    await pageB.fill("#prompt-input", "Question B while Tab A offline");
    await pageB.click("#prompt-submit");
    await pageB.waitForFunction(`(${replyFor})("Question B while Tab A offline").includes("Exact reply for Tab B")`, null, { timeout: 15000 });

    // Start a slow background job from Tab B so Tab A must also recover active jobs via GET /api/jobs!
    await pageB.evaluate((name) => {
      fetch(`/api/actions/${name}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ params: {} }) }).catch(() => {});
    }, cfg.holdAction);
    await pageB.waitForFunction(() => Boolean(document.querySelector('#job-toasts .job-toast[data-status="running"]')), null, { timeout: 15000 });

    // Bring Tab A back online -> recovers Tab A's exact pending reply via GET /api/turns/{id} AND active job via GET /api/jobs!
    await cdpA.send("Network.emulateNetworkConditions", {
      offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1,
    });

    await pageA.waitForFunction(
      `(${replyFor})("Question A from the report").includes("Exact reply for Tab A") && Boolean(document.querySelector('#job-toasts .job-toast[data-status="running"]'))`,
      null, { timeout: 20000 });

    const tabAReply = await pageA.evaluate(replyFor, "Question A from the report");
    const tabBReply = await pageB.evaluate(replyFor, "Question B while Tab A offline");
    const tabAJobAction = await pageA.getAttribute('#job-toasts .job-toast[data-status="running"]', "data-action");

    console.log(JSON.stringify({
      ok: true,
      tabAReply,
      tabBReply,
      tabAJobAction,
      tabAId,
      tabARecoveryUrls,
      consoleErrors,
      pageErrors,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_multi_tab_selection_context_and_mid_answer_reconnect(tmp_path: Path) -> None:
    pdf_path = _make_multipage_pdf(tmp_path / "long_report.pdf", n_pages=15)
    gate_job = tmp_path / "release_bg_job"
    proj = tmp_path / "proj"

    captured_contexts: list[dict[str, Any]] = []
    turn_a_gate = threading.Event()

    with ShellRuntime(proj) as rt:
        rt.upload_files([pdf_path])
        wait_for_text_reading(rt)
        file_ref = rt.run_sql("SELECT unit_ref FROM files WHERE file = 'long_report.pdf'")["rows"][0]["unit_ref"]
        # A slow background job in place of classify
        fake_action(
            rt,
            "classify",
            (
                '"""Stay running until gate file appears."""\n'
                "import time\n"
                "from pathlib import Path\n"
                "from marquis._action_runner import report_progress\n"
                "def run(bucket, params):\n"
                f'    gate = Path({str(gate_job)!r})\n'
                '    report_progress({"phase": "bg_hold", "done": 1, "total": 2, "label": "holding (1/2)"})\n'
                "    for _ in range(400):\n"
                "        if gate.exists():\n"
                '            return {"done": True}\n'
                "        time.sleep(0.05)\n"
                '    return {"done": False}\n'
            ),
        )

        # Hold Turn A until Turn B arrives, OR release when /api/ask receives Question B!
        orig_submit = rt.submit_ask_async

        async def _wrapped_submit(payload: dict[str, Any]) -> dict[str, Any]:
            if "Question B" in str(payload.get("prompt", "")):
                turn_a_gate.set()
            return await orig_submit(payload)

        rt.submit_ask_async = _wrapped_submit  # type: ignore[method-assign]

        async def _handler(turn: dict[str, Any]) -> None:
            captured_contexts.append({"prompt": turn["prompt"], "ui_context": turn.get("ui_context")})
            if "Question A" in turn["prompt"]:
                await __import__("asyncio").to_thread(turn_a_gate.wait, 15.0)
                rt.complete_turn(turn["id"], "Exact reply for Tab A")
            else:
                rt.complete_turn(turn["id"], "Exact reply for Tab B")

        rt.agent_handler = _handler

        with ShellServer(rt) as srv:
            from starlette.responses import JSONResponse

            tab_a_subs: list[Any] = []

            async def _mark_sse_a(_req: Any) -> Any:
                with rt.events._lock:
                    tab_a_subs.clear()
                    tab_a_subs.extend(rt.events._subs)
                return JSONResponse({"ok": True, "count": len(tab_a_subs)})

            async def _drop_sse_a(_req: Any) -> Any:
                for loop, q in list(tab_a_subs):
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(q.put_nowait, None)
                return JSONResponse({"ok": True})

            srv.app.add_route("/test/mark-sse-a", _mark_sse_a, methods=["POST"])
            srv.app.add_route("/test/drop-sse-a", _drop_sse_a, methods=["POST"])
            try:
                out = _run_pw(_MULTI_TAB_RECONNECT_JS, {"url": srv.url, "fileRef": file_ref, "holdAction": "classify"})
            finally:
                gate_job.write_text("go", encoding="utf-8")

            assert out["ok"] is True
            assert out["pageErrors"] == []
            assert out["tabAReply"] == "Exact reply for Tab A"
            assert out["tabBReply"] == "Exact reply for Tab B"
            assert out["tabAJobAction"] == "classify"
            # The chat panel applies every turn in /api/state, so the finished Turn A usually arrives there;
            # GET /api/turns/{id} is only the fallback for a pending turn missing from state.
            assert any("/api/turns/" in u or u.endswith("/api/state") for u in out["tabARecoveryUrls"])
            # Jobs are recovered from the same /api/state response (it lists every job).
            assert any(u.endswith("/api/state") for u in out["tabARecoveryUrls"])

            ctx_a = next(c["ui_context"] for c in captured_contexts if "Question A" in c["prompt"])
            # The turn carries Tab A's own panes and selection
            assert ctx_a["tab_id"] == out["tabAId"]
            assert ctx_a["panes"] == [{"kind": "table", "table": "files", "as": "table"}, {"kind": "search", "q": "report"}]
            assert ctx_a["selection"] == {"table": "files", "key": file_ref}
            ctx_b = next(c["ui_context"] for c in captured_contexts if "Question B" in c["prompt"])
            assert ctx_b["tab_id"] != out["tabAId"]
            assert ctx_b["selection"] is None


# ---------------------------------------------------------------------------
# 4. Uploads, Search and chat context: reserved files.csv, a mixed batch, text + media hits
# ---------------------------------------------------------------------------


_UPLOAD_SEARCH_E2E_JS = r"""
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
  const replied = (prompt) => Array.from(document.querySelectorAll("#chat-log .chat-turn .chat-reply")).some((r) => (r.textContent || "").includes(`ACK:${prompt}`));
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));
    page.on("response", (res) => { if (res.status() >= 400) badResponses.push({ status: res.status(), url: res.url() }); });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // 1. Upload reserved files.csv first -> allocates table_files and opens it in a pane
    await page.setInputFiles("#shell-file-picker", [cfg.reservedCsv]);
    await page.waitForFunction(() =>
      window.marquis.workspace().panes.some((p) => p.kind === "table" && p.table === "table_files") &&
      document.querySelector(".pane #table-view")?.dataset.table === "table_files",
      null, { timeout: 15000 });
    const tableAfterReserved = await page.evaluate(() => document.querySelector(".pane #table-view")?.dataset.table);

    // 2. Upload a.txt + Unicode PDF + clean PDF + scanned PDF + 3 wavs + mp4
    await page.setInputFiles("#shell-file-picker", cfg.batchFiles);
    await page.waitForFunction((n) => (document.querySelector("#shell-notices")?.textContent || "").includes(`Uploaded ${n} files`), cfg.batchFiles.length, { timeout: 25000 });
    const uploadNotice = (await page.textContent("#shell-notices")).trim();
    const filesCount = await page.evaluate(async () => (await fetch("/api/state").then((r) => r.json())).files_count);

    // Transcribe two of the recordings so Search has media hits
    const transcribe = await page.evaluate(async () => {
      const r = await fetch("/api/actions/transcribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: { files: ["clip_whole.wav", "clip_seg.wav"] } }),
      });
      return { status: r.status, body: await r.json() };
    });

    // 3. Ask with the clean PDF selected -> the turn carries this tab's selection
    const pdfRef = await page.evaluate(async () => (await fetch("/test/pdf-ref").then((r) => r.json())).ref);
    await page.evaluate((ref) => window.marquis.selectRow("files", ref), pdfRef);
    await page.fill("#prompt-input", "ASK_FROM_FILE");
    await page.click("#prompt-submit");
    await page.waitForFunction(`(${replied})("ASK_FROM_FILE")`, null, { timeout: 15000 });

    // 4. Search: text + media transcript hits, table filter only role==="table", typed query survives data_changed
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(() => Boolean(document.querySelector(".pane #search-table")), null, { timeout: 15000 });
    const searchTableOptions = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#search-table option")).map((o) => o.value).filter(Boolean)
    );

    await page.fill("#search-q", "harbor");
    await page.click('#search-form button[type="submit"]');
    await page.waitForFunction(() => document.querySelectorAll("#search-results .tt-row").length >= 2, null, { timeout: 15000 });
    const searchRows = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#search-results .tt-row")).map((tr) => tr.innerText.trim())
    );

    await page.fill("#prompt-input", "ASK_FROM_SEARCH");
    await page.click("#prompt-submit");
    await page.waitForFunction(`(${replied})("ASK_FROM_SEARCH")`, null, { timeout: 15000 });

    // Typed query in #search-q MUST survive unrelated data_changed!
    await page.fill("#search-q", "keep my typed query");
    await page.evaluate(async () => {
      await fetch("/api/tables/table_files", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rows: [{ name: "delta", val: 9 }] }),
      });
    });
    await page.waitForResponse((res) => res.url().endsWith("/api/state"), { timeout: 10000 });
    await page.waitForTimeout(400);
    const preservedQuery = await page.inputValue("#search-q");

    console.log(JSON.stringify({
      ok: true,
      tableAfterReserved,
      uploadNotice,
      filesCount,
      transcribe,
      searchTableOptions,
      searchRows,
      preservedQuery,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_uploads_search_and_chat_context_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from pathlib import Path\n"
            "from laceleaf_tools import register_ocr_engine\n"
            "from laceleaf_tools import register_transcriber\n"
            "def _ocr(img, **_):\n"
            '    return "Harbor Asphalt LLC scanned paving contract $88,400.00"\n'
            'register_ocr_engine("rapidocr", _ocr)\n'
            "def _tr(path, **_):\n"
            "    size = Path(path).stat().st_size\n"
            "    if size < 18000:\n"
            '        return [{"t0": 0.0, "t1": 0.4, "text": "harbor hearing full recording", "timing": "whole"}]\n'
            '    return [{"t0": 0.0, "t1": 0.5, "text": "harbor timed segment one", "timing": "segments"}]\n'
            'register_transcriber("faster-whisper", _tr)\n'
        ),
    )

    reserved_csv = tmp_path / "files.csv"
    reserved_csv.write_text("name,val\nalpha,1\n", encoding="utf-8")

    corpus = generate_messy_corpus(tmp_path / "corpus")
    clean_pdf = corpus[0]  # contract_01_oak_st_paving.pdf
    scan_pdf = next(p for p in corpus if p.name == "scan_09_harbor_asphalt.pdf")

    unicode_pdf = tmp_path / "résumé_日本語.pdf"
    unicode_pdf.write_bytes(
        _build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", "Unicode harbor contract memo", (0, 0, 0))]}])
    )
    txt_file = tmp_path / "a.txt"
    txt_file.write_text("Follow-up text document after files.csv", encoding="utf-8")
    wav_whole = _make_wav(tmp_path / "clip_whole.wav", duration_s=0.4)
    wav_seg = _make_wav(tmp_path / "clip_seg.wav", duration_s=0.8)
    wav_fail = _make_wav(tmp_path / "clip_fail.wav", duration_s=1.2)
    mp4_vid = _make_mp4(tmp_path / "clip_vid.mp4", duration_s=2)

    batch_files = [txt_file, unicode_pdf, clean_pdf, scan_pdf, wav_whole, wav_seg, wav_fail, mp4_vid]
    captured_asks: list[dict[str, Any]] = []
    proj = tmp_path / "proj"

    with ShellRuntime(proj) as rt:
        async def _handler(turn: dict[str, Any]) -> None:
            captured_asks.append({"prompt": turn["prompt"], "ui_context": turn.get("ui_context")})
            rt.complete_turn(turn["id"], f"ACK:{turn['prompt']}")

        rt.agent_handler = _handler
        with ShellServer(rt) as srv:
            # The clean PDF's unit_ref exists only after the browser uploads it
            from starlette.responses import JSONResponse

            async def _pdf_ref(_req: Any) -> Any:
                rows = rt.run_sql("SELECT unit_ref FROM files WHERE file = ?", [clean_pdf.name])["rows"]
                return JSONResponse({"ref": rows[0]["unit_ref"] if rows else None})

            srv.app.add_route("/test/pdf-ref", _pdf_ref, methods=["GET"])
            out = _run_pw(
                _UPLOAD_SEARCH_E2E_JS,
                {
                    "url": srv.url,
                    "reservedCsv": str(reserved_csv),
                    "batchFiles": [str(p) for p in batch_files],
                },
            )
            pdf_ref = rt.run_sql("SELECT unit_ref FROM files WHERE file = ?", [clean_pdf.name])["rows"][0]["unit_ref"]

            assert out["ok"] is True
            assert out["pageErrors"] == []
            assert out["consoleErrors"] == []
            assert out["badResponses"] == []
            assert not (proj / "uploads").exists()
            assert out["tableAfterReserved"] == "table_files"
            assert f"Uploaded {len(batch_files)} files" in out["uploadNotice"]
            assert out["filesCount"] == len(batch_files)
            assert out["transcribe"]["status"] == 200

            # Search table filter lists strictly role==="table" (table_files), never system/layer tables
            assert out["searchTableOptions"] == ["table_files"]
            # Search returned both text (page_text) and media (transcripts) hits
            assert any("clip_" in r for r in out["searchRows"])
            assert any(".pdf" in r for r in out["searchRows"])
            assert out["preservedQuery"] == "keep my typed query"

            # Each ask sends this tab's panes and selection as ui_context
            ask_file = next(a["ui_context"] for a in captured_asks if a["prompt"] == "ASK_FROM_FILE")
            assert ask_file["selection"] == {"table": "files", "key": pdf_ref}
            ask_search = next(a["ui_context"] for a in captured_asks if a["prompt"] == "ASK_FROM_SEARCH")
            assert any(p["kind"] == "search" for p in ask_search["panes"])
            assert ask_search["selection"] == {"table": "files", "key": pdf_ref}


# ---------------------------------------------------------------------------
# 5. Table view in a pane: keyless drop, duplicate-key 400, composite promote,
#    replace mode, CSV text-column extraction (total/partial/ok), uncited clear
# ---------------------------------------------------------------------------


_TABLE_E2E_JS = r"""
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

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // 1. Direct CSV upload into an empty pane -> the pane shows keyless "contracts" with NO "No key" banner
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table" }]));
    await page.waitForFunction(() => Boolean(document.querySelector(".pane .table-picker")), null, { timeout: 10000 });
    await page.setInputFiles("#shell-file-picker", [cfg.csv1]);
    await page.waitForFunction(() =>
      JSON.stringify(window.marquis.workspace().panes) === JSON.stringify([{ kind: "table", table: "contracts", as: "table" }]) &&
      document.querySelector(".pane #table-view")?.dataset.table === "contracts" &&
      document.querySelectorAll("#records-table .tt-row").length === 2,
      null, { timeout: 15000 }
    );
    const hasNoKeyBanner = await page.evaluate(() => (document.body.innerText || "").includes("No key"));
    await page.click("#records-table .tt-row:nth-child(1) .row-open");

    // 2. Flag BOTH rows in #record-inspector
    for (const amt of ["500", "1200"]) {
      await page.locator("#records-table .tt-row", { hasText: amt }).first().click();
      await page.waitForSelector('#record-inspector tr.ti-field[data-name="review_status"] select');
      await page.selectOption('#record-inspector tr.ti-field[data-name="review_status"] select', "flagged");
      await page.waitForFunction((a) =>
        Array.from(document.querySelectorAll("#records-table .tt-row"))
          .some((tr) => tr.innerText.includes(a) && tr.innerText.includes("flagged")),
        amt, { timeout: 10000 }
      );
      if (amt === "1200") {
        const noteBox = page.locator('#record-inspector tr.ti-field[data-name="review_note"] textarea');
        await noteBox.fill("Check duplicate vendor");
        await noteBox.press("Control+Enter");
        await page.waitForTimeout(300);
      }
    }

    // 3. Duplicate-key rejection (vendor alone -> 400) leaves rows intact and form open
    await page.click("#import-update-btn");
    await page.setInputFiles("#import-file", cfg.csv2);
    await page.click('#import-update-form input[name="import_mode"][value="match"]');
    await page.check('#import-key-cols input[value="vendor"]');
    await page.click("#import-submit");
    await page.waitForFunction(() => document.querySelector("#import-status")?.classList.contains("import-err"), null, { timeout: 10000 });
    const dupErr = await page.textContent("#import-status");
    const afterDupReject = await page.evaluate(() => ({
      open: Boolean(document.querySelector('[id$="-import-update"]')?.matches(":popover-open")),
      rowCount: document.querySelectorAll("#records-table .tt-row").length,
    }));

    // 4. Composite-key (vendor, invoice) promotion: unchanged row (1200) keeps unit_ref + flag; changed row (500->550) drops flag!
    await page.check('#import-key-cols input[value="invoice"]');
    await page.click("#import-submit");
    await page.waitForFunction(() =>
      document.querySelectorAll("#records-table .tt-row").length === 3 &&
      !document.querySelector('[id$="-import-update"]')?.matches(":popover-open"),
      null, { timeout: 15000 }
    );
    const rowsAfterPromote = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#records-table .tt-row")).map((tr) => tr.innerText.trim())
    );

    // 5. mode="replace" deletes missing row (Acme 1 / 550) while preserving unchanged row (Acme 2 / 1200) + review_flags
    await page.click("#import-update-btn");
    await page.setInputFiles("#import-file", cfg.csv3);
    await page.check("#import-replace-keyed");
    await page.click("#import-submit");
    await page.waitForFunction(() =>
      document.querySelectorAll("#records-table .tt-row").length === 2 &&
      !document.querySelector('[id$="-import-update"]')?.matches(":popover-open"),
      null, { timeout: 15000 }
    );
    const rowsAfterReplace = await page.evaluate(() =>
      Array.from(document.querySelectorAll("#records-table .tt-row")).map((tr) => tr.innerText.trim())
    );

    // 7. Uncited row clears #record-viewer cleanly via public viewer.src = null
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "cited_mix", as: "table" }]));
    await page.waitForFunction(() => document.querySelectorAll("#records-table .tt-row").length === 2, null, { timeout: 10000 });
    // The new pane has its own Table view instance, so open the record panel again
    await page.locator("#records-table .tt-row", { hasText: "Oak St" }).first().locator(".row-open").click();
    await page.waitForFunction(() => {
      const v = document.querySelector("#record-viewer");
      return Boolean(v && v.src);
    }, null, { timeout: 15000 });
    const citedSrc = await page.evaluate(() => document.querySelector("#record-viewer").src);
    const citedHidden = await page.evaluate(() => document.querySelector("#record-viewer").hidden);

    await page.locator("#records-table .tt-row", { hasText: "Uncited Memo" }).first().click();
    await page.waitForFunction(() => document.querySelector("#record-viewer").src === null, null, { timeout: 10000 });
    const uncitedSrc = await page.evaluate(() => document.querySelector("#record-viewer").src);
    const uncitedHidden = await page.evaluate(() => document.querySelector("#record-viewer").hidden);

    console.log(JSON.stringify({
      ok: true,
      hasNoKeyBanner,
      dupErr,
      afterDupReject,
      rowsAfterPromote,
      rowsAfterReplace,
      citedSrc,
      citedHidden,
      uncitedSrc,
      uncitedHidden,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_table_keyless_promote_extract_and_uncited_viewer_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_extractor\n"
            "def _ext(system_prompt, user_content, **_):\n"
            "    text = str(user_content or '')\n"
            '    if "FAIL_ALL" in text:\n'
            '        raise RuntimeError("total extract boom")\n'
            '    if "FAIL_ONE" in text:\n'
            '        raise RuntimeError("partial row boom")\n'
            '    if "Oak St" in text:\n'
            '        return {"found": [{"field": "label", "quote": "Oak St", "value": "Oak St", "page": 1}]}\n'
            '    if "Uncited Memo" in text:\n'
            '        return {"found": [{"field": "label", "quote": "", "value": "Uncited Memo"}]}\n'
            '    return {"found": [{"field": "topic", "quote": "transit", "value": "transit"}]}\n'
            'register_extractor("litellm", _ext)\n'
        ),
    )

    csv1 = tmp_path / "contracts.csv"
    csv1.write_text("vendor,invoice,amount\nAcme,1,500\nAcme,2,1200\n", encoding="utf-8")
    csv2 = tmp_path / "contracts_v2.csv"
    csv2.write_text("vendor,invoice,amount\nAcme,1,550\nAcme,2,1200\nBeta,3,900\n", encoding="utf-8")
    csv3 = tmp_path / "contracts_v3.csv"
    csv3.write_text("vendor,invoice,amount\nAcme,2,1200\nBeta,3,950\n", encoding="utf-8")

    pdf_cited = tmp_path / "oak.pdf"
    pdf_cited.write_bytes(
        _build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", "Oak St paving contract", (0, 0, 0))]}])
    )
    pdf_uncited = tmp_path / "memo.pdf"
    pdf_uncited.write_bytes(
        _build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", "Uncited Memo cover", (0, 0, 0))]}])
    )

    proj = tmp_path / "proj"
    with ShellRuntime(proj, extract_model="test/stub") as rt:
        rt.upload_files([pdf_cited, pdf_uncited])
        wait_for_text_reading(rt)
        rt.run_action("extract_fields", {"table": "cited_mix", "fields": {"label": "VARCHAR"}, "engine": "litellm"})

        with ShellServer(rt) as srv:
            out = _run_pw(
                _TABLE_E2E_JS,
                {"url": srv.url, "csv1": str(csv1), "csv2": str(csv2), "csv3": str(csv3)},
            )

            assert out["ok"] is True
            assert out["pageErrors"] == []
            assert out["hasNoKeyBanner"] is False

            # Duplicate-key rejection (400) preserved form + rows
            assert out["dupErr"]
            assert out["afterDupReject"] == {"open": True, "rowCount": 2}

            # Composite-key promotion kept flag ONLY on unchanged invoice 2 (1200)
            flagged_promote = [r for r in out["rowsAfterPromote"] if "flagged" in r]
            assert len(flagged_promote) == 1 and "1200" in flagged_promote[0]
            assert any("550" in r and "flagged" not in r for r in out["rowsAfterPromote"])

            # Replace deleted missing row (550), kept unchanged row (1200) flagged
            assert len(out["rowsAfterReplace"]) == 2
            assert any("1200" in r and "flagged" in r for r in out["rowsAfterReplace"])
            assert not any("550" in r for r in out["rowsAfterReplace"])

            # Cited row shows the page viewer; uncited row clears and hides it
            assert out["citedSrc"] and "/laceleaf/page/" in out["citedSrc"]
            assert out["citedHidden"] is False
            assert out["uncitedSrc"] is None
            assert out["uncitedHidden"] is True

            # Expected >=400s: duplicate-key 400 only
            statuses = sorted(b["status"] for b in out["badResponses"])
            assert statuses == [400]


# ---------------------------------------------------------------------------
# 6. Claude #15976 polish: mixed PDF+CSV upload, hidden `key` column, data fields before review_status,
#    zero viewer warnings on CSV text_span citations, and the column menu's missing-values filter
# ---------------------------------------------------------------------------


_EVAL_POLISH_E2E_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const consoleErrors = [];
  const consoleWarnings = [];
  const pageErrors = [];
  const badResponses = [];
  try {
    const attachListeners = (p, tag) => {
      p.on("console", (m) => {
        if (m.type() === "error") consoleErrors.push(`${tag}:${m.text()}`);
        if (m.type() === "warning") consoleWarnings.push(`${tag}:${m.text()}`);
      });
      p.on("pageerror", (err) => pageErrors.push(`${tag}:${err?.message || err}`));
      p.on("response", (res) => { if (res.status() >= 400) badResponses.push({ tag, status: res.status(), url: res.url() }); });
    };

    // 1. Mixed PDF+CSV upload into an empty pane: the contracts table is imported, the pane does not jump to it
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    attachListeners(page, "main");
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table" }]));

    await page.setInputFiles("#shell-file-picker", [cfg.pdfPath, cfg.contractsCsv]);
    await page.waitForFunction(() =>
      (document.querySelector("#shell-notices")?.textContent || "").includes("Imported table: contracts"),
      null, { timeout: 20000 }
    );
    await page.waitForTimeout(300);
    const afterMixedDrop = await page.evaluate(async () => ({
      panes: window.marquis.workspace().panes,
      shownTable: document.querySelector(".pane #table-view")?.dataset.table || null,
      rows: Array.from(document.querySelectorAll("#records-table .tt-row")).map((tr) => tr.innerText.trim()),
      msg: document.querySelector("#shell-notices")?.textContent?.trim() || "",
      files: (await fetch("/api/state").then((r) => r.json())).files_count,
    }));

    // Standalone CSV upload into an empty pane opens "complaints" there
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table" }]));
    await page.setInputFiles("#shell-file-picker", [cfg.complaintsCsv]);
    await page.waitForFunction(() =>
      document.querySelector(".pane #table-view")?.dataset.table === "complaints" &&
      document.querySelectorAll("#records-table .tt-row").length === 1,
      null, { timeout: 15000 }
    );
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.waitForFunction(() => document.querySelectorAll("#record-inspector tr.ti-field").length > 0, null, { timeout: 15000 });
    const afterSoloCsv = await page.evaluate(() => ({
      panes: window.marquis.workspace().panes,
      table: document.querySelector("#table-view")?.dataset.table || null,
      headers: Array.from(document.querySelectorAll("#records-table .tabulator-col")).map((th) => th.dataset.col === "__review__" ? "Review" : (th.dataset.col || th.textContent.trim())),
      fieldNames: Array.from(document.querySelectorAll("#record-inspector tr.ti-field")).map((tr) => tr.dataset.name),
    }));

    // 2. Run 1-row CSV extraction through the action API, then open csv_issues in the pane
    const csvExtRes = await page.evaluate(async () => {
      const r = await fetch("/api/actions/extract_fields", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: { table: "csv_issues", fields: { issue: "VARCHAR" }, source_table: "complaints", source_columns: ["summary"] } }),
      });
      return { ok: r.ok, status: r.status };
    });
    if (!csvExtRes.ok) throw new Error(`csv_issues extract failed: ${csvExtRes.status}`);
    await page.evaluate(async (name) => { for (let i = 0; i < 150; i++) { const s = await fetch("/api/state").then((r) => r.json()); if (s.tables?.[name]) return; await new Promise((r) => setTimeout(r, 150)); } throw new Error(`table never appeared: ${name}`); }, "csv_issues");
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "csv_issues", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "csv_issues" &&
      document.querySelectorAll("#records-table .tt-row").length === 1,
      null, { timeout: 15000 }
    );
    // The new pane has its own Table view instance, so open the record panel on its row
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    // Wait for the inspector's <laceleaf-citation> to finish loading
    await page.waitForFunction(() => {
      const ic = document.querySelector("#record-inspector laceleaf-citation.ti-evidence");
      return ic && !ic.hasAttribute("data-loading");
    }, null, { timeout: 15000 });

    // Click the row AND click .tc-open on the CSV text_span citation to confirm zero viewer warnings
    await page.locator("#records-table .tt-row").first().click();
    const openBtn = page.locator("#record-inspector laceleaf-citation.ti-evidence .tc-open").first();
    if (await openBtn.count()) await openBtn.click();
    await page.waitForTimeout(300);

    const csvExtractSnap = await page.evaluate(() => {
      const headers = Array.from(document.querySelectorAll("#records-table .tabulator-col")).map((th) => th.dataset.col === "__review__" ? "Review" : (th.dataset.col || th.textContent.trim()));
      const insp = document.querySelector("#record-inspector");
      const fieldNames = Array.from(insp.querySelectorAll("tr.ti-field")).map((tr) => tr.dataset.name);
      const selectedField = insp.selected;
      const evidenceText = (insp.querySelector("laceleaf-citation.ti-evidence")?.textContent || "").trim();
      const viewerSrc = document.querySelector("#record-viewer")?.src ?? null;
      const pane = document.querySelector(".record-pane");
      const citations = Array.from(pane.querySelectorAll("laceleaf-citation"));
      return {
        headers,
        citationCount: citations.length,
        citationAfterFields: citations.length === 1 && Boolean(
          citations[0].compareDocumentPosition(insp.querySelector("tr.ti-field")) & Node.DOCUMENT_POSITION_PRECEDING),
        hasRecordCitation: Boolean(document.querySelector("#record-citation")),
        viewerHidden: document.querySelector("#record-viewer")?.hidden ?? null,
        fieldNames,
        selectedField,
        evidenceText,
        viewerSrc,
      };
    });

    // Switch to PDF extract table (run extract over page_text first) -> real PDF citation still loads #record-viewer and hides `key`!
    const pdfExtRes = await page.evaluate(async () => {
      const r = await fetch("/api/actions/extract_fields", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: { table: "pdf_issues", fields: { issue: "VARCHAR" }, engine: "litellm" } }),
      });
      return { ok: r.ok, status: r.status };
    });
    if (!pdfExtRes.ok) throw new Error(`pdf_issues extract failed: ${pdfExtRes.status}`);
    await page.evaluate(async (name) => { for (let i = 0; i < 150; i++) { const s = await fetch("/api/state").then((r) => r.json()); if (s.tables?.[name]) return; await new Promise((r) => setTimeout(r, 150)); } throw new Error(`table never appeared: ${name}`); }, "pdf_issues");
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "pdf_issues", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "pdf_issues" &&
      document.querySelectorAll("#records-table .tt-row").length >= 1,
      null, { timeout: 15000 }
    );
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.waitForFunction(() => {
      const v = document.querySelector("#record-viewer");
      return Boolean(v && v.src && v.src.includes("/laceleaf/page/"));
    }, null, { timeout: 15000 });
    const pdfExtractSnap = await page.evaluate(() => ({
      headers: Array.from(document.querySelectorAll("#records-table .tabulator-col")).map((th) => th.dataset.col === "__review__" ? "Review" : (th.dataset.col || th.textContent.trim())),
      fieldNames: Array.from(document.querySelectorAll("#record-inspector tr.ti-field")).map((tr) => tr.dataset.name),
      selectedField: document.querySelector("#record-inspector")?.selected || null,
      viewerSrc: document.querySelector("#record-viewer")?.src ?? null,
      viewerHidden: document.querySelector("#record-viewer")?.hidden ?? null,
    }));

    // 3. A user CSV's own `key` column stays visible on a role==="table" table
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "contracts" &&
      document.querySelectorAll("#records-table .tt-row").length === 1,
      null, { timeout: 15000 }
    );
    await page.click("#records-table .tt-row:nth-child(1) .row-open");
    await page.waitForFunction(() => document.querySelectorAll("#record-inspector tr.ti-field").length > 0, null, { timeout: 15000 });
    const contractsSnap = await page.evaluate(() => ({
      table: document.querySelector("#table-view")?.dataset.table || null,
      headers: Array.from(document.querySelectorAll("#records-table .tabulator-col")).map((th) => th.dataset.col === "__review__" ? "Review" : (th.dataset.col || th.textContent.trim())),
      fieldNames: Array.from(document.querySelectorAll("#record-inspector tr.ti-field")).map((tr) => tr.dataset.name),
      firstRow: document.querySelector("#records-table .tt-row")?.innerText?.trim() || "",
    }));

    // 4. Column menu "Show missing" banner and column_meta header badges (column_meta injected into the rows response)
    const pageMissing = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    attachListeners(pageMissing, "missing");
    const rowsUrls = [];
    await pageMissing.route("**/api/tables/contracts/rows*", async (route) => {
      rowsUrls.push(route.request().url());
      const res = await route.fetch();
      const body = await res.json();
      body.column_meta = {
        vendor: { derived: true, mode: "generated", status: "running", layer: "vendor_layer" },
        amount: { derived: true, mode: "grounded", status: "done", layer: "amount_layer" },
      };
      await route.fulfill({ response: res, json: body });
    });
    await pageMissing.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await pageMissing.waitForFunction(() => window.__ready === true, null, { timeout: 15000 });
    await pageMissing.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
    await pageMissing.waitForFunction(() => Boolean(document.querySelector('#records-table [data-col="vendor"] .tabulator-header-popup-button')), null, { timeout: 15000 });
    await pageMissing.click('#records-table [data-col="vendor"] .tabulator-header-popup-button');
    await pageMissing.locator(".tabulator-menu .tabulator-menu-item", { hasText: "Show missing rows" }).click();
    await pageMissing.waitForFunction(() =>
      document.querySelector("#table-view")?.dataset.table === "contracts" &&
      Boolean(document.querySelector("#missing-banner")) &&
      Boolean(document.querySelector("#records-table .tabulator-col")),
      null, { timeout: 15000 }
    );
    const missingSnap = await pageMissing.evaluate(() => ({
      banner: document.querySelector("#missing-banner")?.textContent.replace(/\s+/g, " ").trim() || "",
      badges: Object.fromEntries(Array.from(document.querySelectorAll("#records-table .tabulator-col")).map((th) =>
        [th.dataset.col || th.textContent.trim(), Array.from(th.querySelectorAll(".col-badge, .col-bolt")).map((b) => b.textContent.trim() || b.getAttribute("aria-label"))])),
    }));
    const missingRequested = rowsUrls.some((u) => new URL(u).searchParams.get("missing") === "vendor");
    await pageMissing.click("#missing-show-all");
    await pageMissing.waitForFunction(() => !document.querySelector("#missing-banner"), null, { timeout: 10000 });
    const afterShowAll = {
      panes: await pageMissing.evaluate(() => window.marquis.workspace().panes),
      lastRequestHasMissing: new URL(rowsUrls.at(-1)).searchParams.has("missing"),
    };

    console.log(JSON.stringify({
      ok: true,
      afterMixedDrop,
      afterSoloCsv,
      csvExtractSnap,
      pdfExtractSnap,
      contractsSnap,
      missingSnap,
      missingRequested,
      afterShowAll,
      consoleErrors,
      consoleWarnings,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _run_eval_polish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_extractor\n"
            "def _ext(system_prompt, user_content, **_):\n"
            "    text = str(user_content or '')\n"
            '    if "hydrant" in text:\n'
            '        return {"found": [{"field": "issue", "quote": "broken hydrant", "value": "broken hydrant", "column": "summary"}]}\n'
            '    return {"found": [{"field": "issue", "quote": "Oak St", "value": "Oak St", "page": 1}]}\n'
            'register_extractor("litellm", _ext)\n'
        ),
    )

    pdf_path = tmp_path / "oak_audit.pdf"
    pdf_path.write_bytes(
        _build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", "Oak St municipal paving audit", (0, 0, 0))]}])
    )
    contracts_csv = tmp_path / "contracts.csv"
    contracts_csv.write_text("key,vendor,amount\nC-101,Acme Paving,4200\n", encoding="utf-8")
    complaints_csv = tmp_path / "complaints.csv"
    complaints_csv.write_text(
        "id,summary,source_ref,_scratch\nc1,Caller reported broken hydrant on 5th Ave.,r1,x\n", encoding="utf-8"
    )

    proj = tmp_path / "proj"
    with ShellRuntime(proj, extract_model="test/stub") as rt, ShellServer(rt) as srv:
        out = _run_pw(
            _EVAL_POLISH_E2E_JS,
            {
                "url": srv.url,
                "pdfPath": str(pdf_path),
                "contractsCsv": str(contracts_csv),
                "complaintsCsv": str(complaints_csv),
            },
        )

    assert out["ok"] is True
    return out


def test_chromium_eval_polish_mixed_upload_keeps_files_in_the_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = _run_eval_polish(tmp_path, monkeypatch)
    # Mixed upload imports contracts and fills the empty pane with the files list, not with contracts
    assert "Imported table: contracts" in out["afterMixedDrop"]["msg"]
    assert out["afterMixedDrop"]["files"] == 1
    assert [p.get("table") for p in out["afterMixedDrop"]["panes"]] == ["files"]
    assert out["afterMixedDrop"]["shownTable"] == "files"
    assert any("oak_audit.pdf" in r for r in out["afterMixedDrop"]["rows"])


def test_chromium_eval_polish_table_inspector_and_missing_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = _run_eval_polish(tmp_path, monkeypatch)
    assert "Imported table: contracts" in out["afterMixedDrop"]["msg"]
    assert out["consoleErrors"] == []
    assert out["pageErrors"] == []
    assert out["badResponses"] == []
    # Zero <laceleaf-page-viewer> console warnings on CSV text_span citations!
    assert not [w for w in out["consoleWarnings"] if "laceleaf-page-viewer" in w], (
        f"unexpected viewer warnings: {out['consoleWarnings']}"
    )

    # 1. A standalone CSV upload fills the empty pane with that table
    assert out["afterSoloCsv"]["panes"] == [{"kind": "table", "table": "complaints", "as": "table"}]
    assert out["afterSoloCsv"]["table"] == "complaints"
    assert "_scratch" not in out["afterSoloCsv"]["headers"]
    assert "_scratch" not in out["afterSoloCsv"]["fieldNames"]
    # A user's own source_ref column stays visible; only Marquis's geocode output hides it (server side).
    assert "source_ref" in out["afterSoloCsv"]["headers"]
    assert "summary" in out["afterSoloCsv"]["headers"]

    # 2. Extract layer: singular "Done (1 row)", internal `key` hidden, data field before review_status & selected first
    csv_snap = out["csvExtractSnap"]
    assert "key" not in csv_snap["headers"]
    assert "input_unit_ref" not in csv_snap["headers"]
    assert "key" not in csv_snap["fieldNames"]
    assert csv_snap["fieldNames"][0] != "review_status"
    assert csv_snap["fieldNames"].index("review_status") > 0
    assert csv_snap["selectedField"] == csv_snap["fieldNames"][0]
    assert "No citation" not in csv_snap["evidenceText"]
    assert csv_snap["viewerSrc"] is None
    # One citation card, below the fields, and no empty page viewer for a CSV row
    assert csv_snap["hasRecordCitation"] is False
    assert csv_snap["citationCount"] == 1
    assert csv_snap["citationAfterFields"] is True
    assert csv_snap["viewerHidden"] is True

    # PDF extract layer still hides internal `key` and shows real PDF page in #record-viewer
    pdf_snap = out["pdfExtractSnap"]
    assert "key" not in pdf_snap["headers"]
    assert "key" not in pdf_snap["fieldNames"]
    assert pdf_snap["fieldNames"][0] != "review_status"
    assert pdf_snap["selectedField"] in pdf_snap["fieldNames"][: pdf_snap["fieldNames"].index("review_status")]
    assert pdf_snap["selectedField"] != "review_status"
    assert pdf_snap["viewerSrc"] and "/laceleaf/page/" in pdf_snap["viewerSrc"]
    assert pdf_snap["viewerHidden"] is False

    # 3. User CSV `key` column preserved on role==="table"
    assert out["contractsSnap"]["table"] == "contracts"
    assert "key" in out["contractsSnap"]["headers"]
    assert "key" in out["contractsSnap"]["fieldNames"]
    assert "C-101" in out["contractsSnap"]["firstRow"] and "Acme Paving" in out["contractsSnap"]["firstRow"]

    assert out["missingSnap"]["banner"] == "Showing rows missing vendor Show all"
    assert out["missingRequested"] is True
    assert out["missingSnap"]["badges"]["vendor"] == ["Populating…", "Model-generated"]
    assert out["missingSnap"]["badges"]["amount"] == []
    assert out["missingSnap"]["badges"]["key"] == []
    assert out["afterShowAll"] == {
        "panes": [{"kind": "table", "table": "contracts", "as": "table"}],
        "lastRequestHasMissing": False,
    }


# ---------------------------------------------------------------------------
# 7. Codex #16032: Extract and solo-CSV upload finishing in the background leave the user's panes alone
# ---------------------------------------------------------------------------


_CODEX_16032_NAV_OWNERSHIP_JS = r"""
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

    const firstPane = () => {
      const pane = document.querySelector("#panes .pane");
      return {
        table: pane?.querySelector("#table-view")?.dataset.table || null,
        rowText: pane?.querySelector("#records-table .tt-row")?.innerText?.trim() || "",
      };
    };
    const searchPane = () => {
      const q = document.querySelector(".pane #search-q");
      return { searchQVisible: Boolean(q && q.offsetParent !== null), searchQValue: q?.value ?? null };
    };
    const tablesOf = async () => Object.entries((await fetch("/api/state").then((r) => r.json())).tables)
      .filter(([, m]) => m?.role === "table" || m?.role === "layer").map(([n]) => n);
    const waitTable = (name) => page.evaluate(async (n) => { for (let i = 0; i < 150; i++) { const s = await fetch("/api/state").then((r) => r.json()); if (s.tables?.[n]) return; await new Promise((r) => setTimeout(r, 150)); } throw new Error(`table never appeared: ${n}`); }, name);
    // Switch the first pane to another table via the sidebar
    const pickTable = async (name, text) => {
      await page.click("#panes .pane .pane-head");
      const open = await page.evaluate(() => window.marquis.workspace().sidebarOpen);
      if (!open) await page.click("#sidebar-toggle");
      await page.waitForSelector(`#shell-sidebar .sidebar-table-item[data-table="${name}"] .sidebar-table-btn`, { timeout: 10000 });
      await page.click(`#shell-sidebar .sidebar-table-item[data-table="${name}"] .sidebar-table-btn`);
      await page.waitForFunction(([n, t]) => {
        const pane = document.querySelector("#panes .pane");
        return pane?.querySelector("#table-view")?.dataset.table === n &&
          (pane.querySelector("#records-table .tt-row")?.innerText || "").includes(t);
      }, [name, text], { timeout: 15000 });
    };

    // 1. Open Table on contracts and start slow Extract into extracted_notes
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "contracts", as: "table" }]));
    await page.waitForFunction(() =>
      document.querySelector(".pane #table-view")?.dataset.table === "contracts" &&
      (document.querySelector("#records-table .tt-row")?.innerText || "").includes("Acme Paving"),
      null, { timeout: 15000 }
    );

    const startExtract = (params) => page.evaluate((p) => {
      fetch("/api/actions/extract_fields", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: p }),
      });
    }, params);

    const extract1Done = page.waitForResponse((res) => res.url().endsWith("/api/actions/extract_fields") && res.status() === 200);
    await startExtract({ table: "extracted_notes", fields: { note: "VARCHAR" }, source_table: "payments", source_columns: ["memo"] });
    await page.waitForFunction(() =>
      Boolean(document.querySelector('#job-toasts .job-toast[data-status="running"]')),
      null, { timeout: 15000 }
    );

    // Immediately open Search and type "harbor" into #search-q before Extract completes
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(() => Boolean(document.querySelector(".pane #search-q")), null, { timeout: 15000 });
    await page.fill("#search-q", "harbor");
    const panesBeforeExtract1 = await page.evaluate(() => window.marquis.workspace().panes);

    // Release Extract job and wait for completion + no running job toast
    await page.evaluate(async () => {
      const r = await fetch("/test/release-extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: "gate1" }),
      });
      if (!r.ok) throw new Error(`release gate1 failed: ${r.status}`);
    });
    await extract1Done;
    await page.waitForFunction(() => !document.querySelector('#job-toasts .job-toast[data-status="running"]'), null, { timeout: 15000 });
    await waitTable("extracted_notes");
    await page.waitForTimeout(250);

    const afterExtract1 = await page.evaluate(async ([fp, sp]) => ({
      panes: window.marquis.workspace().panes,
      first: eval(`(${fp})`)(),
      search: eval(`(${sp})`)(),
    }), [firstPane.toString(), searchPane.toString()]);
    const optionsAfterExtract1 = await page.evaluate(`(${tablesOf})()`);

    // 2. Start Extract on contracts into extracted_contracts, then switch the first pane to payments before it finishes
    const extract2Done = page.waitForResponse((res) => res.url().endsWith("/api/actions/extract_fields") && res.status() === 200);
    await startExtract({ table: "extracted_contracts", fields: { note: "VARCHAR" }, source_table: "contracts", source_columns: ["vendor"] });
    await page.waitForFunction(() =>
      Boolean(document.querySelector('#job-toasts .job-toast[data-status="running"]')),
      null, { timeout: 15000 }
    );
    await pickTable("payments", "Harbor Builders");

    await page.evaluate(async () => {
      const r = await fetch("/test/release-extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: "gate2" }),
      });
      if (!r.ok) throw new Error(`release gate2 failed: ${r.status}`);
    });
    await extract2Done;
    await waitTable("extracted_contracts");
    await page.waitForFunction(() =>
      !document.querySelector('#job-toasts .job-toast[data-status="running"]'),
      null, { timeout: 15000 }
    );
    await page.waitForTimeout(250);

    const afterExtract2 = await page.evaluate(async ([fp, sp]) => ({
      panes: window.marquis.workspace().panes,
      first: eval(`(${fp})`)(),
      search: eval(`(${sp})`)(),
    }), [firstPane.toString(), searchPane.toString()]);
    const optionsAfterExtract2 = await page.evaluate(`(${tablesOf})()`);

    // Explicitly picking extracted_contracts opens it
    await pickTable("extracted_contracts", "Acme Paving");
    const afterExplicitOpen = await page.evaluate(firstPane);

    // 3. Slow solo-CSV upload while the user keeps working in Search -> Search keeps its typed query
    let markUploadStarted, releaseUpload;
    const uploadStarted = new Promise((resolve) => { markUploadStarted = resolve; });
    const uploadGate = new Promise((resolve) => { releaseUpload = resolve; });
    await page.route("**/api/upload", async (route) => {
      const resp = await route.fetch();
      markUploadStarted();
      await uploadGate;
      await route.fulfill({ response: resp });
    }, { times: 1 });

    const uploadDone = page.waitForResponse((res) => res.url().endsWith("/api/upload") && res.status() === 200);
    await page.setInputFiles("#shell-file-picker", [cfg.extraCsv]);
    await uploadStarted;
    const panesBeforeUpload = await page.evaluate(() => window.marquis.workspace().panes);

    releaseUpload();
    await uploadDone;
    await page.waitForFunction(() =>
      Boolean(document.querySelector('#search-table option[value="extra"]')),
      null, { timeout: 15000 }
    );
    await page.waitForTimeout(250);

    const afterUpload = await page.evaluate(([fp, sp]) => ({
      panes: window.marquis.workspace().panes,
      first: eval(`(${fp})`)(),
      search: eval(`(${sp})`)(),
      searchTableOptions: Array.from(document.querySelectorAll("#search-table option")).map((o) => o.value),
    }), [firstPane.toString(), searchPane.toString()]);

    console.log(JSON.stringify({
      ok: true,
      panesBeforeExtract1,
      afterExtract1,
      optionsAfterExtract1,
      afterExtract2,
      optionsAfterExtract2,
      afterExplicitOpen,
      panesBeforeUpload,
      afterUpload,
      consoleErrors,
      pageErrors,
      badResponses,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_chromium_codex_16032_extract_and_upload_leave_panes_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate1 = tmp_path / "gate1.go"
    gate2 = tmp_path / "gate2.go"
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "import time\n"
            "from pathlib import Path\n"
            "from laceleaf_tools import register_extractor\n"
            f"GATE1 = Path({str(gate1)!r})\n"
            f"GATE2 = Path({str(gate2)!r})\n"
            "def _wait_gate(p: Path) -> None:\n"
            "    deadline = time.monotonic() + 20.0\n"
            "    while not p.exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.05)\n"
            "def _ext(system_prompt, user_content, **_):\n"
            "    text = str(user_content or '')\n"
            '    if "pier" in text:\n'
            "        _wait_gate(GATE1)\n"
            '        return {"found": [{"field": "note", "quote": "pier repair", "value": "pier repair", "column": "memo"}]}\n'
            "    _wait_gate(GATE2)\n"
            '    return {"found": [{"field": "note", "quote": "Acme Paving", "value": "Acme Paving", "column": "vendor"}]}\n'
            'register_extractor("litellm", _ext)\n'
        ),
    )

    contracts_csv = tmp_path / "contracts.csv"
    contracts_csv.write_text("id,vendor,amount\nc1,Acme Paving,4200\n", encoding="utf-8")
    payments_csv = tmp_path / "payments.csv"
    payments_csv.write_text("id,payee,memo\np1,Harbor Builders,Final invoice for pier repair\n", encoding="utf-8")
    extra_csv = tmp_path / "extra.csv"
    extra_csv.write_text("id,item\ne1,Bridge bolt\n", encoding="utf-8")

    proj = tmp_path / "proj"
    with ShellRuntime(proj, extract_model="test/stub") as rt:
        rt.upload_files([contracts_csv, payments_csv])

        with ShellServer(rt) as srv:
            from starlette.responses import JSONResponse

            async def _release_extract(req: Any) -> Any:
                body = await req.json()
                name = str(body.get("name", ""))
                target = gate1 if name == "gate1" else gate2
                target.write_text("go", encoding="utf-8")
                return JSONResponse({"ok": True, "released": name})

            srv.app.add_route("/test/release-extract", _release_extract, methods=["POST"])
            try:
                out = _run_pw(_CODEX_16032_NAV_OWNERSHIP_JS, {"url": srv.url, "extraCsv": str(extra_csv)})
            finally:
                gate1.write_text("go", encoding="utf-8")
                gate2.write_text("go", encoding="utf-8")

            assert out["ok"] is True
            assert out["consoleErrors"] == []
            assert out["pageErrors"] == []
            assert out["badResponses"] == []

            search_pane = {"kind": "search"}
            # 1. Extract finished while the user worked in Search: panes, table and typed query untouched
            assert out["panesBeforeExtract1"] == [{"kind": "table", "table": "contracts", "as": "table"}, search_pane]
            assert out["afterExtract1"]["panes"] == out["panesBeforeExtract1"]
            assert out["afterExtract1"]["first"]["table"] == "contracts"
            assert "Acme Paving" in out["afterExtract1"]["first"]["rowText"]
            assert out["afterExtract1"]["search"] == {"searchQVisible": True, "searchQValue": "harbor"}
            assert "extracted_notes" in out["optionsAfterExtract1"]

            # 2. Extract finished after the user switched the first pane to payments: it stays on payments
            assert out["afterExtract2"]["panes"] == [{"kind": "table", "table": "payments", "as": "table"}, search_pane]
            assert out["afterExtract2"]["first"]["table"] == "payments"
            assert "Harbor Builders" in out["afterExtract2"]["first"]["rowText"]
            assert out["afterExtract2"]["search"] == {"searchQVisible": True, "searchQValue": "harbor"}
            assert "extracted_contracts" in out["optionsAfterExtract2"]

            # Explicitly picking extracted_contracts opens it
            assert out["afterExplicitOpen"]["table"] == "extracted_contracts"
            assert "Acme Paving" in out["afterExplicitOpen"]["rowText"]

            # 3. Solo-CSV upload finished while the user was in Search: the new table opens in a pane of
            #    its own; the existing panes and the typed query stay as they were
            before = out["panesBeforeUpload"]
            assert out["afterUpload"]["panes"][: len(before)] == before
            assert out["afterUpload"]["panes"][len(before):] == [{"kind": "table", "table": "extra", "as": "table"}]
            assert out["afterUpload"]["first"]["table"] == "extracted_contracts"
            assert out["afterUpload"]["search"] == {"searchQVisible": True, "searchQValue": "harbor"}
            assert "extra" in out["afterUpload"]["searchTableOptions"]
