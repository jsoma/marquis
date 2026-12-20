"""Extract fields with source citations from documents or table rows using the configured extraction model."""

from marquis.actions.helpers import run_llm_extraction

TITLE = "Extract fields with citations"
EXAMPLES = [
    {"table": "parties", "files": ["letter.pdf"], "fields": ["sender", "recipient"]},
    {
        "table": "document_categories",
        "fields": {
            "category": {"choices": ["letter", "invoice", "other"]},
            "reasoning": {"description": "A short explanation of the classification"},
        },
        "instruction": "Infer a category for each document and explain it.",
    },
    {
        "table": "check_invoices",
        "files": ["check-27.pdf"],
        "fields": {
            "vendor_name": "str",
            "invoice_amount": "float",
            "line_items": "list[str]",
        },
        "multi": True,
        "input_mode": "pdf",
        "instruction": "Extract one row per invoice on each check.",
    },
]
PARAMS = [
    {"name": "table", "type": "text", "label": "Output table name", "required": True},
    {"name": "fields", "type": "fields", "label": "Fields (comma-separated names, list or schema)", "required": True},
    {"name": "instruction", "type": "textarea", "label": "Extraction instructions"},
    {"name": "multi", "type": "boolean", "label": "Multiple rows per document or row (1-to-many)", "default": False},
    {
        "name": "input_mode",
        "type": "select",
        "label": "Document input mode",
        "default": "text",
        "when": {"source_table": ["", "page_text", "files", "transcripts"]},
        "options": [
            {"value": "text", "label": "Extracted text (cheaper)"},
            {"value": "pdf", "label": "PDF / visual pages (costlier, better layout and bboxes)"},
            {"value": "images", "label": "Rendered page images (costlier, visual)"},
        ],
    },
    {"name": "source_table", "type": "text", "label": "Source table (blank for documents, transcripts for one selection per recording)"},
    {"name": "files", "type": "files", "label": "Documents (list of filenames)", "when": {"source_table": ["", "page_text", "files", "transcripts"]}},
    {"name": "source_columns", "type": "text", "label": "Table source columns (comma-separated or list)"},
    {"name": "context", "type": "textarea", "label": "Dataset context"},
    {"name": "include_confidence", "type": "boolean", "label": "Include model confidence (0–1)", "default": False},
    {"name": "model", "type": "text", "label": "Model override (omit to use the configured extraction model)"},
]


def run(bucket, params):
    return run_llm_extraction(bucket, "extract_fields", PARAMS, params)
