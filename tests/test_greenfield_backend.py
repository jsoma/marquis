"""Comprehensive test suite for the greenfield Marquis backend."""
from __future__ import annotations

import asyncio
import concurrent.futures
import gzip
import json
import math
import os
import signal
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageDraw
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from fixtures_corpus import generate_messy_corpus, wait_for_text_reading
from conftest import fake_action
from marquis.agent import (
    load_history,
    make_agent_handler,
    resolve_model,
)
from marquis.bucket_ops import allocate_table_name, is_reserved_table_name, table_role
from marquis.cli import build_parser
from marquis.server import ShellRuntime, ShellServer
from marquis.store import EventBus, Store


def _parse_sse_frame(lines: list[str]) -> dict[str, Any] | None:
    ev: str | None = None
    data: list[str] = []
    for ln in lines:
        if ln.startswith(":") or ln.startswith("retry:"):
            continue
        if ln.startswith("event:"):
            ev = ln.split(":", 1)[1].strip()
        elif ln.startswith("data:"):
            data.append(ln.split(":", 1)[1].strip())
    if not data:
        return None
    return {"event": ev, "payload": json.loads("\n".join(data))}


def _install_child_sitecustomize(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: str) -> Path:
    stub_dir = tmp_path / "_sitecustomize_stub"
    stub_dir.mkdir(parents=True, exist_ok=True)
    path = stub_dir / "sitecustomize.py"
    path.write_text(code, encoding="utf-8")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}{os.pathsep}{existing}" if existing else str(stub_dir))
    return path


def _make_wav(dest: Path, *, duration_s: float = 0.6, freq_hz: float = 440.0) -> Path:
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


def _make_png(dest: Path, label: str) -> Path:
    img = Image.new("RGB", (240, 80), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((12, 24), label, fill=(0, 0, 0))
    img.save(dest)
    return dest


# ---------------------------------------------------------------------------
# 1. Store & EventBus tests
# ---------------------------------------------------------------------------


def test_store_tables_o1_agent_state_and_out_of_order_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "shell.db"
    store = Store(db_path)
    try:
        with sqlite3.connect(db_path) as con:
            tables = sorted(
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            )
            assert tables == ["agent_state", "bookmarks", "derived_columns", "labels", "source_groups", "turn_events", "turns"]
            bookmarks_cols = [r[1] for r in con.execute("PRAGMA table_info(bookmarks)").fetchall()]
            assert bookmarks_cols == ["id", "name", "spec_json", "spec_key", "created_at"]
            turn_cols = [r[1] for r in con.execute("PRAGMA table_info(turns)").fetchall()]
            assert turn_cols == ["id", "seq", "prompt", "reply", "status", "error", "created_at", "updated_at"]
            assert "messages_json" not in turn_cols

        t1 = store.create_turn("first prompt")
        t2 = store.create_turn("second prompt")
        assert t1["seq"] == 1
        assert t2["seq"] == 2
        assert t1["status"] == "pending"
        assert store.latest_messages_json() is None

        # Complete turn 2 FIRST (simulating an out-of-order faster reply)
        done2 = store.complete_turn(t2["id"], "reply 2", messages_json='[{"turn":2}]')
        assert done2["status"] == "done"
        assert done2["reply"] == "reply 2"
        assert store.latest_messages_json() == '[{"turn":2}]'

        # Completing older turn 1 MUST NOT overwrite newer turn 2 checkpoint in agent_state
        done1 = store.complete_turn(t1["id"], "reply 1", messages_json='[{"turn":1}]')
        assert done1["status"] == "done"
        assert store.latest_messages_json() == '[{"turn":2}]'

        # Completing turn 3 advances checkpoint and agent_state remains strictly 1 row (O(1))
        t3 = store.create_turn("third prompt")
        assert t3["seq"] == 3
        err3 = store.complete_turn(t3["id"], "", messages_json='[{"turn":3}]', error="boom")
        assert err3["status"] == "error"
        assert err3["error"] == "boom"
        assert store.latest_messages_json() == '[{"turn":3}]'

        with sqlite3.connect(db_path) as con:
            count = con.execute("SELECT COUNT(*) FROM agent_state").fetchone()[0]
            assert count == 1

        assert [t["seq"] for t in store.list_turns()] == [1, 2, 3]
        assert [t["seq"] for t in store.list_turns(limit=2)] == [2, 3]
        assert store.get_turn(t1["id"])["reply"] == "reply 1"
        assert store.get_turn("turn_missing") is None
    finally:
        store.close()


def test_event_bus_thread_safe_publish_and_subscribe() -> None:
    async def _run() -> list[tuple[str, dict[str, Any]]]:
        bus = EventBus()
        got: list[tuple[str, dict[str, Any]]] = []
        ready = threading.Event()

        async def _consumer() -> None:
            async for ev, data in bus.subscribe():
                got.append((ev, data))
                if len(got) == 2:
                    break

        task = asyncio.create_task(_consumer())
        await asyncio.sleep(0.02)

        def _producer() -> None:
            ready.set()
            bus.publish("job_updated", {"job_id": "j1", "done": 1})
            bus.publish("data_changed", {"table": "items"})

        th = threading.Thread(target=_producer, daemon=True)
        th.start()
        await asyncio.wait_for(task, timeout=3.0)
        th.join(timeout=2.0)
        bus.close()
        return got

    events = asyncio.run(_run())
    assert events == [
        ("job_updated", {"job_id": "j1", "done": 1}),
        ("data_changed", {"table": "items"}),
    ]


def test_serialized_ask_ordering_and_turn_recovery(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    order_log: list[tuple[str, int]] = []
    t1_entered = threading.Event()
    allow_t1_finish = threading.Event()

    with ShellRuntime(proj) as rt:
        async def _handler(turn: dict[str, Any]) -> None:
            seq = int(turn["seq"])
            order_log.append(("start", seq))
            if seq == 1:
                t1_entered.set()
                await asyncio.to_thread(allow_t1_finish.wait, 5.0)
            await asyncio.to_thread(
                rt.complete_turn,
                turn["id"],
                f"reply-{seq}",
                json.dumps([{"seq": seq}]),
                None,
            )
            order_log.append(("end", seq))

        rt.agent_handler = _handler
        with ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
            r1 = client.post("/api/ask", json={"prompt": "first"})
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["seq"] == 1 and b1["status"] == "pending"
            assert t1_entered.wait(timeout=5.0)

            r2 = client.post("/api/ask", json={"prompt": "second"})
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["seq"] == 2 and b2["status"] == "pending"

            # While turn 1 is still running, turn 2 must NOT have started yet
            time.sleep(0.1)
            assert order_log == [("start", 1)]
            allow_t1_finish.set()

            # Poll GET /api/turns/{turn_id} recovery endpoint
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                g2 = client.get(f"/api/turns/{b2['turn_id']}")
                assert g2.status_code == 200
                if g2.json()["status"] == "done":
                    break
                time.sleep(0.03)
            assert client.get(f"/api/turns/{b1['turn_id']}").json()["reply"] == "reply-1"
            assert client.get(f"/api/turns/{b2['turn_id']}").json()["reply"] == "reply-2"
            assert client.get("/api/turns/turn_does_not_exist").status_code == 404

            assert order_log == [("start", 1), ("end", 1), ("start", 2), ("end", 2)]
            assert rt.store.latest_messages_json() == '[{"seq": 2}]'

            # Verify legacy routes are deleted
            for legacy in ("/api/watch", "/api/reply", "/api/ingest", "/api/commit-view", "/api/reread", "/api/extract", "/api/transcribe"):
                resp = client.post(legacy, json={}) if legacy != "/api/watch" else client.get(legacy)
                assert resp.status_code == 404, f"legacy route still mounted: {legacy}"


# ---------------------------------------------------------------------------
# 2. Jobs & _action_runner tests
# ---------------------------------------------------------------------------


def test_job_live_sse_progress_before_completion_and_queries(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    gate = tmp_path / "release_gate"

    with ShellRuntime(proj) as rt:
        fake_action(rt,
            "stream_demo",
            (
                '"""Emit progress mid-run, wait for gate, then write a table."""\n'
                "import time\n"
                "from pathlib import Path\n"
                "from marquis import report_progress\n"
                "def run(bucket, params):\n"
                '    report_progress({"phase": "demo", "done": 1, "total": 2, "label": "halfway"})\n'
                '    gate_path = Path(params["gate"])\n'
                "    deadline = time.monotonic() + 10.0\n"
                "    while not gate_path.exists() and time.monotonic() < deadline:\n"
                "        time.sleep(0.02)\n"
                '    bucket.add_table("demo_out", [{"id": "1", "val": "ok"}], key="id")\n'
                '    return {"table": "demo_out", "rows": 1}\n'
            ),
        )
        with ShellServer(rt) as srv:
            sse_ready = threading.Event()
            saw_mid_progress = threading.Event()
            events: list[dict[str, Any]] = []

            def _listen() -> None:
                with httpx.Client(base_url=srv.url, timeout=20.0) as sc:
                    with sc.stream("GET", "/api/events") as resp:
                        buf: list[str] = []
                        for line in resp.iter_lines():
                            if line == "":
                                frame = _parse_sse_frame(buf)
                                buf.clear()
                                if frame is None:
                                    continue
                                events.append(frame)
                                if frame["event"] == "ready":
                                    sse_ready.set()
                                elif frame["event"] == "job_updated" and frame["payload"].get("done") == 1 and frame["payload"].get("status") == "running":
                                    saw_mid_progress.set()
                                elif frame["event"] == "job_updated" and frame["payload"].get("status") == "done":
                                    return
                            else:
                                buf.append(line)

            listener = threading.Thread(target=_listen, daemon=True)
            listener.start()
            assert sse_ready.wait(timeout=5.0)

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(
                    lambda: httpx.post(
                        f"{srv.url}api/actions/stream_demo",
                        json={"params": {"gate": str(gate)}},
                        timeout=20.0,
                    )
                )
                # Progress MUST arrive BEFORE the gate is released (i.e. before completion)!
                assert saw_mid_progress.wait(timeout=5.0), "live progress did not stream before completion"
                assert not fut.done()

                # Running job is visible on GET /api/jobs while still executing
                jobs_now = httpx.get(f"{srv.url}api/jobs", timeout=5.0).json()["jobs"]
                running = [j for j in jobs_now if j["action"] == "stream_demo" and j["status"] == "running"]
                assert len(running) == 1
                assert running[0]["done"] == 1 and running[0]["total"] == 2

                # Release the gate so child completes
                gate.write_text("go")
                resp = fut.result(timeout=10.0)

            listener.join(timeout=5.0)
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            assert body["action"] == "stream_demo"
            assert body["job_id"].startswith("job_")
            assert body["result"] == {"table": "demo_out", "rows": 1}

            assert any(e["event"] == "data_changed" and e["payload"].get("table") == "demo_out" for e in events)
            job_rec = httpx.get(f"{srv.url}api/jobs/{body['job_id']}", timeout=5.0).json()
            assert job_rec["status"] == "done"

            q = httpx.post(f"{srv.url}api/sql", json={"sql": "SELECT id, val FROM demo_out"}, timeout=5.0)
            assert q.status_code == 200
            assert q.json()["rows"] == [{"id": "1", "val": "ok"}]


def test_job_stop_kills_pid_flushes_laceleaf_and_reuses_on_rerun(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    pid_file = tmp_path / "child.pid"
    first_done_file = tmp_path / "first_done"
    pause_flag = tmp_path / "pause_on_second"
    pause_flag.write_text("1")

    with ShellRuntime(proj) as rt:
        rt.bucket.add_table("items", [{"id": f"item_{i}", "n": i} for i in range(4)], key="id")
        fake_action(rt,
            "slow_batch",
            (
                '"""Process items slowly via Laceleaf tool; flush first unit then pause when flag exists."""\n'
                "import os, time\n"
                "from pathlib import Path\n"
                "import laceleaf\n"
                "from marquis import report_progress\n"
                "def run(bucket, params):\n"
                '    if params.get("pid_file"):\n'
                '        Path(params["pid_file"]).write_text(str(os.getpid()))\n'
                '    first_done = Path(params["first_done"]) if params.get("first_done") else None\n'
                '    pause = Path(params["pause_flag"]) if params.get("pause_flag") else None\n'
                '    @laceleaf.tool(columns={"doubled": int}, name="double_slow_test")\n'
                "    def double_slow(row):\n"
                '        if int(row["n"]) > 0 and pause is not None and pause.exists():\n'
                "            if first_done is not None:\n"
                "                first_done.write_text('1')\n"
                "            time.sleep(10.0)\n"
                '        return {"doubled": int(row["n"]) * 2}\n'
                "    rel = bucket.run(\n"
                '        double_slow, over=bucket["items"].order("n"), into="doubled_items",\n'
                "        reuse=True, parallel=1,\n"
                '        on_progress=lambda p: report_progress({"phase": "double", **p.to_dict()}),\n'
                "    )\n"
                '    s = rel.summary\n'
                '    return {"table": "doubled_items", "rows": int(rel.count()), "reused": int(s.reused), "processed": int(s.processed)}\n'
            ),
        )
        with ShellServer(rt) as srv:
            sse_ready = threading.Event()
            stop_events: list[dict[str, Any]] = []

            def _listen() -> None:
                with httpx.Client(base_url=srv.url, timeout=20.0) as sc:
                    with sc.stream("GET", "/api/events") as resp:
                        buf: list[str] = []
                        for line in resp.iter_lines():
                            if line == "":
                                frame = _parse_sse_frame(buf)
                                buf.clear()
                                if frame is None:
                                    continue
                                if frame["event"] == "ready":
                                    sse_ready.set()
                                else:
                                    stop_events.append(frame)
                                    if frame["event"] == "job_updated" and frame["payload"].get("status") == "stopped":
                                        return
                            else:
                                buf.append(line)

            th = threading.Thread(target=_listen, daemon=True)
            th.start()
            assert sse_ready.wait(timeout=5.0)

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(
                    lambda: httpx.post(
                        f"{srv.url}api/actions/slow_batch",
                        json={"params": {"pid_file": str(pid_file), "first_done": str(first_done_file), "pause_flag": str(pause_flag)}},
                        timeout=20.0,
                    )
                )
                deadline = time.monotonic() + 10.0
                while not first_done_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.03)
                assert first_done_file.exists(), "first item did not settle before timeout"

                running = [j for j in httpx.get(f"{srv.url}api/jobs", timeout=5.0).json()["jobs"] if j["status"] == "running"]
                assert len(running) == 1
                job_id = running[0]["job_id"]
                child_pid = int(pid_file.read_text().strip())

                stop_res = httpx.post(f"{srv.url}api/jobs/{job_id}/stop", timeout=10.0)
                assert stop_res.status_code == 200
                assert stop_res.json() == {"ok": True, "job_id": job_id, "stopped": True}

                act_res = fut.result(timeout=10.0)

            th.join(timeout=5.0)
            assert act_res.status_code == 499
            body = act_res.json()
            assert body == {
                "ok": False,
                "cancelled": True,
                "job_id": job_id,
                "action": "slow_batch",
                "code": "action_stopped",
                "error": "Stopped",
            }
            # Child PID must be dead
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)

            # First item was flushed by Laceleaf before exit -> data_changed emitted and rerun reuses it!
            assert any(e["event"] == "data_changed" and e["payload"].get("stopped") is True for e in stop_events)
            assert rt.bucket["doubled_items"].count() >= 1

            # Remove pause flag and rerun the SAME action -> Laceleaf reuses the flushed unit(s)!
            pause_flag.unlink()
            rerun = httpx.post(f"{srv.url}api/actions/slow_batch", json={}, timeout=15.0)
            assert rerun.status_code == 200
            assert rerun.json()["result"]["rows"] == 4
            assert rerun.json()["result"]["reused"] >= 1


def test_starter_read_pages_standalone_image_filter_and_pages_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_ocr_engine\n"
            "def _ok_ocr(img, **_):\n"
            '    return "SCANNED TEXT OK"\n'
            'register_ocr_engine("gf_test_ocr_ok", _ok_ocr)\n'
            "def _fail_ocr(img, **_):\n"
            '    raise RuntimeError("ocr boom")\n'
            'register_ocr_engine("gf_test_ocr_fail", _fail_ocr)\n'
        ),
    )
    img1 = _make_png(tmp_path / "scan1.png", "ONE")
    img2 = _make_png(tmp_path / "scan2.png", "TWO")

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([img1, img2])
        wait_for_text_reading(rt)
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # An explicit empty selection must never expand to the whole collection.
            bad = client.post(
                "/api/actions/read_pages",
                json={"params": {"pages": "all", "files": [], "engine": "gf_test_ocr_ok"}},
            )
            assert bad.status_code == 400
            assert bad.json()["code"] == "invalid_argument"

            # Filter strictly to scan1.png: scan1 is read, scan2 stays pending
            r1 = client.post(
                "/api/actions/read_pages",
                json={"params": {"files": ["scan1.png"], "engine": "gf_test_ocr_ok"}},
            )
            assert r1.status_code == 200
            assert r1.json()["result"]["reread"] == 1
            pending_files = [r["file"] for r in rt.run_sql("SELECT file FROM page_text_pending")["rows"]]
            assert pending_files == ["scan2.png"]

            # Total failure on scan2.png -> 500 run_failed
            r_fail = client.post(
                "/api/actions/read_pages",
                json={"params": {"files": ["scan2.png"], "engine": "gf_test_ocr_fail"}},
            )
            assert r_fail.status_code == 500
            assert r_fail.json()["code"] == "run_failed"


def test_starter_transcribe_total_partial_scoped_and_timing_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from pathlib import Path\n"
            "from laceleaf_tools import register_transcriber\n"
            "def _whole_ok(audio_path, **_):\n"
            '    return [{"t0": 0.0, "t1": 0.5, "text": "spoken whole clip", "timing": "whole"}]\n'
            "def _partial(audio_path, **_):\n"
            "    if Path(audio_path).stat().st_size > 25000:\n"
            '        raise RuntimeError("corrupt audio")\n'
            '    return [{"t0": 0.0, "t1": 0.5, "text": "good audio clip", "timing": "whole"}]\n'
            "def _all_fail(audio_path, **_):\n"
            '    raise RuntimeError("asr down")\n'
            'register_transcriber("gf_asr_whole", _whole_ok)\n'
            'register_transcriber("gf_asr_partial", _partial)\n'
            'register_transcriber("gf_asr_fail", _all_fail)\n'
        ),
    )
    wav_a = _make_wav(tmp_path / "good_a.wav", duration_s=0.5)
    wav_b = _make_wav(tmp_path / "bad_b.wav", duration_s=1.2)

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([wav_a, wav_b])
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # Total failure -> 500
            r_fail = client.post("/api/actions/transcribe", json={"params": {"files": ["good_a.wav"], "engine": "gf_asr_fail"}})
            assert r_fail.status_code == 500

            # Partial failure (1 good, 1 bad) -> 200 with failed=1 and error summary
            r_part = client.post("/api/actions/transcribe", json={"params": {"engine": "gf_asr_partial"}})
            assert r_part.status_code == 200
            res_part = r_part.json()["result"]
            assert res_part["rows"] == 1
            assert res_part["failed"] == 1
            assert "corrupt audio" in res_part["error"]

            # Timing="whole" preserved on transcripts row
            trows = rt.run_sql("SELECT file, timing, text FROM transcripts")["rows"]
            assert len(trows) == 1
            assert trows[0]["file"] == "good_a.wav"
            assert trows[0]["timing"] == "whole"

            # Transcribe bad_b.wav with working engine and verify scoped rows count == 1 (not 2!)
            r_scoped = client.post(
                "/api/actions/transcribe",
                json={"params": {"files": ["bad_b.wav"], "engine": "gf_asr_whole"}},
            )
            assert r_scoped.status_code == 200
            assert r_scoped.json()["result"]["rows"] == 1
            assert rt.bucket["transcripts"].count() == 2


def test_starter_extract_over_csv_total_and_partial_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "from laceleaf_tools import register_extractor\n"
            "def _ok(system_prompt, user_content, **_):\n"
            '    text = user_content if isinstance(user_content, str) else ""\n'
            '    if "hydrant" in text:\n'
            '        return {"found": [{"field": "issue", "quote": "broken hydrant", "value": "hydrant", "column": "notes"}]}\n'
            '    if "pothole" in text:\n'
            '        return {"found": [{"field": "issue", "quote": "deep pothole", "value": "pothole", "column": "notes"}]}\n'
            '    return {"found": []}\n'
            "def _partial(system_prompt, user_content, **_):\n"
            '    text = user_content if isinstance(user_content, str) else ""\n'
            '    if "pothole" in text:\n'
            '        raise RuntimeError("row llm error")\n'
            '    return {"found": [{"field": "issue", "quote": "broken hydrant", "value": "hydrant", "column": "notes"}]}\n'
            "def _fail(system_prompt, user_content, **_):\n"
            '    raise RuntimeError("extractor offline")\n'
            'register_extractor("gf_ext_ok", _ok)\n'
            'register_extractor("gf_ext_partial", _partial)\n'
            'register_extractor("gf_ext_fail", _fail)\n'
        ),
    )
    csv_path = tmp_path / "complaints.csv"
    csv_path.write_text(
        "id,notes\nc1,Resident reported broken hydrant yesterday.\nc2,Driver hit a deep pothole today.\n",
        encoding="utf-8",
    )

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        rt.upload_files([csv_path])
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            # Total failure -> 500
            rf = client.post(
                "/api/actions/extract_fields",
                json={"params": {"table": "ext_fail", "fields": ["issue"], "source_table": "complaints", "engine": "gf_ext_fail"}},
            )
            assert rf.status_code == 500

            # Partial failure -> 200 with failed=1 and error
            rp = client.post(
                "/api/actions/extract_fields",
                json={"params": {"table": "ext_partial", "fields": {"issue": "VARCHAR"}, "source_table": "complaints", "engine": "gf_ext_partial"}},
            )
            assert rp.status_code == 200
            assert rp.json()["result"]["rows"] == 1
            assert rp.json()["result"]["failed"] == 1
            assert "row llm error" in rp.json()["result"]["error"]

            # Full success over CSV with prompt and list fields
            ro = client.post(
                "/api/actions/extract_fields",
                json={"params": {"table": "ext_ok", "fields": ["issue"], "prompt": "Find issues", "source_table": "complaints", "source_columns": ["notes"], "engine": "gf_ext_ok"}},
            )
            assert ro.status_code == 200
            assert ro.json()["result"]["rows"] == 2
            assert ro.json()["result"]["source_table"] == "complaints"
            assert ro.json()["result"]["source_columns"] == ["notes"]


# ---------------------------------------------------------------------------
# 4. BucketOps tests (roles, reserved names, keyless drop, promote/replace, zero leaked uploads)
# ---------------------------------------------------------------------------


def test_bucket_ops_roles_reserved_names_keyless_promote_and_temp_cleanup(tmp_path: Path) -> None:
    # Unit checks for table_role and reserved allocation
    assert table_role("files", "collection") == "system"
    assert table_role("review_flags", "table") == "system"
    assert table_role("pages", "view") == "system"
    assert table_role("page_text", "view") == "system"
    assert table_role("page_text_pending", "view") == "system"
    assert table_role("_laceleaf_internal", "table") == "system"
    assert table_role("transcripts", "layer") == "layer"
    assert table_role("entities", "layer") == "layer"
    assert table_role("donors", "table") == "table"

    for rname in ("files", "review_flags", "transcripts", "pages", "page_text", "page_text_ocr", "_internal"):
        assert is_reserved_table_name(rname)
    assert allocate_table_name("files.csv", set()) == "table_files"
    assert allocate_table_name("files.csv", {"table_files"}) == "table_files_2"

    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
        # 1. Drop reserved-named files.csv -> allocated as table_files (keyless!)
        r_csv = client.post(
            "/api/upload",
            files={"files": ("files.csv", b"vendor,invoice,amount\nAcme,101,50\nBeta,102,75\n", "text/csv")},
        )
        assert r_csv.status_code == 200
        b_csv = r_csv.json()
        assert b_csv["tables_added"] == ["table_files"]
        assert b_csv["open_table"] == "table_files"

        # 2. Follow-up a.txt succeeds cleanly into the 'files' collection!
        r_txt = client.post(
            "/api/upload",
            files={"files": ("a.txt", b"hello journalist world", "text/plain")},
        )
        assert r_txt.status_code == 200
        assert r_txt.json()["files_count"] == 1

        # Verify ZERO leaked uploads/ directory in project!
        assert not (proj / "uploads").exists()

        # Check /api/state table metadata: role present, keyless key_columns==[], NO row_count
        state = client.get("/api/state").json()
        assert state["tables"]["files"]["role"] == "system"
        assert state["tables"]["table_files"]["role"] == "table"
        assert state["tables"]["table_files"]["key_columns"] == []
        assert "row_count" not in state["tables"]["table_files"]

        # 3. Promote table_files to composite key via POST /api/tables/{name}/import (replace)
        r_imp = client.post(
            "/api/tables/table_files/import",
            data={"key": '["vendor","invoice"]', "mode": "replace"},
            files={"file": ("updated.csv", b"vendor,invoice,amount,note\nAcme,101,60,init\nGamma,103,90,init\n", "text/csv")},
        )
        assert r_imp.status_code == 200
        imp_body = r_imp.json()
        assert imp_body["key_columns"] == ["vendor", "invoice"]
        assert imp_body["rows"] == 2

        # 4. Partial upsert via POST /api/tables/{name} on keyed table preserves existing columns
        r_up = client.post(
            "/api/tables/table_files",
            json={"rows": [{"vendor": "Acme", "invoice": 101, "note": "checked"}]},
        )
        assert r_up.status_code == 200
        rows = rt.run_sql("SELECT vendor, invoice, amount, note FROM table_files ORDER BY vendor")["rows"]
        assert rows[0]["vendor"] == "Acme" and rows[0]["amount"] == 60 and rows[0]["note"] == "checked"

        # Still zero leaked uploads/ directory!
        assert not (proj / "uploads").exists()


# ---------------------------------------------------------------------------
# 5. Agent tests (inspect_workspace, get_tools, actions, views, serialized turns)
# ---------------------------------------------------------------------------


def test_agent_tools_workspace_actions_views_and_serialized_turns(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt:
        rt.bucket.add_table("donors", [{"id": "d1", "name": "Alice", "amount": 100}, {"id": "d2", "name": "Bob", "amount": 200}, {"id": "d3", "name": "Cara", "amount": 300}], key="id")

        # inspect_workspace is metadata-only (no sample_rows, no row_count), views, actions, jobs, ui_context
        ws = rt.inspect_workspace({"active_view": "table"})
        assert set(ws.keys()) == {"tables", "actions", "jobs", "groups", "ui_context"}
        donors = ws["tables"]["donors"]
        assert "sample_rows" not in donors
        assert "row_count" not in donors
        assert donors["role"] == "table"
        assert {c["name"] for c in donors["columns"]} >= {"id", "name", "amount"}
        assert all(set(c.keys()) == {"name", "type"} for c in donors["columns"])
        assert ws["ui_context"] == {"active_view": "table"}
        assert any(a["name"] == "extract_fields" for a in ws["actions"])

        # table_stats computes compact per-column stats on demand
        stats = rt.table_stats("donors")
        assert stats["row_count"] == 3
        assert "sampled" not in stats
        assert "first_rows_only" not in stats
        assert "text_sampled_rows" not in stats
        cols_by_name = {c["name"]: c for c in stats["columns"]}
        assert cols_by_name["amount"]["min"] == 100
        assert cols_by_name["amount"]["max"] == 300
        assert cols_by_name["amount"]["null_count"] == 0
        assert cols_by_name["name"]["min_len"] == 3
        assert cols_by_name["name"]["max_len"] == 5
        assert "length_sampled" not in cols_by_name["name"]
        assert "distinct_sampled" not in cols_by_name["name"]

def test_search_view_errors_unicode_upload_and_laceleaf_mount(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
        # Unicode filename upload + zero leaked uploads/
        r_up = client.post(
            "/api/upload",
            files={"files": ("résumé_日本語.txt", b"municipal transit contract oversight", "text/plain")},
        )
        assert r_up.status_code == 200
        assert r_up.json()["filenames"] == ["résumé_日本語.txt"]
        assert not (proj / "uploads").exists()

        # Seed searchable page_text + transcripts rows
        rt.bucket.add_table(
            "transcripts",
            [{"id": "t1", "file": "clip.wav", "t0": 0.0, "t1": 2.0, "text": "municipal transit hearing"}],
            key="id",
        )
        rt.bucket.add_table(
            "doc_tags",
            [{"id": "m1", "file": "clip.wav", "topic": "transit"}],
            key="id",
        )
        r_s1 = client.get("/api/search", params={"q": "municipal", "kind": "transcripts"})
        assert r_s1.status_code == 200
        assert len(r_s1.json()["hits"]) == 1
        assert r_s1.json()["hits"][0]["file"] == "clip.wav"

        r_s2 = client.get(
            "/api/search",
            params={"q": "municipal", "kind": "transcripts", "table": "doc_tags", "col": "topic", "val": "transit"},
        )
        assert r_s2.status_code == 200
        assert len(r_s2.json()["hits"]) == 1

        # View errors stored in memory (not shell.db)
        assert client.get("/api/view-error").status_code == 404

        # /laceleaf mount serves laceleaf.ui assets
        assert client.get("/laceleaf/ui/index.js").status_code == 200


# ---------------------------------------------------------------------------
# 6. Codex #15934 & Claude #15933 regressions + Agent, CLI & Concurrency checks
# ---------------------------------------------------------------------------


def test_job_result_omitted_from_shared_records_and_list_jobs_bounded(tmp_path: Path) -> None:
    sentinel = "SECRET_RESULT_PAYLOAD_SENTINEL"
    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=20.0) as client:
        fake_action(rt,
            "emit_secret",
            (
                '"""Return a large/private payload directly to caller."""\n'
                "def run(bucket, params):\n"
                f'    return {{"payload": {sentinel!r}, "n": params.get("n", 0)}}\n'
            ),
        )

        # Capture SSE job_updated frames while running the action
        seen_events: list[dict[str, Any]] = []
        ready_ev = threading.Event()
        stop_ev = threading.Event()

        def _watch() -> None:
            with httpx.Client(base_url=srv.url, timeout=None) as sc, sc.stream("GET", "/api/events") as resp:
                buf: list[str] = []
                for line in resp.iter_lines():
                    if stop_ev.is_set():
                        break
                    if line == "":
                        frame = _parse_sse_frame(buf)
                        buf.clear()
                        if frame:
                            if frame["event"] == "ready":
                                ready_ev.set()
                            elif frame["event"] == "job_updated":
                                seen_events.append(frame["payload"])
                    else:
                        buf.append(line)

        th = threading.Thread(target=_watch, daemon=True)
        th.start()
        assert ready_ev.wait(timeout=5.0)

        r = client.post("/api/actions/emit_secret", json={"params": {"n": 1}})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["result"]["payload"] == sentinel
        job_id = body["job_id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(e.get("job_id") == job_id and e.get("status") == "done" for e in seen_events):
            time.sleep(0.02)
        stop_ev.set()
        rt.events.publish("noop", {})
        th.join(timeout=3.0)

        # Sentinel MUST NOT appear in /api/state, /api/jobs, /api/jobs/{id}, SSE job_updated, or inspect_workspace()
        state_text = json.dumps(client.get("/api/state").json())
        jobs_text = json.dumps(client.get("/api/jobs").json())
        one_job = client.get(f"/api/jobs/{job_id}").json()
        ws_text = json.dumps(rt.inspect_workspace())
        sse_text = json.dumps(seen_events)
        for label, blob in (
            ("/api/state", state_text),
            ("/api/jobs", jobs_text),
            ("/api/jobs/{id}", json.dumps(one_job)),
            ("inspect_workspace", ws_text),
            ("SSE job_updated", sse_text),
        ):
            assert sentinel not in blob, f"result leaked into {label}"
        assert "result" not in one_job

        # list_jobs() bounds finished jobs (20 most recent) while keeping all running jobs
        rt.jobs._jobs["job_running_live"] = {"id": "job_running_live", "job_id": "job_running_live", "status": "running"}
        for idx in range(25):
            jid = f"job_hist_{idx:02d}"
            record = {"id": jid, "job_id": jid, "status": "running"}
            rt.jobs._jobs[jid] = record
            rt.jobs._finish(record, "done", None, None)
        listed = rt.jobs.list_jobs()
        running_ids = [j["job_id"] for j in listed if j["status"] == "running"]
        finished_ids = [j["job_id"] for j in listed if j["status"] != "running"]
        assert running_ids == ["job_running_live"]
        assert len(finished_ids) == 20
        assert rt.jobs.get_job("job_hist_00") is None
        assert len(rt.jobs._jobs) == 21


def test_agent_contract_elements_history_reopen_warnings_and_error_isolation(tmp_path: Path) -> None:
    fn_model = FunctionModel(lambda msgs, info: ModelResponse(parts=[TextPart("ok")]))
    assert resolve_model(fn_model) is fn_model
    assert isinstance(resolve_model("test"), TestModel)

    # History persists across ShellRuntime reopen + error isolation recovers on next turn
    proj = tmp_path / "proj_hist"
    seen_lens: list[int] = []

    def _echo_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        seen_lens.append(len(messages))
        return ModelResponse(parts=[TextPart(f"len={len(messages)}")])

    with ShellRuntime(proj) as rt1:
        rt1.agent_handler = make_agent_handler(rt1, model=FunctionModel(_echo_model))
        with ShellServer(rt1) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as c:
            tid1 = c.post("/api/ask", json={"prompt": "first"}).json()["turn_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and c.get(f"/api/turns/{tid1}").json()["status"] == "pending":
                time.sleep(0.02)
            assert c.get(f"/api/turns/{tid1}").json()["reply"] == "len=1"
            assert len(load_history(rt1)) >= 2

    with ShellRuntime(proj) as rt2:
        assert len(load_history(rt2)) >= 2
        calls = {"n": 0}

        def _flaky(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            del info
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("simulated upstream failure")
            seen_lens.append(len(messages))
            return ModelResponse(parts=[TextPart(f"recovered len={len(messages)}")])

        rt2.agent_handler = make_agent_handler(rt2, model=FunctionModel(_flaky))
        with ShellServer(rt2) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as c:
            tid_err = c.post("/api/ask", json={"prompt": "fail once"}).json()["turn_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and c.get(f"/api/turns/{tid_err}").json()["status"] == "pending":
                time.sleep(0.02)
            t_err = c.get(f"/api/turns/{tid_err}").json()
            assert t_err["status"] == "error" and "simulated upstream failure" in (t_err["error"] or "")

            tid_ok = c.post("/api/ask", json={"prompt": "succeed"}).json()["turn_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and c.get(f"/api/turns/{tid_ok}").json()["status"] == "pending":
                time.sleep(0.02)
            t_ok = c.get(f"/api/turns/{tid_ok}").json()
            assert t_ok["status"] == "done" and t_ok["reply"] == "recovered len=3"
    assert seen_lens == [1, 3]


def test_cli_port_zero_sigterm_and_transcribe_model_capability(tmp_path: Path) -> None:
    assert build_parser().parse_args([]).transcribe_model is None
    assert build_parser().parse_args(["--transcribe-model", "gemini/gemini-2.5-flash"]).transcribe_model == "gemini/gemini-2.5-flash"

    with ShellRuntime(tmp_path / "proj_cap", transcribe_model="gemini/gemini-2.5-flash") as rt:
        assert rt.get_state()["capabilities"]["transcribe_model"] == "gemini/gemini-2.5-flash"

    proc = subprocess.Popen(
        [sys.executable, "-m", "marquis.cli", "--project", str(tmp_path / "cli_proj"), "--port", "0", "--no-logfire"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert "listening at http://127.0.0.1:" in line, f"unexpected startup line: {line!r}"
        url = line.split("listening at ", 1)[1].split(" ", 1)[0]
        assert httpx.get(f"{url}api/state", timeout=5.0).status_code == 200
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10.0) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


def test_derived_layer_policy_jsonl_upload_corrupt_and_read_during_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdfs = generate_messy_corpus(tmp_path / "corpus")[:3]
    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        (
            "import time\n"
            "from laceleaf_tools import register_extractor\n"
            "def _slow_ext(s, u, **_):\n"
            "    time.sleep(0.15)\n"
            '    return {"found": [{"field": "vendor", "quote": "Vendor:", "value": "Acme", "page": 1}]}\n'
            'register_extractor("gf_slow_rw", _slow_ext)\n'
        ),
    )

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=30.0) as client:
        # Upload valid PDFs + corrupt PDF + .jsonl + .jsonl.gz + traversal filename
        jsonl_bytes = b'{"city":"Boston","cost":10}\n{"city":"Austin","cost":20}\n'
        r_up = client.post(
            "/api/upload",
            files=[
                ("files", (pdfs[0].name, pdfs[0].read_bytes(), "application/pdf")),
                ("files", (pdfs[1].name, pdfs[1].read_bytes(), "application/pdf")),
                ("files", ("corrupt.pdf", b"not-a-pdf", "application/pdf")),
                ("files", ("../../safe_name.txt", b"sanitized path content", "text/plain")),
                ("files", ("cities.jsonl", jsonl_bytes, "application/json")),
                ("files", ("cities_gz.jsonl.gz", gzip.compress(jsonl_bytes), "application/gzip")),
            ],
        )
        assert r_up.status_code == 200
        ub = r_up.json()
        assert "cities" in ub["tables_added"] and "cities_gz" in ub["tables_added"]
        assert "safe_name.txt" in ub["filenames"]
        wait_for_text_reading(rt)

        # Read-during-write concurrency: SQL and /api/state stay 200 OK while slow extract writes
        ext_out: dict[str, Any] = {}

        def _do_ext() -> None:
            with httpx.Client(base_url=srv.url, timeout=30.0) as c2:
                resp = c2.post(
                    "/api/actions/extract_fields",
                    json={"params": {"table": "ext_conc", "fields": {"vendor": "VARCHAR"}, "engine": "gf_slow_rw"}},
                )
                ext_out["status"] = resp.status_code
                ext_out["body"] = resp.json()

        th = threading.Thread(target=_do_ext, daemon=True)
        th.start()
        reads_ok = 0
        while th.is_alive():
            assert client.post("/api/sql", json={"sql": "SELECT COUNT(*) AS n FROM files"}).status_code == 200
            assert client.get("/api/state").status_code == 200
            reads_ok += 1
            time.sleep(0.03)
        th.join(timeout=20.0)
        assert ext_out.get("status") == 200 and ext_out["body"]["ok"] is True
        assert reads_ok >= 2

        # Derived layer rejects direct writes with 409 policy_violation
        r_pol = client.post("/api/tables/ext_conc", json={"rows": [{"vendor": "Hack"}]})
        assert r_pol.status_code == 409
        assert r_pol.json()["code"] == "policy_violation"


def test_pyproject_laceleaf_extras_and_mixed_upload_open_table(tmp_path: Path) -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    import re
    assert any(
        re.fullmatch(r"laceleaf\[ocr,audio,geocode\](?:>=|==)\d+\.\d+\.\d+(?:a\d+|b\d+|rc\d+)?", dep)
        for dep in deps
    )
    assert "av" not in deps
    assert "faster-whisper" not in deps

    pdf_path = generate_messy_corpus(tmp_path / "corpus")[0]
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
        # Mixed drop (PDF + CSV) stays on Files: open_table is None, both file and table ingested
        r_mix = client.post(
            "/api/upload",
            files=[
                ("files", (pdf_path.name, pdf_path.read_bytes(), "application/pdf")),
                ("files", ("contracts.csv", b"vendor,amount\nAcme,500\n", "text/csv")),
            ],
        )
        assert r_mix.status_code == 200
        b_mix = r_mix.json()
        assert b_mix["tables_added"] == ["contracts"]
        assert b_mix["files_count"] == 1
        assert b_mix["open_table"] is None

        # Standalone CSV drop still opens Table directly
        r_solo = client.post(
            "/api/upload",
            files=[("files", ("vendors.csv", b"name,city\nBeta,Boston\n", "text/csv"))],
        )
        assert r_solo.status_code == 200
        b_solo = r_solo.json()
        assert b_solo["tables_added"] == ["vendors"]
        assert b_solo["open_table"] == "vendors"


def test_files_count_state(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    pdf_path = generate_messy_corpus(tmp_path / "corpus")[0]

    with ShellRuntime(proj) as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
        st0 = client.get("/api/state").json()
        assert "my_work" not in st0
        assert st0["files_count"] == 0
        assert client.post("/api/my-work", json={"table": "contracts"}).status_code == 404

        # Upload a PDF + two CSVs
        r_up = client.post(
            "/api/upload",
            files=[
                ("files", (pdf_path.name, pdf_path.read_bytes(), "application/pdf")),
                ("files", ("contracts.csv", b"vendor,amount\nAcme,500\n", "text/csv")),
                ("files", ("invoices.csv", b"vendor,total\nBeta,900\n", "text/csv")),
            ],
        )
        assert r_up.status_code == 200

        st1 = client.get("/api/state").json()
        assert st1["files_count"] == 1
        assert "my_work" not in st1
        assert "pinned" not in st1["tables"]["contracts"]
        assert "pinned" not in st1["tables"]["invoices"]

    # Persists across runtime restart
    with ShellRuntime(proj) as rt2:
        st_restart = rt2.get_state()
        assert st_restart["files_count"] == 1
        assert "my_work" not in st_restart


def test_turn_context_lists_current_tables_on_each_turn(tmp_path: Path) -> None:
    import asyncio
    from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel
    from marquis.agent import create_agent, run_agent_turn

    proj = tmp_path / "proj"
    contracts_csv = tmp_path / "contracts.csv"
    contracts_csv.write_text("vendor,amount\nAcme Secret Sample Row,500\n", encoding="utf-8")

    seen_prompts: list[str] = []

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        for part in reversed(messages[-1].parts):
            if isinstance(part, UserPromptPart):
                seen_prompts.append(str(part.content))
                return ModelResponse(parts=[TextPart("ack")])
        return ModelResponse(parts=[TextPart("done")])

    with ShellRuntime(proj, extract_model="test/default") as rt:
        rt.upload_files([contracts_csv])
        ag = create_agent(FunctionModel(_model_fn))

        asyncio.run(run_agent_turn(rt, "turn one", agent=ag, ui_context={"active_view": "files"}))
        assert len(seen_prompts) == 1
        assert "[Actions]" in seen_prompts[0] and "extract_fields" in seen_prompts[0].split("[Actions] ")[1].splitlines()[0]
        assert '"extract_model": "test/default"' in seen_prompts[0]
        assert "[Tables]" in seen_prompts[0]
        assert "contracts (table)" in seen_prompts[0]
        assert "pdf_contracts" not in seen_prompts[0]
        assert "Acme Secret Sample Row" not in seen_prompts[0]

        # Simulate a new derived layer created between turns (e.g. by Extract)
        with rt.ops.lock:
            rt.bucket.add_table("pdf_contracts", [{"file": "c1.pdf", "amount": 500}], key="file")
            # Mark as layer via table_role check: also test real layer via a tiny laceleaf tool if needed,
            # and verify table refresh appears in turn 2 prompt without inspect_workspace.
        asyncio.run(run_agent_turn(rt, "COMMIT_NOW", agent=ag, ui_context={"active_view": "table"}))
        assert len(seen_prompts) == 2
        assert "[Tables]" in seen_prompts[1]
        assert "contracts (table)" in seen_prompts[1]
        assert "pdf_contracts (" in seen_prompts[1]
        assert "Acme Secret Sample Row" not in seen_prompts[1]

def test_slow_subscriber_reconnects_without_losing_other_subscribers():
    async def check():
        bus = EventBus()
        with bus.subscription() as slow, bus.subscription() as fast:
            assert slow is not None and fast is not None and slow.maxsize > 0
            for n in range(slow.maxsize + 1):
                bus.publish("data_changed", {"n": n})
                assert await fast.get() == ("data_changed", {"n": n})
            assert await slow.get() is None

    asyncio.run(check())


def test_agent_action_params_in_prompt_agent_flag_forwarding_and_error_examples(tmp_path: Path) -> None:
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel
    from marquis.agent import build_system_prompt, create_agent, run_agent_turn

    prompt = build_system_prompt()
    assert "open_panes" in prompt
    assert "commit_view" not in prompt
    assert "wait=True" in prompt

    class _FakeJobs:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict, bool]] = []

        def list_actions(self) -> list[str]:
            return ["extract_fields", "read_pages", "read_text", "custom"]

        def describe_action(self, name: str) -> dict:
            if name == "extract_fields":
                return {
                    "name": "extract_fields",
                    "title": "Extract fields with citations",
                    "params": [{"name": "table"}, {"name": "fields"}],
                    "examples": [{"table": "cats", "fields": {"category": {"choices": ["letter", "memo"]}}}],
                }
            if name == "read_pages":
                return {"name": "read_pages", "title": "OCR pages", "params": [{"name": "files"}, {"name": "pages"}]}
            return {"name": name, "params": []}

        def run(self, name: str, params=None, *, agent: bool = False):
            self.calls.append(("run", name, dict(params or {}), agent))
            if (params or {}).get("bad"):
                raise ValueError("bad field spec")
            return {"ok": True, "result": {"table": "cats", "rows": 2}}

        def start(self, name: str, params=None, *, wait_seconds: float = 0, agent: bool = False):
            self.calls.append(("start", name, dict(params or {}), agent))
            return {"ok": True, "job_id": "job_123"}

    class _FakeRuntime:
        def __init__(self) -> None:
            self.jobs = _FakeJobs()

        def list_tables(self) -> dict:
            return {}

        def inspect_workspace(self, ui_ctx) -> dict:
            return {"actions": ["extract_fields", "read_pages", "read_text", "custom"], "tables": {}}

    rt = _FakeRuntime()
    seen_prompts: list[str] = []
    tool_returns: list[dict] = []
    step = {"n": 0}

    def _model_fn(messages, _info):
        step["n"] += 1
        if step["n"] == 1:
            seen_prompts.append(str(messages[-1].parts[-1].content))
            return ModelResponse(parts=[
                ToolCallPart("inspect_workspace", {}),
                ToolCallPart("run_action", {"name": "read_text", "params": {"files": ["doc.pdf"]}, "wait": False}),
                ToolCallPart("run_action", {"name": "extract_fields", "params": {"bad": True}, "wait": True}),
                ToolCallPart("run_action", {"name": "extract_fields", "params": {"table": "cats", "wait": True}, "wait": False}),
                ToolCallPart("run_action", {"name": "read_pages", "params": {"pages": "pending"}, "wait": False}),
            ])
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart) and part.tool_name in ("run_action", "inspect_workspace"):
                tool_returns.append((part.tool_name, part.content))
        return ModelResponse(parts=[TextPart("ok")])

    ag = create_agent(FunctionModel(_model_fn))
    asyncio.run(run_agent_turn(rt, "check actions", agent=ag, reset_history=True))

    actions_line = seen_prompts[0].split("[Actions] ")[1].splitlines()[0]
    assert "extract_fields(table, fields) [Extract fields with citations]" in actions_line
    assert "read_pages(files, pages) [OCR pages]" in actions_line
    assert "read_text" not in actions_line
    assert "custom" in actions_line

    assert sorted(rt.jobs.calls, key=repr) == sorted([
        ("run", "extract_fields", {"bad": True}, True),
        ("run", "extract_fields", {"table": "cats"}, True),
        ("start", "read_pages", {"pages": "pending"}, True),
    ], key=repr)
    assert len(tool_returns) == 5
    (_, ws_ret), (_, rt_refusal), (_, err_ret), (_, ok_wait_ret), (_, bg_ret) = tool_returns
    assert "read_text" not in ws_ret["actions"]
    assert rt_refusal["ok"] is False and "read_pages" in rt_refusal["error"]
    assert err_ret["ok"] is False
    assert err_ret["params"] == ["table", "fields"]
    assert err_ret["examples"] == [{"table": "cats", "fields": {"category": {"choices": ["letter", "memo"]}}}]
    assert ok_wait_ret["result"]["rows"] == 2
    assert bg_ret["status"] == "running" and "note" in bg_ret
