"""Add model-generated columns to a table using row values and general knowledge (no verbatim quote required)."""

from marquis.actions.helpers import run_llm_extraction

TITLE = "Add column"
EXAMPLES = [
    {
        "source_table": "countries",
        "fields": ["capital"],
        "instruction": "Give the capital city of each country.",
    },
    {
        "source_table": "countries",
        "fields": {"region": {"choices": ["Africa", "Americas", "Asia", "Europe", "Oceania"]}},
        "source_columns": ["Country"],
        "instruction": "Assign the world region for each country.",
    },
]
PARAMS = [
    {"name": "source_table", "type": "table", "label": "Table", "required": True},
    {"name": "fields", "type": "fields", "label": "New column(s) (comma-separated names, list or schema)", "required": True},
    {"name": "instruction", "type": "textarea", "label": "Instructions for generating each column"},
    {"name": "source_columns", "type": "text", "label": "Source columns to send (optional)"},
    {"name": "output_table", "type": "text", "label": "Output layer name (optional)"},
    {"name": "context", "type": "textarea", "label": "Dataset context"},
    {"name": "include_confidence", "type": "boolean", "label": "Include model confidence (0–1)", "default": False},
    {"name": "model", "type": "text", "label": "Model override (omit to use the configured extraction model)"},
]


def run(bucket, params):
    return run_llm_extraction(bucket, "enrich", PARAMS, params)
