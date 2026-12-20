"""Shared helpers for real-Chromium tests: the Playwright runner and small media fixtures."""
from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from fixtures_corpus import _build_pdf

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


def _install_child_sitecustomize(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: str) -> Path:
    stub_dir = tmp_path / "_sitecustomize_stub"
    stub_dir.mkdir(parents=True, exist_ok=True)
    path = stub_dir / "sitecustomize.py"
    path.write_text(code, encoding="utf-8")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}{os.pathsep}{existing}" if existing else str(stub_dir))
    return path


def _make_wav(dest: Path, *, duration_s: float = 1.5, freq_hz: float = 440.0) -> Path:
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


def _make_mp4(dest: Path, *, duration_s: int = 6) -> Path:
    assert Path(FFMPEG_BIN).exists(), "ffmpeg binary required for mp4 test"
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration_s}:size=320x240:rate=15",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_s}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(dest),
        ],
        check=True,
    )
    return dest


def _make_multipage_pdf(dest: Path, n_pages: int = 15) -> Path:
    pages = [
        {
            "width": 612,
            "height": 792,
            "text_ops": [
                (60, 730, 14, "F2", f"Long Municipal Audit Report - Page {p}", (0.1, 0.1, 0.1)),
                (60, 690, 11, "F1", f"Section {p}: asphalt resurfacing audit note for page {p}.", (0.1, 0.1, 0.1)),
            ],
        }
        for p in range(1, n_pages + 1)
    ]
    dest.write_bytes(_build_pdf(pages))
    return dest


def _run_pw(script: str, cfg: dict[str, Any], *, timeout: float = 120.0) -> dict[str, Any]:
    node_bin = os.environ.get("NODE_BIN") or NODE_BIN
    pw_core_dir = os.environ.get("PW_CORE_DIR") or PW_CORE_DIR
    chromium_bin = os.environ.get("PW_CHROMIUM_BIN") or CHROMIUM_BIN
    assert Path(node_bin).exists() and Path(pw_core_dir).exists() and Path(chromium_bin).exists(), (
        "Playwright/Chromium binaries must be present"
    )
    env = {
        **os.environ,
        "PW_CORE_DIR": pw_core_dir,
        "PW_CHROMIUM_BIN": chromium_bin,
        "PW_CFG": json.dumps(cfg),
    }
    proc = subprocess.run(
        [node_bin, "-e", script],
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
# 1. Codex #15923 killer test + Codex #15932 ctx.state rollback isolation
# ---------------------------------------------------------------------------
