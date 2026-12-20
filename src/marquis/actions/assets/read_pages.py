"""Run OCR to read or re-read PDF pages and standalone images into the page_text layer."""

import laceleaf_tools
from marquis.actions.helpers import (
    check_summary,
    filter_files,
    progress_callback,
    resolve_engine,
)
from laceleaf.errors import LaceleafError

TITLE = "OCR pages"
EXAMPLES = [
    {"files": ["scan.pdf"], "pages": "all"},
    {"pages": "all"},
    {"pages": "pending"},
]
PARAMS = [
    {"name": "files", "type": "files", "label": "Documents", "required_when": {"pages": "all"}},
    {
        "name": "pages",
        "type": "select",
        "label": "Pages to OCR",
        "options": [
            {"value": "", "label": "Pending and garbled pages"},
            {"value": "pending", "label": "Pending pages only"},
            {"value": "all", "label": "Every page of selected files"},
        ],
    },
    {"name": "engine", "type": "text", "label": "OCR engine (blank for default)"},
]


_ALLOWED_PARAMS = frozenset({"files", "pages", "ocr", "engine", "parallel", "include_garbled", "reuse", "force"})


def run(bucket, params):
    unknown = sorted(set(params) - _ALLOWED_PARAMS)
    if unknown:
        raise LaceleafError("invalid_argument", f"unsupported parameter(s): {', '.join(unknown)}; expected files, pages, engine")
    if "ocr" in params and params["ocr"] is not True:
        raise LaceleafError("invalid_argument", "read_pages always runs OCR. Omit 'ocr' or use true.")
    engine = str(params["engine"]).strip() if params.get("engine") else resolve_engine("MARQUIS_OCR_MODEL", default="rapidocr")
    raw_pages = params.get("pages")
    if isinstance(raw_pages, str) and not raw_pages.strip():
        raw_pages = None
    mode = raw_pages.strip().lower() if isinstance(raw_pages, str) else None
    if raw_pages is not None and mode not in {"pending", "all"}:
        raise LaceleafError("invalid_argument", f"unsupported 'pages' selector: {raw_pages!r}; omit 'pages', or pass 'pending' or 'all'")
    raw_parallel = params.get("parallel")
    if raw_parallel is not None and (isinstance(raw_parallel, bool) or not isinstance(raw_parallel, int) or raw_parallel < 1):
        raise LaceleafError("invalid_argument", f"'parallel' must be a positive integer, got {raw_parallel!r}")
    parallel = raw_parallel if raw_parallel is not None else (8 if engine.startswith("litellm:") else None)
    files = params.get("files")
    filter_files(None, files)
    if mode == "all" and files == []:
        raise LaceleafError("invalid_argument", "Pass a non-empty 'files' list or omit 'files' for the whole collection")
    names = bucket.names()
    if "files" not in names or "page_text_embedded" not in names or "page_text_pending" not in names:
        return {"table": "page_text", "reread": 0, "engine": engine}
    if mode == "all":
        pages = filter_files(bucket["files"], files)
        count = sum(filter_files(bucket[name], files).count()
                    for name in ("page_text_embedded", "page_text_images_embedded") if name in names)
    else:
        pages = filter_files(bucket["page_text_pending"], files)
        if params.get("include_garbled", True) and raw_pages is None and "page_text" in names:
            garbled = filter_files(bucket["page_text"].filter("garbled"), files)
            if garbled.count():
                pages = bucket.sql("SELECT unit_ref FROM _ocr_pending UNION SELECT input_unit_ref FROM _ocr_garbled",
                                   tables={"_ocr_pending": pages, "_ocr_garbled": garbled})
        count = int(pages.count())
    if count == 0:
        return {"table": "page_text", "reread": 0, "engine": engine}
    reuse = bool(params["reuse"]) if "reuse" in params else not bool(params.get("force", True))
    on_progress = progress_callback("ocr")
    rel = laceleaf_tools.ocr(bucket, "files", engine=engine, pages=pages, reuse=reuse, parallel=parallel, on_progress=on_progress)
    failed, error = check_summary(rel)
    return {"table": "page_text", "reread": count, "engine": engine, **({"failed": failed, "error": error} if failed else {})}
