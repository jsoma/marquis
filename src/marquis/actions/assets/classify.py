"""Classify documents or table rows into a fixed set of category labels with citations."""

from marquis.actions.helpers import run_llm_extraction
from marquis.bucket_ops import quote_ident
from laceleaf.errors import LaceleafError

TITLE = "Classify documents"
EXAMPLES = [
    {
        "table": "document_categories",
        "labels": ["letter", "memo", "agreement"],
        "include_reason": True,
    },
    {
        "table": "doc_types",
        "labels": ["letter", "invoice", "other"],
        "files": ["doc_a.pdf", "doc_b.pdf"],
        "instruction": "Classify each document by its primary purpose.",
    },
]
PARAMS = [
    {"name": "table", "type": "text", "label": "Output table name", "required": True},
    {"name": "labels", "type": "text", "label": "Allowed labels (comma-separated or list)", "required": True},
    {"name": "include_reason", "type": "boolean", "label": "Include short reasoning", "default": True},
    {"name": "field", "type": "text", "label": "New output column (default 'category'). Use source_columns for input."},
    {"name": "instruction", "type": "textarea", "label": "Classification instructions"},
    {"name": "source_table", "type": "text", "label": "Source table (blank for documents)"},
    {"name": "files", "type": "files", "label": "Documents (list of filenames)", "when": {"source_table": ["", "page_text", "files"]}},
    {"name": "source_columns", "type": "text", "label": "Table source columns (comma-separated or list)"},
    {"name": "context", "type": "textarea", "label": "Dataset context"},
    {"name": "include_confidence", "type": "boolean", "label": "Include model confidence (0–1)", "default": False},
    {"name": "model", "type": "text", "label": "Model override (omit to use the configured extraction model)"},
    {"name": "label_descriptions", "type": "textarea", "label": "Label descriptions (JSON object)"},
]


def _category_schema(params):
    if "labels" not in params:
        raise LaceleafError("invalid_argument", "Set labels to the allowed categories")
    labels = params["labels"]
    field = params["field"]
    if not field.isidentifier() or field.startswith("_"):
        raise LaceleafError("invalid_argument", f"field name must be a valid identifier not starting with '_', got {field!r}")
    if not isinstance(params["include_reason"], bool):
        raise LaceleafError("invalid_argument", "include_reason must be true or false")
    descriptions = params.get("label_descriptions") or {}
    if bad := descriptions.keys() - set(labels):
        raise LaceleafError("invalid_argument", f"label_descriptions keys must be declared labels: {sorted(bad)}")
    detail = "; ".join(f"{k}: {str(v).strip()}" for k, v in descriptions.items() if str(v).strip())
    names = ", ".join(labels)
    schema = {field: {"choices": labels, "description": f"Classify into exactly one of: {names}. {detail}".strip()}}
    if params["include_reason"]:
        schema[f"{field}_reason"] = {"description": "One short sentence explaining why this item fits the chosen category."}
    return schema, f"Classify each item into one of: {names}."


def run(bucket, params):
    result, output = run_llm_extraction(bucket, "classify", PARAMS, params, category_schema=_category_schema)
    field = result["field"]
    counts = dict.fromkeys(result["labels"], 0)
    if output is None:
        return dict(rows=0, counts=counts, unclassified=0, message=result["message"])
    col = quote_ident(field)
    counts.update({r["val"]: r["n"] for r in output.aggregate(f"{col} AS val, COUNT(*) AS n", col).rows()})
    missing = counts.pop(None, 0)
    result.update(counts=counts, unclassified=missing)
    total = result["rows"]
    if not total:
        result.setdefault("message", "No rows classified. There are no new rows or citations to show.")
    elif missing == total:
        result["message"] = "No matching categories assigned. All items were unclassified."
    elif missing:
        result["message"] = f"{missing} of {total} item(s) were unclassified (NULL)."
    return result
