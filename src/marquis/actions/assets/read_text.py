"""Read the text layer of PDF pages and images into page_text, without OCR.

Marquis starts this after every upload that includes documents. Pages that already have
text are reused, so running it again only reads what is new or was stopped part-way.
Scanned pages are flagged for the separate Re-read (OCR) action.
"""

import laceleaf_tools
from marquis.actions.helpers import check_summary, progress_callback


def run(bucket, params):
    if "files" not in bucket.names():
        return {"table": "page_text", "pages": 0}
    on_progress = progress_callback("text")
    rel = laceleaf_tools.read_pages(bucket, "files", ocr=None, on_progress=on_progress)
    failed, error = check_summary(rel)
    result = {"table": "page_text", "pages": int(rel.count())}
    if failed:
        result.update({"failed": failed, "error": error})
    return result
