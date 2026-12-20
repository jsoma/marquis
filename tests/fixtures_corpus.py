"""Deterministic generator for the 15-file messy municipal contracts PDF corpus.

Uses only pure-Python PDF 1.4 streams and Pillow (no external binaries).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class CorpusFileSpec:
    filename: str
    category: str
    description: str


CORPUS_MANIFEST: tuple[CorpusFileSpec, ...] = (
    CorpusFileSpec("contract_01_oak_st_paving.pdf", "native_contract", "Clean municipal asphalt paving contract ($142,500.00)"),
    CorpusFileSpec("contract_02_river_rd_amendment.pdf", "native_amendment", "Amendment #1 for River Road asphalt and curbing ($64,200.00)"),
    CorpusFileSpec("contract_03_elm_ave_curbing.pdf", "native_contract", "Concrete curbing and drainage contract ($95,000.00)"),
    CorpusFileSpec("contract_04_maple_st_amendment.pdf", "native_amendment", "Amendment #2 adding asphalt resurfacing on Maple St ($51,750.00)"),
    CorpusFileSpec("contract_05_cedar_bridge_repair.pdf", "native_contract", "Structural bridge deck sealing contract ($210,000.00)"),
    CorpusFileSpec("contract_06_pine_park_lighting.pdf", "native_contract", "LED streetlamp installation contract ($78,300.00)"),
    CorpusFileSpec("contract_07_blank_transmittal.pdf", "native_empty", "Transmittal cover memo with no vendor or dollar amount"),
    CorpusFileSpec("invoice_08_subtotal_trap.pdf", "subtotal_trap", "Invoice with Subtotal: $38,200.00 directly above Grand Total: $41,850.00"),
    CorpusFileSpec("scan_09_harbor_asphalt.pdf", "scanned", "Image-only scanned contract for Harbor Asphalt LLC ($88,400.00)"),
    CorpusFileSpec("scan_10_curbing_amendment.pdf", "scanned", "Image-only scanned amendment for Northside Curbing ($29,600.00)"),
    CorpusFileSpec("corrupt_11_damaged_upload.pdf", "corrupt", "Malformed PDF bytes that must fail cleanly without crashing ingest"),
    CorpusFileSpec("screenshot_12_portal_budget.pdf", "screenshot", "Landscape screenshot-like procurement portal page"),
    CorpusFileSpec("cover_13_dpw_q1_packet.pdf", "similar_cover", "DPW Q1 paving bid packet with municipal cover template"),
    CorpusFileSpec("cover_14_dpw_q2_packet.pdf", "similar_cover", "DPW Q2 paving bid packet with matching municipal cover template"),
    CorpusFileSpec("cover_15_dpw_q3_packet.pdf", "similar_cover", "DPW Q3 paving bid packet with matching municipal cover template"),
)


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_pdf(pages: list[dict[str, Any]]) -> bytes:
    """Build a valid PDF 1.4 document with Helvetica/Helvetica-Bold text and vector shapes.

    Each page dict supports:
      - width: float (default 612)
      - height: float (default 792)
      - rects: list of (x, y, w, h, (r, g, b)) in PDF points (origin bottom-left)
      - text_ops: list of (x, y, size, font_key, text, (r, g, b)) where font_key is 'F1' or 'F2'
    """
    objects: list[bytes] = []
    # Reserve obj 1 = Catalog, obj 2 = Pages, obj 3 = Helvetica, obj 4 = Helvetica-Bold
    objects.append(b"")  # placeholder 1
    objects.append(b"")  # placeholder 2
    objects.append(b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n")
    objects.append(b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj\n")

    page_obj_nums: list[int] = []
    for page in pages:
        width = float(page.get("width", 612))
        height = float(page.get("height", 792))
        parts: list[str] = []

        for rx, ry, rw, rh, rgb in page.get("rects", ()):
            r, g, b = rgb
            parts.append(f"{r:.3f} {g:.3f} {b:.3f} rg {rx:.1f} {ry:.1f} {rw:.1f} {rh:.1f} re f")

        for tx, ty, size, font_key, text, rgb in page.get("text_ops", ()):
            r, g, b = rgb
            esc = _pdf_escape(text)
            parts.append(f"BT {r:.3f} {g:.3f} {b:.3f} rg /{font_key} {size} Tf {tx:.1f} {ty:.1f} Td ({esc}) Tj ET")

        stream_bytes = "\n".join(parts).encode("latin-1", errors="replace")
        content_num = len(objects) + 1
        objects.append(
            f"{content_num} 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("latin-1")
            + stream_bytes
            + b"\nendstream endobj\n"
        )
        page_num = len(objects) + 1
        page_obj_nums.append(page_num)
        objects.append(
            (
                f"{page_num} 0 obj << /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {width:.1f} {height:.1f}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                f"/Contents {content_num} 0 R >> endobj\n"
            ).encode("latin-1")
        )

    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects[0] = b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    objects[1] = f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {len(page_obj_nums)} >> endobj\n".encode("latin-1")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return bytes(out)


def _write_text_document(
    path: Path,
    title: str,
    lines: list[str],
    *,
    subtitle: str | None = None,
    page2_lines: list[str] | None = None,
) -> None:
    text_ops: list[tuple[float, float, int, str, str, tuple[float, float, float]]] = [
        (60, 730, 16, "F2", title, (0.08, 0.12, 0.22)),
    ]
    y = 706.0
    if subtitle:
        text_ops.append((60, y, 11, "F1", subtitle, (0.30, 0.35, 0.42)))
        y -= 26.0
    else:
        y -= 10.0

    for line in lines:
        if not line:
            y -= 14.0
            continue
        is_heading = line.endswith(":") and len(line) < 42
        text_ops.append((60, y, 11, "F2" if is_heading else "F1", line, (0.10, 0.10, 0.12)))
        y -= 20.0

    pages: list[dict[str, Any]] = [{"width": 612, "height": 792, "rects": [(60, 720, 492, 1.5, (0.75, 0.78, 0.82))], "text_ops": text_ops}]
    if page2_lines:
        p2_ops: list[tuple[float, float, int, str, str, tuple[float, float, float]]] = [
            (60, 730, 13, "F2", f"{title} - Continued", (0.15, 0.18, 0.25)),
        ]
        y2 = 695.0
        for line in page2_lines:
            p2_ops.append((60, y2, 11, "F1", line, (0.10, 0.10, 0.12)))
            y2 -= 20.0
        pages.append({"width": 612, "height": 792, "rects": [], "text_ops": p2_ops})
    path.write_bytes(_build_pdf(pages))


def _write_scanned_pdf(path: Path, header: str, lines: list[str]) -> None:
    """Create a rasterized image-only PDF with zero embedded text layer."""
    img = Image.new("RGB", (1200, 1600), (249, 248, 244))
    draw = ImageDraw.Draw(img)
    # Subtle scanned border box
    draw.rectangle([48, 48, 1152, 1552], outline=(180, 180, 175), width=3)
    draw.rectangle([80, 90, 1120, 175], fill=(232, 234, 238))
    draw.text((100, 112), header, fill=(20, 20, 25), font_size=38)
    y = 240
    for line in lines:
        draw.text((100, y), line, fill=(25, 25, 30), font_size=32)
        y += 68
    # Stamp mark at bottom
    draw.rectangle([820, 1360, 1080, 1450], outline=(150, 50, 50), width=4)
    draw.text((848, 1388), "RECEIVED", fill=(150, 50, 50), font_size=34)
    img.save(path, "PDF", resolution=150.0)


def _write_screenshot_pdf(path: Path) -> None:
    """Create a landscape screenshot-like procurement portal PDF page."""
    # Landscape 792x612 with dark browser toolbar, sidebar, and KPI cards
    rects = [
        (0, 560, 792, 52, (0.13, 0.16, 0.22)),       # browser chrome bar
        (24, 578, 14, 14, (0.88, 0.32, 0.30)),       # window buttons
        (46, 578, 14, 14, (0.94, 0.72, 0.24)),
        (68, 578, 14, 14, (0.28, 0.76, 0.40)),
        (110, 572, 460, 26, (0.22, 0.26, 0.34)),     # URL bar
        (0, 0, 180, 560, (0.94, 0.95, 0.97)),        # left nav sidebar
        (205, 420, 175, 110, (0.92, 0.96, 1.00)),    # KPI card 1
        (400, 420, 175, 110, (0.92, 0.99, 0.94)),    # KPI card 2
        (595, 420, 175, 110, (1.00, 0.96, 0.90)),    # KPI card 3
        (205, 60, 565, 330, (0.98, 0.98, 0.99)),     # main table panel
        (205, 355, 565, 35, (0.18, 0.24, 0.35)),     # table header row
    ]
    text_ops = [
        (124, 581, 10, "F1", "https://procurement.oakridge.gov/fy2025/contracts-dashboard", (0.85, 0.88, 0.93)),
        (22, 520, 12, "F2", "City Portal", (0.12, 0.16, 0.24)),
        (22, 490, 10, "F1", "Overview", (0.25, 0.30, 0.38)),
        (22, 468, 10, "F1", "Active Contracts", (0.10, 0.32, 0.65)),
        (22, 446, 10, "F1", "Vendor Payments", (0.25, 0.30, 0.38)),
        (220, 502, 10, "F1", "TOTAL OBLIGATED", (0.25, 0.35, 0.48)),
        (220, 465, 18, "F2", "$1,248,900.00", (0.08, 0.16, 0.32)),
        (415, 502, 10, "F1", "PAVING PROJECTS", (0.20, 0.42, 0.28)),
        (415, 465, 18, "F2", "14 Active", (0.08, 0.30, 0.16)),
        (610, 502, 10, "F1", "OPEN AMENDMENTS", (0.48, 0.32, 0.12)),
        (610, 465, 18, "F2", "3 Pending", (0.55, 0.28, 0.06)),
        (220, 368, 11, "F2", "Portal Screenshot: FY2025 Public Works Budget Dashboard", (0.98, 0.98, 0.99)),
        (220, 322, 10, "F1", "Vendor: Ridgeway Paving Corp | Category: Street Resurfacing | Budget: $142,500.00", (0.14, 0.16, 0.20)),
        (220, 294, 10, "F1", "Vendor: Harbor Asphalt LLC | Category: Waterfront Repaving | Budget: $88,400.00", (0.14, 0.16, 0.20)),
        (220, 266, 10, "F1", "Vendor: Valley Curbing Inc | Category: Curbing & Drainage | Budget: $95,000.00", (0.14, 0.16, 0.20)),
    ]
    path.write_bytes(_build_pdf([{"width": 792, "height": 612, "rects": rects, "text_ops": text_ops}]))


def _write_municipal_cover_pdf(
    path: Path,
    *,
    quarter: str,
    contract_no: str,
    vendor: str,
    date_str: str,
    amount_str: str,
    scope_line: str,
) -> None:
    """Create a cover-page PDF sharing a strong municipal bid packet visual template."""
    # Distinct, high-contrast template geometry so perceptual hashing cleanly clusters all 3 covers
    rects = [
        (0, 620, 612, 172, (0.07, 0.15, 0.32)),      # tall navy top header banner
        (0, 608, 612, 12, (0.82, 0.64, 0.18)),       # gold divider bar
        (0, 0, 56, 608, (0.12, 0.22, 0.40)),         # solid left margin stripe
        (92, 460, 460, 110, (0.93, 0.95, 0.98)),     # central title card
        (92, 460, 10, 110, (0.82, 0.64, 0.18)),      # gold left accent on card
        (92, 140, 215, 120, (0.14, 0.18, 0.26)),     # dark left seal/metadata box
        (337, 140, 215, 120, (0.90, 0.92, 0.95)),    # light right approval box
        (56, 0, 556, 72, (0.07, 0.15, 0.32)),        # navy bottom footer band
    ]
    text_ops = [
        (82, 728, 22, "F2", "CITY OF OAKRIDGE", (1.0, 1.0, 1.0)),
        (82, 694, 14, "F1", "DEPARTMENT OF PUBLIC WORKS - BID PACKET COVER", (0.88, 0.91, 0.96)),
        (82, 654, 12, "F2", f"FISCAL YEAR 2025 - {quarter} MUNICIPAL INFRASTRUCTURE", (0.95, 0.82, 0.42)),
        (118, 534, 16, "F2", f"Packet Reference: {contract_no}", (0.07, 0.15, 0.32)),
        (118, 504, 12, "F1", f"Vendor: {vendor}", (0.14, 0.18, 0.24)),
        (118, 480, 12, "F1", f"Total Amount: {amount_str}", (0.14, 0.18, 0.24)),
        (92, 396, 12, "F2", "Scope Summary:", (0.10, 0.14, 0.22)),
        (92, 370, 11, "F1", scope_line, (0.16, 0.18, 0.22)),
        (92, 344, 11, "F1", f"Date: {date_str}", (0.16, 0.18, 0.22)),
        (108, 224, 12, "F2", "OFFICIAL SEAL", (0.95, 0.82, 0.42)),
        (108, 198, 10, "F1", "PROCUREMENT OFFICE", (0.90, 0.93, 0.98)),
        (108, 174, 10, "F1", f"FILING: {quarter}-2025", (0.90, 0.93, 0.98)),
        (354, 224, 11, "F2", "APPROVAL ROUTING", (0.10, 0.14, 0.22)),
        (354, 196, 10, "F1", "Engineering Review: Signed", (0.20, 0.24, 0.30)),
        (354, 172, 10, "F1", "Finance Sign-Off: Pending", (0.20, 0.24, 0.30)),
        (82, 32, 10, "F1", "Oakridge Municipal Building - 400 Civic Center Plaza - Public Record", (0.88, 0.91, 0.96)),
    ]
    path.write_bytes(_build_pdf([{"width": 612, "height": 792, "rects": rects, "text_ops": text_ops}]))


def generate_single_contract_pdf(dest_path: str | Path) -> Path:
    """Generate a single clean municipal contract PDF with exact amount $142,500.00."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_text_document(
        target,
        "CITY OF OAKRIDGE - MUNICIPAL PAVING CONTRACT",
        [
            "Contract Number: PW-2025-101",
            "Vendor: Ridgeway Paving Corp",
            "Date: 2025-02-14",
            "Document Type: Original Contract",
            "Scope: Mill and overlay 1.8 miles of Oak Street using hot-mix asphalt and granite curbing.",
            "",
            "Financial Terms:",
            "Base Asphalt Surfacing: $118,000.00",
            "Granite Curbing & Aprons: $24,500.00",
            "Total Amount: $142,500.00",
            "",
            "Approved by Public Works Director on February 14, 2025.",
        ],
        subtitle="Department of Public Works | Street Resurfacing Division",
    )
    return target


def generate_messy_corpus(dest_dir: str | Path) -> list[Path]:
    """Deterministically generate the 15-file messy municipal contracts corpus in `dest_dir`."""
    root = Path(dest_dir)
    root.mkdir(parents=True, exist_ok=True)

    paths: list[Path] = []

    # 1. Clean native contract ($142,500.00)
    p1 = generate_single_contract_pdf(root / "contract_01_oak_st_paving.pdf")
    paths.append(p1)

    # 2. Native amendment mentioning asphalt + curbing
    p2 = root / "contract_02_river_rd_amendment.pdf"
    _write_text_document(
        p2,
        "CONTRACT AMENDMENT NO. 1 - RIVER ROAD CORRIDOR",
        [
            "Contract Number: PW-2025-102-A1",
            "Vendor: Ridgeway Paving Corp",
            "Date: 2025-03-19",
            "Document Type: Amendment",
            "Scope: Change order adding 420 tons of high-density asphalt paving and ADA curb ramps along River Road.",
            "Total Amount: $64,200.00",
            "Justification: Winter freeze-thaw damage discovered during sub-base inspection.",
        ],
        subtitle="Amendment to Master Street Paving Agreement",
    )
    paths.append(p2)

    # 3. Clean native curbing contract (no asphalt)
    p3 = root / "contract_03_elm_ave_curbing.pdf"
    _write_text_document(
        p3,
        "CITY OF OAKRIDGE - CURBING AND DRAINAGE CONTRACT",
        [
            "Contract Number: PW-2025-103",
            "Vendor: Valley Curbing Inc",
            "Date: 2025-01-28",
            "Document Type: Original Contract",
            "Scope: Replace 1,400 linear feet of concrete curbing and storm catch basins on Elm Avenue.",
            "Total Amount: $95,000.00",
        ],
        subtitle="Department of Public Works | Stormwater Division",
    )
    paths.append(p3)

    # 4. Native amendment mentioning asphalt
    p4 = root / "contract_04_maple_st_amendment.pdf"
    _write_text_document(
        p4,
        "CONTRACT AMENDMENT NO. 2 - MAPLE STREET RESURFACING",
        [
            "Contract Number: PW-2025-104-A2",
            "Vendor: Apex Civil Contractors",
            "Date: 2025-04-08",
            "Document Type: Amendment",
            "Scope: Supplemental asphalt binder course and tack coat for Maple Street bus turnaround.",
            "Total Amount: $51,750.00",
        ],
        subtitle="Supplemental Paving Amendment",
    )
    paths.append(p4)

    # 5. Clean native bridge contract (no asphalt, not amendment)
    p5 = root / "contract_05_cedar_bridge_repair.pdf"
    _write_text_document(
        p5,
        "CITY OF OAKRIDGE - CEDAR CREEK BRIDGE REPAIR",
        [
            "Contract Number: PW-2025-105",
            "Vendor: Northbridge Structural LLC",
            "Date: 2025-02-03",
            "Document Type: Original Contract",
            "Scope: Epoxy deck sealing, expansion joint replacement, and steel guardrail painting.",
            "Total Amount: $210,000.00",
        ],
        subtitle="Bridges & Structures Division",
    )
    paths.append(p5)

    # 6. Clean native lighting contract
    p6 = root / "contract_06_pine_park_lighting.pdf"
    _write_text_document(
        p6,
        "CITY OF OAKRIDGE - PINE PARK STREETLIGHT UPGRADE",
        [
            "Contract Number: PW-2025-106",
            "Vendor: Beacon Municipal Electric",
            "Date: 2025-03-04",
            "Document Type: Original Contract",
            "Scope: Install 64 high-efficiency LED streetlamps and underground conduit along Pine Park.",
            "Total Amount: $78,300.00",
        ],
        subtitle="Municipal Electrical Services",
    )
    paths.append(p6)

    # 7. Clean native transmittal memo with NO extractable vendor/amount (exercises `empty` extraction state)
    p7 = root / "contract_07_blank_transmittal.pdf"
    _write_text_document(
        p7,
        "INTEROFFICE TRANSMITTAL SLIP",
        [
            "To: City Clerk Records Room",
            "From: Public Works Administrative Desk",
            "Subject: Placeholder routing sheet for archived folder box 19.",
            "Notes: Supporting contract sheets were filed separately; no pricing or contractor listed on this slip.",
        ],
        subtitle="Records Routing Form",
    )
    paths.append(p7)

    # 8. Subtotal vs Grand Total trap invoice PDF
    p8 = root / "invoice_08_subtotal_trap.pdf"
    _write_text_document(
        p8,
        "CONTRACTOR INVOICE #INV-2025-884",
        [
            "Vendor: Ridgeway Paving Corp",
            "Date: 2025-04-22",
            "Document Type: Invoice",
            "Project: Oak Street Asphalt & Curbing Phase 2",
            "",
            "Line Items:",
            "1. Hot-Mix Asphalt Placement (240 tons @ $125.00/ton) .......... $30,000.00",
            "2. Granite Curbing Reset & Grouting ............................ $8,200.00",
            "",
            "Subtotal: $38,200.00",
            "Grand Total: $41,850.00",
            "",
            "Note: Grand Total includes $3,650.00 traffic control & police detail surcharge.",
        ],
        subtitle="Remit Payment Within 30 Days to Ridgeway Paving Corp",
    )
    paths.append(p8)

    # 9. Scanned image-only PDF #1 (no text layer -> flagged by Text Check)
    p9 = root / "scan_09_harbor_asphalt.pdf"
    _write_scanned_pdf(
        p9,
        "SCANNED PAVING AGREEMENT",
        [
            "Contract Number: PW-2025-109",
            "Vendor: Harbor Asphalt LLC",
            "Date: 2025-03-11",
            "Document Type: Original Contract",
            "Scope: Waterfront lot asphalt paving and striping.",
            "Total Amount: $88,400.00",
        ],
    )
    paths.append(p9)

    # 10. Scanned image-only PDF #2 (no text layer -> flagged by Text Check)
    p10 = root / "scan_10_curbing_amendment.pdf"
    _write_scanned_pdf(
        p10,
        "SCANNED AMENDMENT NO. 3",
        [
            "Contract Number: PW-2025-110-A3",
            "Vendor: Northside Curbing Co",
            "Date: 2025-04-02",
            "Document Type: Amendment",
            "Scope: Extra asphalt patching and granite curbing.",
            "Total Amount: $29,600.00",
        ],
    )
    paths.append(p10)

    # 11. Malformed / corrupt PDF (invalid bytes starting with %PDF-1.4 header)
    p11 = root / "corrupt_11_damaged_upload.pdf"
    p11.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 999 0 R >> endobj\n"
        b"\x00\xff\xfeTRUNCATED_CORRUPT_XREF_STREAM_DATA\n%%EOF_BROKEN"
    )
    paths.append(p11)

    # 12. Landscape screenshot-like PDF
    p12 = root / "screenshot_12_portal_budget.pdf"
    _write_screenshot_pdf(p12)
    paths.append(p12)

    # 13-15. Three visually similar cover-page PDFs (matching template for pdf_packets similarity)
    p13 = root / "cover_13_dpw_q1_packet.pdf"
    _write_municipal_cover_pdf(
        p13,
        quarter="Q1",
        contract_no="DPW-BID-2025-Q1",
        vendor="Granite State Paving LLC",
        date_str="2025-01-15",
        amount_str="$134,000.00",
        scope_line="Q1 arterial corridor asphalt resurfacing and manhole adjustments.",
    )
    paths.append(p13)

    p14 = root / "cover_14_dpw_q2_packet.pdf"
    _write_municipal_cover_pdf(
        p14,
        quarter="Q2",
        contract_no="DPW-BID-2025-Q2",
        vendor="Metro Asphalt & Paving Inc",
        date_str="2025-04-01",
        amount_str="$156,500.00",
        scope_line="Q2 neighborhood street asphalt paving and sidewalk curbing.",
    )
    paths.append(p14)

    p15 = root / "cover_15_dpw_q3_packet.pdf"
    _write_municipal_cover_pdf(
        p15,
        quarter="Q3",
        contract_no="DPW-BID-2025-Q3",
        vendor="Coastal Roadworks Corp",
        date_str="2025-07-01",
        amount_str="$148,900.00",
        scope_line="Q3 collector street asphalt overlay and crosswalk marking.",
    )
    paths.append(p15)

    return paths


def wait_for_text_reading(rt: Any, timeout: float = 60.0) -> None:
    """Block until the post-upload text-reading job (and any queued pass) has finished."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rt._reader_state in ("idle", "closed") and not any(j["status"] == "running" for j in rt.jobs.list_jobs()):
            return
        time.sleep(0.05)
    raise AssertionError("text reading did not finish")
