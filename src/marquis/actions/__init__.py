"""Built-in actions for Marquis."""
from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from typing import Any

from laceleaf.errors import LaceleafError

from marquis.actions.helpers import (
    _clean_str,
    canonical_args,
    confidence_column,
    geocode_cache_name,
)

BUILTINS = (
    "classify",
    "enrich",
    "extract_fields",
    "find",
    "sample_frames",
    "detect_faces",
    "geocode",
    "read_pages",
    "read_text",
    "transcribe",
)
_DOC_SOURCES = frozenset({"", "page_text", "files"})


def builtin(name):
    if name not in BUILTINS:
        raise ValueError(f"Unknown action: {name!r}")
    return import_module(f"marquis.actions.assets.{name}")


def derived_layer(action: str, params: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Only one-to-one results can be overlaid on a source table."""
    layer = result_layer(action, params)
    return layer if layer and layer["source_table"] else None


def result_layer(action, params):
    return normalize_starter(action, params)[1]


def normalize_starter(action, params):
    """Return editable arguments and a separate result descriptor. Invalid input is reported by the child."""
    args = dict(params or {})
    if action == "geocode":
        args.pop("api_key", None)
        src, addr = (_clean_str(args.get(k)) for k in ("table", "address_column"))
        if not src or not addr:
            return args, None
        return args, dict(source_table=src, layer_name=_clean_str(args.get("output_table")) or f"{src}_geocoded",
                          columns=["point", "geocode_status"], mode="geocoded", join_col=addr,
                          cache_table=geocode_cache_name(_clean_str(args.get("provider")),
                                                         _clean_str(args.get("base_url")), args.get("options")))
    if action not in {"extract_fields", "enrich", "classify"}:
        return args, None
    try:
        args = canonical_args(action, args)
    except LaceleafError:
        return dict(params or {}), None
    src = _clean_str(args.get("source_table"))
    enrich = action == "enrich"
    if action == "classify":
        label = args["field"]
        schema = {label: {"choices": args.get("labels", []), "description": args.get("instruction", "")}}
        if args["include_reason"]:
            schema[f"{label}_reason"] = {"description": f"Explanation for {label}"}
    else:
        schema = {
            name: {k: v for k, v in spec.items() if k in {"type", "choices", "description"}}
            if isinstance(spec, Mapping) else spec
            for name, spec in args["fields"].items()
        }
        if not schema:
            return args, None
    if enrich:
        if src in _DOC_SOURCES:
            return args, None
        layer = args.get("output_table") or f"{src}_{next(iter(schema))}"
    else:
        layer = _clean_str(args.get("table"))
        if not layer:
            return args, None
        if src in _DOC_SOURCES or (action == "extract_fields" and (args.get("multi") or src == "transcripts")):
            src = ""
    # Never persist arbitrary caller extras or credentials in column metadata.
    allowed = {"source_table", "source_columns", "model", "context", "files", "include_confidence",
               "input_mode", "multi", "instruction", "field", "labels", "include_reason", "label_descriptions",
               "table"}
    settings = {k: v for k, v in args.items() if k in allowed}
    if action != "classify":
        settings["fields"] = dict(schema)
    if enrich:
        settings["output_table"] = layer
    if args.get("include_confidence"):
        score = confidence_column([label] if action == "classify" else schema)
        schema[score] = {"type": "float", "description": "Model confidence from 0 to 1"}
    return args, dict(source_table=src, layer_name=layer, columns=list(schema),
                      mode="generated" if enrich else "extracted", cache_table=None, join_col=None,
                      spec=dict(action=action, action_params=settings, schema=schema))
