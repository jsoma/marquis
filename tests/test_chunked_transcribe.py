"""Focused tests for resumable chunked transcription in starter actions/transcribe.py."""
from __future__ import annotations

import concurrent.futures
import json
import math
import os
import struct
import time
import types
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest

from marquis.jobs import ActionStoppedError
from marquis.server import ShellRuntime, ShellServer


def _make_banded_wav(dest: Path, band_durations_and_amps: list[tuple[float, int]], sr: int = 16000) -> Path:
    """Write a mono 16 kHz PCM WAV whose consecutive time bands have distinct peak amplitudes."""
    frames = bytearray()
    for dur_s, amp in band_durations_and_amps:
        n_frames = int(round(dur_s * sr))
        for i in range(n_frames):
            sample = int(amp * math.sin(2.0 * math.pi * 440.0 * i / sr))
            frames.extend(struct.pack("<h", sample))
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))
    return dest


def _install_chunk_transcriber(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    log_path: Path,
    pause_flag: Path | None = None,
    clip2_started: Path | None = None,
) -> None:
    """Register a fast deterministic Laceleaf transcriber in child action subprocesses."""
    stub_dir = tmp_path / "_chunk_asr_stub"
    stub_dir.mkdir(parents=True, exist_ok=True)
    code = (
        "import json, os, struct, time, wave\n"
        "from pathlib import Path\n"
        "from laceleaf_tools import register_transcriber\n"
        "def _detect_band(audio_path):\n"
        "    with wave.open(str(audio_path), 'rb') as wf:\n"
        "        sr = wf.getframerate()\n"
        "        n = wf.getnframes()\n"
        "        raw = wf.readframes(min(n, 2000))\n"
        "    dur = round(n / sr, 3)\n"
        "    samples = struct.unpack(f'<{len(raw) // 2}h', raw) if raw else (0,)\n"
        "    peak = max(abs(s) for s in samples)\n"
        "    if peak < 6000:\n"
        "        band = 1\n"
        "    elif peak < 12000:\n"
        "        band = 2\n"
        "    else:\n"
        "        band = 3\n"
        "    return band, dur\n"
        "def _chunk_asr(audio_path, *, model=None, language=None):\n"
        "    band, dur = _detect_band(audio_path)\n"
        "    log_file = Path(os.environ['CHUNK_ASR_LOG'])\n"
        "    with log_file.open('a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps({'band': band, 'dur': dur, 'model': model, 'language': language, 'path': str(audio_path)}) + '\\n')\n"
        "    pause = os.environ.get('CHUNK_ASR_PAUSE_FLAG')\n"
        "    started = os.environ.get('CHUNK_ASR_CLIP2_STARTED')\n"
        "    if band == 2 and pause and Path(pause).exists():\n"
        "        if started:\n"
        "            Path(started).write_text('started', encoding='utf-8')\n"
        "        time.sleep(10.0)\n"
        "    return [\n"
        "        {'t0': 0.25, 't1': min(1.5, dur), 'text': f'alpha band{band} witness testimony'},\n"
        "        {'t0': max(0.5, dur - 0.5), 't1': dur + 0.5, 'text': f'boundary band{band} tail'},\n"
        "    ]\n"
        "register_transcriber('chunk_test_asr', _chunk_asr)\n"
    )
    (stub_dir / "sitecustomize.py").write_text(code, encoding="utf-8")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}{os.pathsep}{existing}" if existing else str(stub_dir))
    monkeypatch.setenv("CHUNK_ASR_LOG", str(log_path))
    if pause_flag is not None:
        monkeypatch.setenv("CHUNK_ASR_PAUSE_FLAG", str(pause_flag))
    else:
        monkeypatch.delenv("CHUNK_ASR_PAUSE_FLAG", raising=False)
    if clip2_started is not None:
        monkeypatch.setenv("CHUNK_ASR_CLIP2_STARTED", str(clip2_started))
    else:
        monkeypatch.delenv("CHUNK_ASR_CLIP2_STARTED", raising=False)


def _set_clip_seconds(rt: ShellRuntime, seconds: float) -> None:
    path = Path(os.environ["PYTHONPATH"].split(os.pathsep)[0]) / "sitecustomize.py"
    with path.open("a") as stream:
        stream.write(f"\nfrom marquis.actions.assets import transcribe\ntranscribe.CLIP_SECONDS = {seconds!r}\n")


def _read_calls(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    return [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_chunked_transcribe_timestamps_boundary_clamping_and_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "calls.jsonl"
    _install_chunk_transcriber(monkeypatch, tmp_path, log_path=log_path)

    wav9 = _make_banded_wav(tmp_path / "hearing.wav", [(3.0, 3000), (3.0, 9000), (3.0, 15000)])
    wav10 = _make_banded_wav(tmp_path / "ten_sec.wav", [(4.0, 3000), (4.0, 9000), (2.0, 15000)])

    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv:
        _set_clip_seconds(rt, 3.0)
        rt.upload_files([wav9])
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            res = client.post(
                "/api/actions/transcribe",
                json={
                    "params": {
                        "files": ["hearing.wav"],
                        "engine": "chunk_test_asr",
                        "model": "tiny",
                        "language": "en",
                    }
                },
            )
            assert res.status_code == 200
            body = res.json()["result"]
            assert body["table"] == "transcripts"
            assert body["rows"] == 6  # 3 clips x 2 segments
            assert rt.bucket["transcripts"].bindings == {
                "text": {"kind": "text", "column": "text"},
                "time": {"kind": "time", "columns": ["t0", "t1"]},
                "cite": {"kind": "cite", "column": "cite", "location": "time_range"},
            }

            calls = _read_calls(log_path)
            assert [(c["band"], c["dur"]) for c in calls] == [(1, 3.0), (2, 3.0), (3, 3.0)]
            assert all(c["model"] == "tiny" and c["language"] == "en" for c in calls)

            rows = rt.run_sql(
                "SELECT file, clip_t0, clip_t1, t0, t1, text, unit_ref, input_unit_ref "
                "FROM transcripts WHERE file = 'hearing.wav' ORDER BY t0"
            )["rows"]
            assert len(rows) == 6
            # Verify file-absolute timestamps and boundary clamping per clip
            assert [(r["clip_t0"], r["clip_t1"], r["t0"], r["t1"]) for r in rows] == [
                (0.0, 3.0, 0.25, 1.5),
                (0.0, 3.0, 2.5, 3.0),
                (3.0, 6.0, 3.25, 4.5),
                (3.0, 6.0, 5.5, 6.0),
                (6.0, 9.0, 6.25, 7.5),
                (6.0, 9.0, 8.5, 9.0),
            ]

            # Verify GET /api/search returns hits from all 3 clips with file-absolute t0/t1 and valid unit_ref
            search_res = client.get("/api/search", params={"q": "alpha", "kind": "transcripts"})
            assert search_res.status_code == 200
            hits = sorted(search_res.json()["hits"], key=lambda h: h["t0"])
            assert len(hits) == 3
            assert [h["file"] for h in hits] == ["hearing.wav"] * 3
            assert [(h["t0"], h["t1"]) for h in hits] == [(0.25, 1.5), (3.25, 4.5), (6.25, 7.5)]
            assert all(isinstance(h.get("unit_ref"), str) and h["unit_ref"].startswith("transcripts:") for h in hits)
            # Citations point back to the file unit with file-absolute time ranges
            for h, expected_t0 in zip(hits, (0.25, 3.25, 6.25), strict=True):
                assert h["cite"][0]["file"] == "hearing.wav"
                assert h["cite"][0]["location"]["t0"] == expected_t0

    # Reopen the same project and rerun: must reuse all 3 clips with 0 extra ASR calls and 6 total rows
    with ShellRuntime(tmp_path / "proj") as rt2:
        again = rt2.run_action("transcribe", {"files": ["hearing.wav"], "engine": "chunk_test_asr", "model": "tiny", "language": "en"})
        assert again["result"]["rows"] == 6
        assert rt2.run_sql("SELECT COUNT(*) AS n FROM transcripts")["rows"][0]["n"] == 6
        assert len(_read_calls(log_path)) == 3

    # Also verify 10s file cut at CLIP_SECONDS=4.0 in a separate project -> 3 non-overlapping clips (0..4, 4..8, 8..10)
    with ShellRuntime(tmp_path / "proj10") as rt10:
        _set_clip_seconds(rt10, 4.0)
        rt10.upload_files([wav10])
        res10 = rt10.run_action("transcribe", {"files": ["ten_sec.wav"], "engine": "chunk_test_asr"})
        assert res10["result"]["rows"] == 6
        rows10 = rt10.run_sql(
            "SELECT clip_t0, clip_t1, t0, t1 FROM transcripts WHERE file = 'ten_sec.wav' ORDER BY t0"
        )["rows"]
        assert [(r["clip_t0"], r["clip_t1"], r["t0"], r["t1"]) for r in rows10] == [
            (0.0, 4.0, 0.25, 1.5),
            (0.0, 4.0, 3.5, 4.0),
            (4.0, 8.0, 4.25, 5.5),
            (4.0, 8.0, 7.5, 8.0),
            (8.0, 10.0, 8.25, 9.5),
            (8.0, 10.0, 9.5, 10.0),
        ]


def test_chunked_transcribe_stop_and_resume_reuses_committed_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "calls.jsonl"
    pause_flag = tmp_path / "pause_clip2"
    clip2_started = tmp_path / "clip2_started"
    pause_flag.write_text("1", encoding="utf-8")

    _install_chunk_transcriber(
        monkeypatch,
        tmp_path,
        log_path=log_path,
        pause_flag=pause_flag,
        clip2_started=clip2_started,
    )
    wav9 = _make_banded_wav(tmp_path / "interview.wav", [(3.0, 3000), (3.0, 9000), (3.0, 15000)])

    with ShellRuntime(tmp_path / "proj") as rt:
        _set_clip_seconds(rt, 3.0)
        rt.upload_files([wav9])
        captured_events: list[tuple[str, dict[str, Any]]] = []
        orig_publish = rt.events.publish

        def _record_publish(event: str, data: dict[str, Any]) -> None:
            captured_events.append((event, dict(data)))
            orig_publish(event, data)

        monkeypatch.setattr(rt.events, "publish", _record_publish)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                rt.run_action,
                "transcribe",
                {"engine": "chunk_test_asr"},
            )
            deadline = time.monotonic() + 15.0
            while not clip2_started.exists() and time.monotonic() < deadline:
                time.sleep(0.03)
            assert clip2_started.exists(), "clip 2 never started before timeout"

            running = [j for j in rt.jobs.list_jobs() if j["status"] == "running"]
            assert len(running) == 1
            job_id = running[0]["id"]
            assert rt.jobs.stop_job(job_id) is True

            with pytest.raises(ActionStoppedError):
                fut.result(timeout=15.0)

        # Clip 1 was flushed on Stop -> data_changed fired and clip 1 rows are committed
        assert any(
            ev == "data_changed" and payload.get("stopped") is True
            for ev, payload in captured_events
        )
        committed_before_resume = rt.run_sql(
            "SELECT clip_t0, clip_t1, t0, t1, text FROM transcripts ORDER BY t0"
        )["rows"]
        assert [(r["clip_t0"], r["clip_t1"], r["t0"], r["t1"]) for r in committed_before_resume] == [
            (0.0, 3.0, 0.25, 1.5),
            (0.0, 3.0, 2.5, 3.0),
        ]

        calls_before_resume = _read_calls(log_path)
        assert [c["band"] for c in calls_before_resume] == [1, 2]

        # Remove pause flag and resume: clip 1 must be reused (NOT re-transcribed!)
        pause_flag.unlink()
        resumed = rt.run_action("transcribe", {"engine": "chunk_test_asr"})
        assert resumed["result"]["rows"] == 6

        calls_after_resume = _read_calls(log_path)[len(calls_before_resume) :]
        assert [c["band"] for c in calls_after_resume] == [2, 3]

        all_rows = rt.run_sql("SELECT clip_t0, clip_t1, t0, t1 FROM transcripts ORDER BY t0")["rows"]
        assert [(r["clip_t0"], r["clip_t1"], r["t0"], r["t1"]) for r in all_rows] == [
            (0.0, 3.0, 0.25, 1.5),
            (0.0, 3.0, 2.5, 3.0),
            (3.0, 6.0, 3.25, 4.5),
            (3.0, 6.0, 5.5, 6.0),
            (6.0, 9.0, 6.25, 7.5),
            (6.0, 9.0, 8.5, 9.0),
        ]


def test_chunked_transcribe_short_file_default_300s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "calls.jsonl"
    _install_chunk_transcriber(monkeypatch, tmp_path, log_path=log_path)
    short_wav = _make_banded_wav(tmp_path / "short.wav", [(1.5, 3000)])

    with ShellRuntime(tmp_path / "proj_default") as rt, ShellServer(rt) as srv:
        rt.upload_files([short_wav])
        with httpx.Client(base_url=srv.url, timeout=20.0) as client:
            ok = client.post(
                "/api/actions/transcribe",
                json={"params": {"engine": "chunk_test_asr"}},
            )
            assert ok.status_code == 200
            assert ok.json()["result"]["rows"] == 2
            rows = rt.run_sql("SELECT clip_step, clip_t0, clip_t1, t0, t1 FROM transcripts ORDER BY t0")["rows"]
            assert [(r["clip_step"], r["clip_t0"], r["clip_t1"], r["t0"], r["t1"]) for r in rows] == [
                (300.0, 0.0, 1.5, 0.25, 1.5),
                (300.0, 0.0, 1.5, 1.0, 1.5),
            ]
            assert len(_read_calls(log_path)) == 1


def test_transcribe_default_engine_forwards_model_and_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify default faster-whisper path forwards optional model/language kwargs to laceleaf_tools."""
    import laceleaf_tools

    from marquis.actions.assets import transcribe as transcribe_mod

    monkeypatch.delenv("MARQUIS_TRANSCRIBE_MODEL", raising=False)
    captured: dict[str, Any] = {}

    def _fake_transcribe_audio(**kwargs: Any) -> Any:
        captured["tool_kwargs"] = kwargs
        return "FAKE_TOOL"

    monkeypatch.setattr(laceleaf_tools, "transcribe_audio", _fake_transcribe_audio)

    class _FakeRel:
        def __init__(self, count: int = 1, clipped: float | None = None) -> None:
            self._count = count
            self.clipped = clipped
            self.summary = types.SimpleNamespace(failed=0, processed=1, reused=0, failures=[])

        def filter(self, *_a: Any, **_kw: Any) -> _FakeRel:
            return self

        def clips(self, *, seconds: float) -> _FakeRel:
            captured["clip_seconds"] = seconds
            return _FakeRel(count=self._count, clipped=seconds)

        def count(self) -> int:
            return self._count

        def for_inputs(self, over: Any) -> _FakeRel:
            captured["for_inputs_over"] = over
            return _FakeRel(count=3)

    class _FakeBucket:
        def names(self) -> dict[str, str]:
            return {"files": "files"}

        def __getitem__(self, name: str) -> _FakeRel:
            assert name == "files"
            return _FakeRel(count=1)

        def run(self, tool: Any, **kwargs: Any) -> _FakeRel:
            captured["run_tool"] = tool
            captured["run_kwargs"] = kwargs
            return _FakeRel(count=3)

    out = transcribe_mod.run(_FakeBucket(), {"model": "tiny", "language": "es"})
    assert captured["tool_kwargs"] == {"model": "tiny", "language": "es"}
    assert captured["clip_seconds"] == 300.0
    assert captured["run_kwargs"]["over"].clipped == 300.0
    assert captured["run_kwargs"]["reuse"] is True
    assert out == {"table": "transcripts", "rows": 3, "engine": "faster-whisper"}
