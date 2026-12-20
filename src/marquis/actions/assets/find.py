"""Find mentions in documents or table rows and keep their source citations."""
import laceleaf_tools
from marquis.actions.helpers import (
    check_summary,
    filter_files,
    new_output,
    progress_callback,
    resolve_engine,
    scoped_table,
)

TITLE = "Find mentions"
PARAMS = [
    {"name": "what", "type": "text", "label": "What to find", "required": True},
    {"name": "table", "type": "table", "label": "Table (blank for documents)", "supports_scope": True},
    {"name": "column", "type": "column", "from": "table", "label": "Text column"},
    {"name": "files", "type": "files", "label": "Documents", "when": {"table": ["", "page_text"]}},
    {"name": "granularity", "type": "select", "label": "One result per", "default": "occurrence",
     "options": [{"value": "occurrence", "label": "Occurrence"}, {"value": "page", "label": "Page"},
                 {"value": "document", "label": "Document or table row"}]},
    {"name": "output_table", "type": "text", "label": "New output table"},
]


def run(bucket, params):
    table = params.get("table") or "page_text"
    output = new_output(bucket, params, "mentions")
    granularity = params.get("granularity", "occurrence")
    review = params.get("review", "all")
    grouped = table == "page_text" and review != "all"
    if grouped:
        # A filtered page selection cannot be a Laceleaf reference. Group just
        # these pages by file so a document result never includes hidden pages.
        over = filter_files(scoped_table(bucket, table, review), params.get("files"))
        source = None
    elif table == "page_text":
        docs = bucket["files"].filter("kind IN ('pdf', 'image', 'text')")
        over = filter_files(docs, params.get("files"))
        if int(over.count()) == 0:
            return {
                "table": output,
                "rows": 0,
                "failed": 0,
                "error": None,
                "message": "No matching document files (PDF, image, or text). For audio/video transcripts, pass table='transcripts'.",
            }
        source = bucket["page_text"] if "page_text" in bucket.names() else None
    else:
        if granularity == "page":
            raise ValueError("Use occurrence or document (one per row) for tables")
        over = scoped_table(bucket, table, review)
        source = [params["column"]] if params.get("column") else None
    tool = laceleaf_tools.find_mentions(
        params.get("what", ""), granularity=granularity, include_text=True, source=source, input="selection" if grouped else "unit",
        engine=params.get("engine", "litellm"),
        model=params.get("model") or resolve_engine("MARQUIS_EXTRACT_MODEL", prefix=""),
    )
    hits = bucket.run(tool, over=over, into=output, group_by="file" if grouped else (), on_progress=progress_callback("find"))
    failed, error = check_summary(hits)
    return {"table": output, "rows": hits.count(), "failed": failed, "error": error}
