"""Tests for Phase 1 Lane A: extract multi/input_mode/types, find mixed-media filter, frames action, and ephemeral chat attachments."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import laceleaf
import laceleaf_tools
from PIL import Image, ImageDraw
from laceleaf.errors import LaceleafError

from fixtures_corpus import _build_pdf
from marquis.actions import BUILTINS, derived_layer
from marquis.actions.assets import extract_fields as extract_action
from marquis.actions.assets import find as find_action
from marquis.actions.assets import sample_frames as frames_action
from marquis.bucket_ops import BucketOps
from marquis.jobs import _action_meta


def _make_striped_image(path: Path, *, horizontal: bool, color: tuple[int, int, int]) -> Path:
    img = Image.new("RGB", (128, 128), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for i in range(0, 128, 16):
        if horizontal:
            draw.rectangle([0, i, 128, i + 7], fill=color)
        else:
            draw.rectangle([i, 0, i + 7, 128], fill=color)
    img.save(path, format="PNG")
    return path


def _make_tiny_mp4(path: Path, *, seconds: int = 3, fps: int = 4) -> Path:
    import av

    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = 128
        stream.height = 128
        stream.pix_fmt = "yuv420p"
        for idx in range(seconds * fps):
            arr = np.full((128, 128, 3), 240, dtype=np.uint8)
            # Draw distinct vertical vs horizontal pattern by second
            if idx < fps:
                arr[::16, :, :] = 20
                arr[1::16, :, :] = 20
                arr[2::16, :, :] = 20
                arr[3::16, :, :] = 20
            else:
                arr[:, ::16, :] = 30
                arr[:, 1::16, :] = 30
                arr[:, 2::16, :] = 30
                arr[:, 3::16, :] = 30
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()
    return path


def test_starter_actions_include_frames_and_parseable_meta(tmp_path: Path) -> None:
    assert "sample_frames" in BUILTINS
    for name in ("extract_fields", "find", "sample_frames", "detect_faces", "geocode", "enrich", "classify"):
        meta = _action_meta(name)
        assert meta["params"], f"{name}.py PARAMS failed ast.literal_eval"
    ext_names = {p["name"] for p in _action_meta("extract_fields")["params"]}
    assert {"multi", "input_mode", "table", "fields"} <= ext_names
    assert derived_layer("extract_fields", {"source_table": "t", "table": "out", "fields": ["a"], "multi": True}) is None


def test_extract_multi_and_typed_fields_str_float_int_list(tmp_path: Path) -> None:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    pdf = tmp_path / "check-27.pdf"
    pdf.write_bytes(
        _build_pdf([
            {
                "text_ops": [
                    (10, 740, 12, "F1", "VENDOR: LEXISNEXIS CHECK 00562788", (0, 0, 0)),
                    (10, 710, 12, "F1", "INV 1001 Acct 1023374 $200.50", (0, 0, 0)),
                    (10, 680, 12, "F1", "INV 1002 Acct 1023375 $450.25", (0, 0, 0)),
                ]
            }
        ])
    )
    b.add_files("files", [pdf])
    laceleaf_tools.read_pages(b, ocr=None)

    def multi_extractor(_sys: str, _user: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "items": [
                {
                    "found": [
                        {"field": "vendor_name", "quote": "LEXISNEXIS", "value": "LEXISNEXIS", "page": 1},
                        {"field": "invoice_amount", "quote": "$200.50", "value": "200.5", "page": 1},
                        {"field": "invoice_num", "quote": "INV 1001", "value": "1001", "page": 1},
                        {"field": "tags", "quote": "Acct 1023374", "value": json.dumps(["risk", "data"]), "page": 1},
                    ]
                },
                {
                    "found": [
                        {"field": "vendor_name", "quote": "LEXISNEXIS", "value": "LEXISNEXIS", "page": 1},
                        {"field": "invoice_amount", "quote": "$450.25", "value": "450.25", "page": 1},
                        {"field": "invoice_num", "quote": "INV 1002", "value": "1002", "page": 1},
                        {"field": "tags", "quote": "Acct 1023375", "value": json.dumps(["lookup"]), "page": 1},
                    ]
                },
            ]
        }

    laceleaf_tools.register_extractor("test_p1a_multi", multi_extractor, version="1")
    try:
        res = extract_action.run(
            b,
            {
                "table": "check_invoices",
                "files": ["check-27.pdf"],
                "fields": {
                    "vendor_name": "str",
                    "invoice_amount": "float",
                    "invoice_num": "int",
                    "tags": "list[str]",
                },
                "multi": True,
                "input_mode": "text",
                "engine": "test_p1a_multi",
            },
        )
        assert res["rows"] == 2
        assert res["multi"] is True
        assert res["input_mode"] == "text"
        rows = b["check_invoices"].order("invoice_num").rows()
        assert len(rows) == 2
        assert rows[0]["vendor_name"] == "LEXISNEXIS"
        assert rows[0]["invoice_amount"] == pytest.approx(200.5)
        assert rows[0]["invoice_num"] == 1001
        assert rows[0]["tags"] == ["risk", "data"]
        assert rows[1]["invoice_amount"] == pytest.approx(450.25)
        assert rows[1]["tags"] == ["lookup"]
        assert len(rows[0]["cite"]) == 4

        # Visual input_mode="pdf" on a PDF file works and forwards mode cleanly.
        res_pdf = extract_action.run(
            b,
            {
                "table": "check_invoices_visual",
                "files": ["check-27.pdf"],
                "fields": {
                    "vendor_name": "str",
                    "invoice_amount": "float",
                    "invoice_num": "int",
                    "tags": "list[str]",
                },
                "multi": True,
                "input_mode": "pdf",
                "engine": "test_p1a_multi",
            },
        )
        assert res_pdf["rows"] == 2
        assert res_pdf["input_mode"] == "pdf"
    finally:
        laceleaf_tools.unregister_extractor("test_p1a_multi")

    # Invalid input_mode on tabular source_table is rejected cleanly.
    b.add_table("items", [{"name": "a"}])
    with pytest.raises(LaceleafError) as exc:
        extract_action.run(b, {"table": "out", "source_table": "items", "fields": ["x"], "input_mode": "pdf"})
    assert exc.value.code == "invalid_argument"


def test_find_skips_videos_in_mixed_media_and_frames_samples_pngs(tmp_path: Path) -> None:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    pdf = tmp_path / "memo.pdf"
    pdf.write_bytes(_build_pdf([{"text_ops": [(10, 710, 12, "F1", "March 2025 budget review.", (0, 0, 0))]}]))
    mp4 = _make_tiny_mp4(tmp_path / "clip.mp4", seconds=3, fps=4)
    b.add_files("files", [pdf, mp4])
    laceleaf_tools.read_pages(b, ocr=None)

    def mock_find(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"found": [{"quote": "March 2025", "before_context": "", "after_context": "budget review.", "page": 1, "bbox": []}]}

    laceleaf_tools.register_extractor("test_p1a_find", mock_find, version="1")
    try:
        # Omitting files= must skip clip.mp4 and succeed cleanly on memo.pdf with 0 failures!
        res = find_action.run(b, {"what": "March 2025", "engine": "test_p1a_find"})
        assert res["failed"] == 0
        assert res["rows"] == 1
        assert b[res["table"]].rows()[0]["file"] == "memo.pdf"

        # Explicitly asking for only a video returns a clean 0-row message rather than crashing.
        vid_res = find_action.run(b, {"what": "March 2025", "files": ["clip.mp4"], "engine": "test_p1a_find"})
        assert vid_res["rows"] == 0
        assert "transcripts" in (vid_res.get("message") or "")
    finally:
        laceleaf_tools.unregister_extractor("test_p1a_find")

    # Frames action extracts real decodable PNG frames with compact result (no giant frames list in agent history).
    fres = frames_action.run(b, {"every": 1})
    assert fres["rows"] >= 2
    assert "frames" not in fres
    assert fres["table"] == "frames"
    rows = b["frames"].order("t0").rows()
    assert len(rows) == fres["rows"]
    for row in rows:
        assert row["file"] == "clip.mp4"
        img_path = b.file_path(row["image"])
        assert img_path.is_file()
        with Image.open(img_path) as im:
            assert im.size == (128, 128)

    extra = frames_action.run(b, {"output_table": "more_frames", "whole": False, "start": 1, "every": 1})
    assert extra["rows"] == len(rows) - 1
    matches = BucketOps(b).find_similar_to_attachment(img_path, target="frames")
    assert matches["total_candidates"] == len(rows) + extra["rows"]


def test_one_off_chat_attachment_inspect_and_similarity_never_mutates_bucket(tmp_path: Path) -> None:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    img_horiz = _make_striped_image(tmp_path / "proj_horiz.png", horizontal=True, color=(20, 40, 120))
    img_vert = _make_striped_image(tmp_path / "proj_vert.png", horizontal=False, color=(120, 40, 20))
    pdf_doc = tmp_path / "invoice_sample.pdf"
    pdf_doc.write_bytes(
        _build_pdf([{"text_ops": [(10, 710, 12, "F1", "LexisNexis Risk Solutions invoice 987654 amount due", (0, 0, 0))]}])
    )
    b.add_files("files", [img_horiz, img_vert, pdf_doc])
    laceleaf_tools.read_pages(b, ocr=None)

    rev_before = b.revision
    files_before = sorted(r["file"] for r in b["files"].rows())
    ops = BucketOps(b)

    # Ephemeral image query (outside bucket) matches horizontal stripes #1.
    query_img = _make_striped_image(tmp_path / "ephemeral_query.png", horizontal=True, color=(30, 50, 130))
    info = ops.inspect_attachment(query_img)
    assert info["ok"] is True
    assert info["kind"] == "image"
    assert info["width"] == 128 and info["height"] == 128

    sim_img = ops.find_similar_to_attachment(query_img, limit=5)
    assert sim_img["ok"] is True
    for hit in sim_img["matches"]:
        assert hit["similarity_pct"] == pytest.approx(max(0, hit["score"]) * 100, abs=0.06)
    assert "visual" in sim_img["mode"]
    assert sim_img["matches"][0]["file"] == "proj_horiz.png"
    assert sim_img["matches"][0]["score"] > sim_img["matches"][-1]["score"]

    # Ephemeral PDF query inspects text and matches invoice_sample.pdf.
    query_pdf = tmp_path / "ephemeral_doc.pdf"
    query_pdf.write_bytes(
        _build_pdf([{"text_ops": [(10, 710, 12, "F1", "LexisNexis Risk Solutions billing statement", (0, 0, 0))]}])
    )
    pdf_info = ops.inspect_attachment(query_pdf)
    assert pdf_info["kind"] == "pdf"
    assert pdf_info["page_count"] == 1
    assert "LexisNexis" in pdf_info["text_preview"]
    short = ops.inspect_attachment(query_pdf, max_chars=12)
    assert short["pages_with_text"] == 1 and short["truncated"]
    assert short["text_preview"] == "[Page 1]\nLex"

    sim_pdf = ops.find_similar_to_attachment(query_pdf, limit=5)
    assert sim_pdf["ok"] is True
    assert any(m["file"] == "invoice_sample.pdf" for m in sim_pdf["matches"])

    # Strictly zero bucket mutations: attachment never enters files or bumps revision!
    assert b.revision == rev_before
    assert sorted(r["file"] for r in b["files"].rows()) == files_before


def test_visual_search_scopes_before_batching_over_150_images(tmp_path: Path) -> None:
    """#17438: scoped visual search must find img150.png out of 151 PNGs and scan all PDF pages."""
    b = laceleaf.open(tmp_path / "bucket", create=True)
    img_dir = tmp_path / "imgs"
    img_dir.mkdir()
    paths: list[Path] = []
    for i in range(151):
        p = img_dir / f"img{i:03d}.png"
        _make_striped_image(p, horizontal=(i == 150), color=(20 + (i % 40), 40, 120))
        paths.append(p)
    b.add_files("files", paths)

    ops = BucketOps(b)
    query = tmp_path / "query_last.png"
    _make_striped_image(query, horizontal=True, color=(20 + (150 % 40), 40, 120))

    # Scoped to the 151st image alone: scans only 1 candidate and returns 100% match.
    scoped = ops.find_similar_to_attachment(query, files=["img150.png"], limit=5)
    assert scoped["scanned_candidates"] == 1
    assert scoped["total_candidates"] == 1
    assert scoped["coverage_complete"] is True
    assert len(scoped["matches"]) == 1
    assert scoped["matches"][0]["file"] == "img150.png"
    assert scoped["matches"][0]["similarity_pct"] == pytest.approx(100.0)

    # Unscoped across all 151 images: scans all 151 and ranks img150.png #1.
    unscoped = ops.find_similar_to_attachment(query, limit=3)
    assert unscoped["scanned_candidates"] == 151
    assert unscoped["coverage_complete"] is True
    assert unscoped["matches"][0]["file"] == "img150.png"
