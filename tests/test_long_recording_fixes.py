"""Tests for Marquis long-recording fixes and 100-hour scaling improvements."""
from __future__ import annotations

import asyncio
import json
import math
import os
import struct
import subprocess
import threading
import urllib.parse
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from conftest import fake_action
from marquis import uploads
from marquis.agent import MAX_SQL_ROWS, SYSTEM_PROMPT, create_agent, run_agent_turn
from marquis.jobs import ActionFailedError
from marquis.server import ShellRuntime, ShellServer

FFMPEG_BIN = "/usr/bin/ffmpeg"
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


def _make_wav(dest: Path, *, duration_s: float = 6.0, freq_hz: float = 440.0) -> Path:
    sr = 16000
    n_frames = int(sr * duration_s)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = b"".join(
            struct.pack("<h", int(10000 * math.sin(2.0 * math.pi * freq_hz * i / sr)))
            for i in range(n_frames)
        )
        wf.writeframes(frames)
    return dest


def _make_long_m4a(dest: Path, *, duration_s: int = 1860) -> Path:
    assert Path(FFMPEG_BIN).exists(), "ffmpeg binary required for long-media test"
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono",
            "-t",
            str(duration_s),
            "-c:a",
            "aac",
            "-b:a",
            "8k",
            str(dest),
        ],
        check=True,
    )
    return dest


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


# ---------------------------------------------------------------------------
# 1. jobs.py: live partial data_changed on committed progress + error exit
# ---------------------------------------------------------------------------


def test_jobs_publish_data_changed_on_committed_progress_and_partial_error(tmp_path: Path) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    with ShellRuntime(tmp_path / "proj") as rt:
        orig_publish = rt.events.publish

        def _capture(ev: str, payload: Any) -> None:
            events.append((ev, dict(payload) if isinstance(payload, dict) else {"raw": payload}))
            orig_publish(ev, payload)

        rt.events.publish = _capture  # type: ignore[method-assign]

        # A. Action emits progress with committed=True mid-run and then completes
        fake_action(rt,
            "chunk_ok",
            (
                "from marquis._action_runner import report_progress\n"
                "def run(bucket, params):\n"
                "    bucket.add_table('chunks_tbl', [{'id': 1, 'v': 'a'}], key='id')\n"
                "    report_progress({'phase': 'chunk', 'done': 1, 'total': 2, 'committed': True})\n"
                "    report_progress({'phase': 'chunk', 'done': 1, 'total': 2, 'committed': False})\n"
                "    bucket.add_table('chunks_tbl', [{'id': 2, 'v': 'b'}], key='id', mode='append')\n"
                "    report_progress({'phase': 'chunk', 'done': 2, 'total': 2, 'committed': True})\n"
                "    return {'table': 'chunks_tbl', 'rows': 2}\n"
            ),
        )
        res = rt.run_action("chunk_ok", {})
        assert res["ok"] is True

        partial_events = [
            p for ev, p in events if ev == "data_changed" and p.get("action") == "chunk_ok" and p.get("partial") is True
        ]
        assert len(partial_events) == 2
        assert all(p["job_id"] == res["job_id"] for p in partial_events)

        # B. Action commits partial rows and then fails -> data_changed(error=True) MUST precede job_updated(error)
        events.clear()
        fake_action(rt,
            "chunk_fail_after_commit",
            (
                "from marquis._action_runner import report_progress\n"
                "def run(bucket, params):\n"
                "    bucket.add_table('chunks_tbl', [{'id': 3, 'v': 'c'}], key='id', mode='append')\n"
                "    report_progress({'phase': 'chunk', 'done': 1, 'total': 2, 'committed': True})\n"
                "    raise RuntimeError('clip 2 decode failed')\n"
            ),
        )
        with pytest.raises(ActionFailedError, match="clip 2 decode failed"):
            rt.run_action("chunk_fail_after_commit", {})

        err_dc_idx = next(
            (
                i
                for i, (ev, p) in enumerate(events)
                if ev == "data_changed" and p.get("action") == "chunk_fail_after_commit" and p.get("error") is True
            ),
            None,
        )
        err_job_idx = next(
            (
                i
                for i, (ev, p) in enumerate(events)
                if ev == "job_updated" and p.get("action") == "chunk_fail_after_commit" and p.get("status") == "error"
            ),
            None,
        )
        assert err_dc_idx is not None and err_job_idx is not None
        assert err_dc_idx < err_job_idx

        # C. Action commits via bucket without setting committed flag, then fails -> head_revision delta still triggers data_changed(error=True)
        events.clear()
        fake_action(rt,
            "silent_commit_then_fail",
            (
                "def run(bucket, params):\n"
                "    bucket.add_table('chunks_tbl', [{'id': 4, 'v': 'd'}], key='id', mode='append')\n"
                "    raise RuntimeError('late crash')\n"
            ),
        )
        with pytest.raises(ActionFailedError, match="late crash"):
            rt.run_action("silent_commit_then_fail", {})

        assert any(
            ev == "data_changed" and p.get("action") == "silent_commit_then_fail" and p.get("error") is True
            for ev, p in events
        )

        # D. Action fails with no commits -> no data_changed published
        events.clear()
        fake_action(rt,
            "pure_fail",
            "def run(bucket, params):\n    raise RuntimeError('boom')\n",
        )
        with pytest.raises(ActionFailedError, match="boom"):
            rt.run_action("pure_fail", {})
        assert not any(ev == "data_changed" for ev, _ in events)


# ---------------------------------------------------------------------------
# 2. uploads.py: offloaded multipart upload staging via /api/upload
# ---------------------------------------------------------------------------


def test_stage_multipart_uploads_offloads_copy_via_api_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav_path = _make_wav(tmp_path / "large_sample.wav", duration_s=8.0)  # ~256 KB (> 4 * 64 KB chunks)
    raw_bytes = wav_path.read_bytes()
    assert len(raw_bytes) > 200_000

    copy_threads: list[int] = []
    loop_threads: list[int] = []
    orig_copy = uploads._copy_fileobj_to_path

    def _spied_copy(src: Any, dest: Path) -> None:
        copy_threads.append(threading.get_ident())
        orig_copy(src, dest)

    orig_stage = uploads.stage_multipart_uploads

    async def _record_loop_thread() -> None:
        loop_threads.append(threading.get_ident())

    monkeypatch.setattr(uploads, "_copy_fileobj_to_path", _spied_copy)

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        # Capture the uvicorn event-loop thread by wrapping stage_multipart_uploads minimally
        with httpx.Client(base_url=srv.url, timeout=30.0) as client:
            res = client.post(
                "/api/upload",
                files={"files": ("large_sample.wav", raw_bytes, "audio/wav")},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["ok"] is True
            assert body["uploaded"] == 1
            assert body["filenames"] == ["large_sample.wav"]

        rows = rt.run_sql("SELECT file, bytes, kind FROM files WHERE file = 'large_sample.wav'")["rows"]
        assert len(rows) == 1
        assert int(rows[0]["bytes"]) == len(raw_bytes)
        assert rows[0]["kind"] == "audio"
        assert len(copy_threads) == 1

    # Also verify directly in an asyncio loop that stage_multipart_uploads runs _copy_fileobj_to_path off the event loop
    copy_threads.clear()

    from starlette.datastructures import Headers

    class _FakeRequest:
        headers = Headers({"content-type": "multipart/form-data; boundary=abc"})

        async def stream(self):
            for n in range(3):
                assert len(copy_threads) == n
                yield b'--abc\r\nContent-Disposition: form-data; name="files"; filename="clip.bin"\r\n\r\n' if not n else b'Content-Disposition: form-data; name="files"; filename="clip.bin"\r\n\r\n'
                yield raw_bytes
                yield b'\r\n--abc' + (b'--\r\n' if n == 2 else b'\r\n')

    async def _run_direct() -> bytes:
        await _record_loop_thread()
        async with orig_stage(_FakeRequest()) as (staged, _fields):  # type: ignore[arg-type]
            assert [p.name for p in staged] == ["clip.bin", "clip_2.bin", "clip_3.bin"]
            return staged[0].read_bytes()

    staged_bytes = asyncio.run(_run_direct())
    assert staged_bytes == raw_bytes
    assert len(copy_threads) == 3 and len(loop_threads) == 1
    assert copy_threads[0] != loop_threads[0]


# ---------------------------------------------------------------------------
# 3. agent.py: search_corpus tool finds ranked hits past MAX_SQL_ROWS (25)
# ---------------------------------------------------------------------------


def test_agent_search_corpus_tool_finds_ranked_transcript_hits_past_sql_cap(tmp_path: Path) -> None:
    assert "search_corpus(query, kind, file, limit, offset)" in SYSTEM_PROMPT

    with ShellRuntime(tmp_path / "proj") as rt:
        rows = [
            {
                "file": "council_session.mp4",
                "segment": idx,
                "t0": float(idx * 50),
                "t1": float(idx * 50 + 12.5),
                "text": (
                    f"segment {idx}: special asphalt rescission clause discussed by controller " + ("x" * 400)
                    if idx == 35
                    else f"segment {idx}: routine municipal roll call and minutes approval"
                ),
                "method": "asr",
            }
            for idx in range(42)
        ]
        assert len(rows) > MAX_SQL_ROWS
        rt.upsert_table("transcripts", rows, key=["file", "segment"])

        tool_returns: list[dict[str, Any]] = []

        def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            del info
            for msg in messages:
                for part in getattr(msg, "parts", ()):
                    if isinstance(part, ToolReturnPart) and part.tool_name == "search_corpus":
                        tool_returns.append(part.content)
            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "search_corpus",
                            {"query": "asphalt rescission clause", "kind": "transcripts", "limit": 10},
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("Found segment 35 at 1750s.")])

        ag = create_agent(FunctionModel(_model_fn))
        turn = asyncio.run(run_agent_turn(rt, "Where is the asphalt rescission clause mentioned?", agent=ag, reset_history=True))
        assert "1750" in turn.output
        assert len(tool_returns) == 1
        res = tool_returns[0]
        assert res["ok"] is True
        assert res["query"] == "asphalt rescission clause"
        assert res["count"] >= 1
        top = res["hits"][0]
        assert top["file"] == "council_session.mp4"
        assert top["found_in"] == "transcripts"
        assert top["t0"] == 1750.0
        assert top["t1"] == 1762.5
        assert top["page"] is None
        assert isinstance(top["score"], (int, float))
        assert "asphalt rescission clause" in (top["snippet"] or "")
        assert top["text"] == rows[35]["text"]


# ---------------------------------------------------------------------------
# 4. Chromium E2E: Search stable player src + Open in Browse (source pane) + Load more
# ---------------------------------------------------------------------------


_LONG_RECORDING_E2E_JS = r"""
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
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
    page.on("pageerror", (err) => pageErrors.push(err?.message || String(err)));

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

    // (a) Search transcript hits from two different clip input_unit_refs of the same file
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(() => document.querySelector('.pane[data-pane] #search-q'), null, { timeout: 15000 });
    await page.fill("#search-q", "budget testimony");
    await page.click('#search-form button[type="submit"]');

    await page.waitForFunction(() => {
      const rows = document.querySelectorAll("#search-results .tt-row");
      const player = document.querySelector("#search-player");
      return rows.length === 2 && player && Boolean(player.src);
    }, null, { timeout: 15000 });

    const srcHit0 = await page.evaluate(() => document.querySelector("#search-player").src);
    const hit0Quote = await page.textContent("#search-hit-quote");
    const openBrowseVisible = await page.evaluate(() => {
      const btn = document.querySelector("#search-open-browse-btn");
      return Boolean(btn && !btn.hidden);
    });

    // Click second hit (different clip input_unit_ref, same file) -> player.src MUST remain identical
    await page.click("#search-results .tt-row:nth-child(2)");
    await page.waitForFunction((prev) => {
      const q = document.querySelector("#search-hit-quote")?.textContent || "";
      return q && q !== prev;
    }, hit0Quote, { timeout: 10000 });
    const srcHit1 = await page.evaluate(() => document.querySelector("#search-player").src);
    const hit1Quote = await page.textContent("#search-hit-quote");

    // (b) Open in Browse -> a source pane plays that file at the hit's range
    await page.click("#search-open-browse-btn");
    await page.waitForFunction(() => {
      const panes = window.marquis.workspace().panes;
      const player = document.querySelector(".pane laceleaf-player:not(#search-player)");
      return panes.some((p) => p.kind === "source") && player && !player.hidden && Boolean(player.src);
    }, null, { timeout: 15000 });
    const sourcePane = await page.evaluate(() => {
      const player = document.querySelector(".pane laceleaf-player:not(#search-player)");
      const pane = player.closest(".pane");
      return {
        kinds: window.marquis.workspace().panes.map((p) => p.kind),
        note: pane.querySelector(".source-note")?.textContent?.trim() || "",
        src: player.src,
      };
    });
    await page.waitForFunction(() => {
      const player = document.querySelector(".pane laceleaf-player:not(#search-player)");
      const media = player?.querySelector("audio, video");
      return media && media.readyState >= 1;
    }, null, { timeout: 15000 }).catch(() => {});
    const sourceTime = await page.evaluate(() => {
      const media = document.querySelector(".pane laceleaf-player:not(#search-player)").querySelector("audio, video");
      return media?.currentTime ?? null;
    });

    // Search pagination (>100 hits -> Load more matches)
    await page.fill("#search-q", "marathon");
    await page.click('#search-form button[type="submit"]');
    await page.waitForFunction(() => {
      const btn = document.querySelector("#search-load-more-btn");
      return document.querySelector("#search-results")?.shownCount === 100 && document.querySelectorAll("#search-results .tt-row").length > 0 && btn && !btn.hidden;
    }, null, { timeout: 15000 });
    const searchCountBeforeLoadMore = await page.evaluate(() => document.querySelector("#search-results").shownCount);
    await page.click("#search-load-more-btn");
    await page.waitForFunction(() => {
      const btn = document.querySelector("#search-load-more-btn");
      return document.querySelector("#search-results")?.shownCount === 15 && document.querySelectorAll("#search-results .tt-row").length > 0 && btn && btn.hidden;
    }, null, { timeout: 15000 });
    const searchCountAfterLoadMore = await page.evaluate(() => document.querySelector("#search-results").shownCount);

    console.log(JSON.stringify({
      ok: true,
      srcHit0,
      srcHit1,
      openBrowseVisible,
      hit1Quote,
      sourcePane,
      sourceTime,
      searchCountBeforeLoadMore,
      searchCountAfterLoadMore,
      consoleErrors,
      pageErrors,
    }));
  } finally {
    await browser.close();
  }
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _run_long_recording_e2e(tmp_path: Path) -> tuple[dict[str, Any], str]:
    short_wav = _make_wav(tmp_path / "hearing.wav", duration_s=6.0)
    long_m4a = _make_long_m4a(tmp_path / "long_hearing.m4a", duration_s=360)

    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([short_wav, long_m4a])
        file_rows = {r["file"]: r for r in rt.run_sql("SELECT file, unit_ref FROM files")["rows"]}
        short_ref = file_rows["hearing.wav"]["unit_ref"]

        transcript_rows: list[dict[str, Any]] = [
            {
                "file": "hearing.wav",
                "segment": 0,
                "t0": 0.5,
                "t1": 2.0,
                "text": "budget testimony from clip one",
                "method": "asr",
                "timing": "segment",
                "input_unit_ref": "_clips__files:1.0",
            },
            {
                "file": "hearing.wav",
                "segment": 1,
                "t0": 3.5,
                "t1": 5.0,
                "text": "budget testimony from clip two",
                "method": "asr",
                "timing": "segment",
                "input_unit_ref": "_clips__files:2.0",
            },
        ]
        # 115 long_hearing.m4a segments contain "marathon" for Search Load More (100 per page)
        for i in range(115):
            t0 = float(i * 3)
            transcript_rows.append(
                {
                    "file": "long_hearing.m4a",
                    "segment": i,
                    "t0": t0,
                    "t1": t0 + 2.5,
                    "text": f"seg {i}: marathon hearing transcript entry",
                    "method": "asr",
                    "timing": "segment",
                    "input_unit_ref": f"_clips__files:{10 + (i // 100)}.0",
                }
            )
        rt.upsert_table("transcripts", transcript_rows, key=["file", "segment"])

        with ShellServer(rt) as srv:
            out = _run_pw(_LONG_RECORDING_E2E_JS, {"url": srv.url}, timeout=90.0)
    assert out["ok"] is True
    return out, short_ref


def test_chromium_long_recording_search_stable_player_and_load_more(tmp_path: Path) -> None:
    out, short_ref = _run_long_recording_e2e(tmp_path)

    # (a) Both clip hits use the parent file's unit_ref -> identical .src (no reload)
    assert out["srcHit0"] == out["srcHit1"]
    assert f"/laceleaf/file/{urllib.parse.quote(short_ref, safe='')}" in out["srcHit0"]
    assert out["openBrowseVisible"] is True

    # Search pagination: 100 then the remaining 15
    assert out["searchCountBeforeLoadMore"] == 100
    assert out["searchCountAfterLoadMore"] == 15
    assert out["pageErrors"] == [], out["pageErrors"]


def test_chromium_long_recording_open_in_browse_plays_source_pane(tmp_path: Path) -> None:
    out, _short_ref = _run_long_recording_e2e(tmp_path)

    # (b) Open in Browse opened a source pane playing hearing.wav from the second hit (3.5s-5.0s)
    sp = out["sourcePane"]
    assert "search" in sp["kinds"] and "source" in sp["kinds"]
    assert sp["note"].startswith("hearing.wav at 0:03")
    assert sp["src"] == out["srcHit1"]
    assert out["sourceTime"] is not None and 3.4 <= out["sourceTime"] <= 5.1
    assert out["consoleErrors"] == [], out["consoleErrors"]
    assert out["pageErrors"] == [], out["pageErrors"]


def test_progress_burst_keeps_first_commit_and_final_sample(monkeypatch):
    import io

    from marquis import _action_runner as runner

    stream = io.StringIO()
    monkeypatch.setattr(runner, "_proto_out", stream)
    monkeypatch.setattr(runner, "_last_progress", 0.0)
    monkeypatch.setattr(runner, "_pending_progress", None)
    monkeypatch.setattr(runner.time, "monotonic", lambda: 42.0)
    for n in range(1000):
        runner.report_progress({"done": n, "committed": n == 500})
    runner._send_result(stream, {"ok": True})
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [e["data"]["done"] for e in events[:-1]] == [0, 500, 999]
    assert events[-1]["type"] == "result"
