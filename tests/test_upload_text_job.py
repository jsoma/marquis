"""Upload stores files; reading their text layer is a separate, stoppable job (#16007)."""
from __future__ import annotations

import csv
import time
from pathlib import Path

import httpx
from fixtures_corpus import _build_pdf, _write_scanned_pdf, wait_for_text_reading
from marquis.server import ShellRuntime, ShellServer


def _text_pdf(path: Path, pages: int, word: str = "Harbor") -> Path:
    path.write_bytes(_build_pdf([
        {"width": 612, "height": 792, "text_ops": [(60, 720, 12, "F1", f"{word} ledger entry on page {i}", (0, 0, 0))]}
        for i in range(1, pages + 1)
    ]))
    return path


def _count(rt: ShellRuntime, sql: str) -> int:
    return int(rt.run_sql(sql)["rows"][0]["n"])


def test_upload_reads_text_in_a_job_and_leaves_scans_for_reread(tmp_path: Path) -> None:
    text = _text_pdf(tmp_path / "ledger.pdf", 3)
    scan = tmp_path / "scan.pdf"
    _write_scanned_pdf(scan, "INVOICE", ["Vendor: Northstar", "Amount: 42,500"])
    with ShellRuntime(tmp_path / "proj") as rt:
        res = rt.upload_files([text, scan])
        assert res["documents"] == 2 and res["text_reading"] == "started"
        wait_for_text_reading(rt)
        assert [j["action"] for j in rt.jobs.list_jobs()] == ["read_text"]
        assert rt.jobs.list_jobs()[0]["status"] == "done"
        assert _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'ledger.pdf'") == 3
        assert _count(rt, "SELECT count(*) n FROM page_text_pending WHERE file = 'scan.pdf'") >= 1
        assert "page_text_ocr" not in rt.bucket.names() or _count(rt, "SELECT count(*) n FROM page_text_ocr") == 0


def test_csv_only_drop_starts_no_reader(tmp_path: Path) -> None:
    rows = tmp_path / "contracts.csv"
    with rows.open("w", newline="") as fh:
        csv.writer(fh).writerows([["vendor", "amount"], ["Acme", "10"]])
    with ShellRuntime(tmp_path / "proj") as rt:
        res = rt.upload_files([rows])
        assert res["documents"] == 0 and res["text_reading"] is None
        assert rt.jobs.list_jobs() == []


def test_drop_during_a_run_queues_one_more_pass(tmp_path: Path) -> None:
    first = _text_pdf(tmp_path / "first.pdf", 40)
    second = _text_pdf(tmp_path / "second.pdf", 2, word="Bridge")
    with ShellRuntime(tmp_path / "proj") as rt:
        assert rt.upload_files([first])["text_reading"] == "started"
        assert rt.upload_files([second])["text_reading"] in {"queued", "started"}
        wait_for_text_reading(rt)
        assert _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'first.pdf'") == 40
        assert _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'second.pdf'") == 2


def test_stopped_reading_finishes_when_the_same_pdf_is_dropped_again(tmp_path: Path) -> None:
    big = _text_pdf(tmp_path / "big.pdf", 80)
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([big])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(j["status"] == "running" for j in rt.jobs.list_jobs()):
            time.sleep(0.01)
        running = [j for j in rt.jobs.list_jobs() if j["status"] == "running"]
        if running:
            rt.jobs.stop_job(running[0]["id"])
        wait_for_text_reading(rt)
        res = rt.upload_files([big])  # unchanged file: laceleaf reuses finished pages and reads the rest
        assert res["text_reading"] == "started"
        wait_for_text_reading(rt)
        assert _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'big.pdf'") == 80


def test_view_queries_answer_while_text_is_being_read(tmp_path: Path) -> None:
    big = _text_pdf(tmp_path / "big.pdf", 150)
    with ShellRuntime(tmp_path / "proj") as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=30.0) as c:
        t0 = time.monotonic()
        assert c.post("/api/upload", files=[("files", ("big.pdf", big.read_bytes(), "application/pdf"))]).status_code == 200
        upload_s = time.monotonic() - t0
        worst, during = 0.0, 0
        while any(j["status"] == "running" for j in rt.jobs.list_jobs()) or rt._reader_state != "idle":
            q0 = time.monotonic()
            assert c.post("/api/sql", json={"sql": "SELECT 1 AS n"}).status_code == 200
            worst = max(worst, time.monotonic() - q0)
            during += 1
            time.sleep(0.02)
        wait_for_text_reading(rt)
        assert _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'big.pdf'") == 150
        # Reading 150 pages takes ~2 s here; the upload request returns without waiting for it.
        assert upload_s < 1.5
        assert during >= 1 and worst < 1.0


def _wait_running_reader(rt: ShellRuntime) -> str:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        running = [j for j in rt.jobs.list_jobs() if j["status"] == "running" and j["action"] == "read_text"]
        if running:
            return running[0]["id"]
        time.sleep(0.01)
    raise AssertionError("read_text never started")


def test_stop_cancels_a_queued_pass_but_a_later_drop_reads_again(tmp_path: Path) -> None:
    first = _text_pdf(tmp_path / "first.pdf", 60)
    second = _text_pdf(tmp_path / "second.pdf", 2, word="Bridge")
    third = _text_pdf(tmp_path / "third.pdf", 2, word="Tunnel")
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upload_files([first])
        job_id = _wait_running_reader(rt)
        assert rt.upload_files([second])["text_reading"] == "queued"
        assert rt.jobs.stop_job(job_id) is True
        wait_for_text_reading(rt)
        assert [j["status"] for j in rt.jobs.list_jobs()] == ["stopped"]
        assert "page_text" not in rt.bucket.names() or _count(rt, "SELECT count(*) n FROM page_text WHERE file = 'second.pdf'") == 0

        # A drop after the Stop starts reading again, and that pass picks up everything unread.
        assert rt.upload_files([third])["text_reading"] == "started"
        wait_for_text_reading(rt)
        assert _count(rt, "SELECT count(DISTINCT file) n FROM page_text") == 3


def test_closing_with_a_queued_pass_starts_no_new_reader(tmp_path: Path) -> None:
    first = _text_pdf(tmp_path / "first.pdf", 60)
    second = _text_pdf(tmp_path / "second.pdf", 2, word="Bridge")
    rt = ShellRuntime(tmp_path / "proj")
    rt.upload_files([first])
    _wait_running_reader(rt)
    assert rt.upload_files([second])["text_reading"] == "queued"
    rt.close()
    assert [j["status"] for j in rt.jobs.list_jobs()] == ["stopped"]
    assert rt._reader_state == "closed"
    time.sleep(0.5)
    assert [j["status"] for j in rt.jobs.list_jobs()] == ["stopped"]
