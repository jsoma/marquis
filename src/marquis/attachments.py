"""Inspection and similarity search for chat attachments."""
from __future__ import annotations

import hashlib
import heapq
import re
from collections.abc import Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from laceleaf import PDFIUM_LOCK, pdfium_text


class Attachments:
    def inspect_attachment(self, path: Path | str, *, max_chars: int = 8000) -> dict[str, Any]:
        """Inspect a temporary chat attachment one-off without writing to the project bucket."""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"attachment not found: {p.name}")
        with p.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()[:16]
        kind = _attachment_kind(p)
        base = dict(ok=True, name=p.name, kind=kind, bytes=p.stat().st_size, sha256=sha)
        if kind == "image":
            from PIL import Image

            with Image.open(p) as img:
                base.update(width=img.width, height=img.height, mode=img.mode, format=img.format or p.suffix[1:].upper())
        elif kind == "pdf":
            pages, with_text, text, clipped = _read_pdf_text(p, max_chars=max_chars)
            base.update(page_count=pages, pages_with_text=with_text, text_preview=text, truncated=clipped)
        elif kind == "text":
            with p.open(encoding="utf-8", errors="replace") as stream:
                text = stream.read(max_chars + 1)
            base.update(text_preview=text[:max_chars], truncated=len(text) > max_chars)
        return base

    def _visual_candidates(self, table, files, coverage):
        """Resolve paths in bounded batches under the lock. Decoding runs outside it."""
        frames = table != "files"
        with self.lock:
            if table not in self.bucket.names():
                return
            rel = self.bucket[table]
            if frames:
                if not {"file", "t0", "image"} <= set(rel.columns):
                    return
                fields = [c for c in ("file", "t0", "t1", "image", "unit_ref") if c in rel.columns]
            else:
                rel = rel.filter("kind IN ('image', 'pdf')")
                fields = ["file", "kind", "unit_ref"]
            if files is not None:
                rel = rel.filter("file IN (SELECT unnest(?::VARCHAR[]))", params=[files])
            total = int(rel.count())
            coverage["total_candidates"] += total
            rel = rel.order("unit_ref" if "unit_ref" in fields else "file, t0").project(", ".join(fields))
        for offset in range(0, total, 200):
            with self.lock:
                batch = []
                for row in rel.limit(200, offset).to_records(citations=False):
                    ref = row.get("image" if frames else "unit_ref")
                    if not ref:
                        continue
                    try:
                        path = self.bucket.file_path(str(ref))
                    except Exception:
                        continue
                    batch.append((path, dict(file=row["file"], kind=row.get("kind", "frame"),
                                             unit_ref=row.get("unit_ref") or ref, t0=row.get("t0"), t1=row.get("t1"))))
            yield from batch

    def _visual_scores(self, query, target, files, coverage):
        import numpy as np

        tables = [] if target == "frames" else ["files"]
        if target != "pages":
            with self.lock:
                tables.extend(name for name in self.bucket.names()
                              if not name.startswith("_") and name != "files"
                              and self.bucket.bindings(name).get("image") == dict(kind="image", column="image"))
        for table in tables:
            for path, item in self._visual_candidates(table, files, coverage):
                coverage["scanned_candidates"] += 1
                for page, vector in _visual_vectors(path, item["kind"]):
                    score = float(np.dot(query, vector) / 256.0)
                    yield dict(item, page=page, score=round(score, 4), match_type="visual",
                               similarity_pct=round(max(0.0, score) * 100.0, 1))

    def find_similar_to_attachment(
        self,
        path: Path | str,
        *,
        limit: int = 10,
        target: str = "auto",
        files: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Find visually or textually similar items in the bucket for a one-off attachment without mutating the bucket."""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"attachment not found: {p.name}")
        limit = max(1, min(50, int(limit or 10)))
        target = (target or "auto").strip().lower()
        kind = _attachment_kind(p)
        allowed = sorted({f.strip() for f in files if isinstance(f, str) and f.strip()}) if files else None
        modes, matches = [], []
        out = dict(ok=True, attachment=dict(name=p.name, kind=kind, bytes=p.stat().st_size))
        visual = kind in {"image", "pdf"} and target in {"auto", "visual", "images", "pages"}
        if visual or (kind == "image" and target == "frames"):
            out.update(scanned_candidates=0, total_candidates=0)
            with closing(_visual_vectors(p, kind)) as vectors:
                _, query = next(vectors, (None, None))
            if query is not None:
                modes.append("visual")
                scores = self._visual_scores(query, target, allowed, out)
                matches.extend(heapq.nlargest(limit, scores, key=lambda item: item["score"]))
            out["coverage_complete"] = out["scanned_candidates"] >= out["total_candidates"]

        if kind in {"pdf", "text"} and target in {"auto", "text", "pages", "transcripts"}:
            if kind == "pdf":
                text = _read_pdf_text(p, max_chars=4000)[2]
            else:
                with p.open(encoding="utf-8", errors="replace") as stream:
                    text = stream.read(4000)
            if terms := _extract_query_terms(text):
                modes.append("text")
                scope = target if target in {"pages", "transcripts"} else "all"
                for hit in self.search_page(terms, kind=scope, file=allowed, limit=limit)["hits"]:
                    matches.append(dict(file=hit.get("file"), kind=hit.get("kind") or "page",
                                        page=hit.get("page"), t0=hit.get("t0"), t1=hit.get("t1"),
                                        score=round(float(hit.get("score") or 0), 4), match_type="text",
                                        unit_ref=hit.get("unit_ref") or hit.get("file_unit_ref"),
                                        snippet=hit.get("snippet") or ""))
        unique = {}
        for item in matches:
            unique.setdefault((item["file"], item["page"], item["t0"]), item)
        return dict(out, mode="+".join(modes) or "none", matches=list(unique.values())[:limit])


_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"})
_TEXT_SUFFIXES = frozenset({".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".html", ".xml", ".yaml", ".yml", ".py", ".js"})
_QUERY_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "were", "been", "they", "their",
    "into", "about", "there", "which", "when", "what", "where", "your", "will", "would", "could",
    "should", "also", "more", "than", "then", "them", "these", "those", "such", "page", "total",
})


def _attachment_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in _IMAGE_SUFFIXES:
        return "image"
    if suffix in _TEXT_SUFFIXES:
        return "text"
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.verify()
        return "image"
    except Exception:
        pass
    try:
        with path.open("rb") as stream:
            sample = stream.read(4096)
        if b"\x00" not in sample:
            sample.decode("utf-8")
            return "text"
    except Exception:
        pass
    return "binary"


def _dct_vec_from_image(img: Any) -> Any:
    import numpy as np
    from laceleaf_tools.vectors.similarity import dct_hash

    bits = dct_hash(img)
    return np.where(bits > 0, 1.0, -1.0).astype(np.float64)


@contextmanager
def _attachment_pdf(path):
    import pypdfium2 as pdfium

    # Serialize native calls with Laceleaf, releasing the lock between pages and across yields.
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
    try:
        with PDFIUM_LOCK:
            count = len(doc)
        yield doc, count
    finally:
        with PDFIUM_LOCK:
            doc.close()


def _visual_vectors(path, kind):
    """Stream PDF pages one at a time, or the single image for a frame or photo."""
    from PIL import Image

    try:
        if kind != "pdf":
            with Image.open(path) as image:
                yield None, _dct_vec_from_image(image)
            return
        with _attachment_pdf(path) as (doc, count):
            for idx in range(count):
                with PDFIUM_LOCK, closing(doc[idx]) as page, closing(page.render(scale=0.4)) as bitmap:
                    with closing(bitmap.to_pil()) as image:
                        vector = _dct_vec_from_image(image)
                yield idx + 1, vector
    except Exception:
        # A corrupt candidate should not abort the rest of a similarity search.
        return


def _read_pdf_text(path: Path, *, max_chars: int = 8000) -> tuple[int, int, str, bool]:
    pages_with_text = used = 0
    chunks: list[str] = []
    truncated = False
    with _attachment_pdf(path) as (doc, count):
        for idx in range(count):
            with PDFIUM_LOCK, closing(doc[idx]) as page, closing(page.get_textpage()) as textpage:
                txt = pdfium_text(textpage)[1].strip()
            if not txt:
                continue
            pages_with_text += 1
            if used >= max_chars:
                truncated = True
                continue
            piece = f"[Page {idx + 1}]\n{txt}"
            remaining = max_chars - used
            chunks.append(piece[:remaining])
            truncated |= len(piece) > remaining
            used += len(piece) + 2
    return count, pages_with_text, "\n\n".join(chunks), truncated


def _extract_query_terms(text: str, *, max_terms: int = 16) -> str:
    seen: set[str] = set()
    terms: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9]{3,}", text):
        low = raw.lower()
        if low in _QUERY_STOPWORDS or low in seen or low.isdigit():
            continue
        seen.add(low)
        terms.append(raw)
        if len(terms) >= max_terms:
            break
    return " ".join(terms)
