"""Shared helpers for Marquis built-in actions."""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from laceleaf.errors import LaceleafError

from marquis._action_runner import report_progress

_LOCAL_ENGINES = frozenset({"faster-whisper", "rapidocr"})
_SKIP_SOURCE_COLS = frozenset({"unit_ref", "input_unit_ref", "cite", "key"})


def resolve_engine(env_var: str, *, default: str | None = None, prefix: str = "litellm:") -> str | None:
    """Resolve an engine/model spec from an environment variable with optional prefixing."""
    val = (os.environ.get(env_var) or "").strip()
    if not val:
        return default
    if not prefix or val.startswith(prefix) or val in _LOCAL_ENGINES or val.startswith("rapidocr:"):
        return val
    return f"{prefix}{val}"


def filter_files(rel: Any, files: list[str] | None) -> Any:
    """Validate an optional file-name list and filter a Laceleaf relation by `file`."""
    if files is None:
        return rel
    if isinstance(files, (str, bytes)) or not isinstance(files, list) or any(
        not isinstance(f, str) or not f.strip() for f in files
    ):
        raise LaceleafError("invalid_argument", "'files' must be a list of non-empty file names, e.g. ['report.pdf']. Omit 'files' to process all files.")
    if rel is None:
        return None
    return rel.filter("file IN (SELECT unnest(?::VARCHAR[]))", params=[files])


def progress_callback(phase: str) -> Callable[[Any], None]:
    """Build an `on_progress` callback that streams live job progress."""

    def _on_progress(event: Any) -> None:
        done, total = int(getattr(event, "done", 0)), int(getattr(event, "total", 0))
        label = f"{phase} ({done}/{total})" if total else phase
        payload = event.to_dict() if hasattr(event, "to_dict") else {}
        report_progress({"phase": phase, "done": done, "total": total, "label": label, **payload})

    return _on_progress


def _format_error(ref: Any, msg: Any, failed: int) -> str:
    clean_msg = str(msg or "").strip().splitlines()[0] if str(msg or "").strip() else "run failed"
    head = f"{ref}: {clean_msg}" if ref else clean_msg
    return f"{head} (+{failed - 1} more)" if failed > 1 else head


def check_summary(
    rel: Any,
    *,
    bucket: Any = None,
    before_errors: int = 0,
    progress: Callable[[Any], None] | None = None,
) -> tuple[int, str | None]:
    """Use the run's own failures. Previously seeded actions pass the optional context."""
    summary = rel.summary
    failed = int(summary.failed)
    if failed <= 0:
        return 0, None
    if summary.processed == failed and summary.reused == 0:
        summary.raise_for_failures()
    if summary.failures:
        return failed, _format_error(*summary.failures[0], failed)
    return failed, f"{failed} item(s) failed"


_LIST_TYPES = {
    **dict.fromkeys(("list", "array", "list[string]", "str[]", "string[]"), "list[str]"),
    **dict.fromkeys(("list[number]", "list[int]", "list[integer]", "float[]", "number[]", "int[]", "integer[]"), "list[float]"),
}


FIELD_TYPES = ["str", "int", "float", "bool", "list[str]", "list[float]"]
FIELD_TYPE_ALIASES = {
    **_LIST_TYPES, "varchar[]": "list[str]", "double[]": "list[float]",
    "text": "str", "string": "str", "varchar": "str", "integer": "int", "bigint": "int",
    "number": "float", "double": "float", "real": "float", "decimal": "float", "boolean": "bool",
}


def _field_type(spec: Any) -> Any:
    if isinstance(spec, Mapping) and "type" in spec:
        return {**spec, "type": _field_type(spec["type"])}
    return _LIST_TYPES.get(spec.strip().lower(), spec) if isinstance(spec, str) else spec


def _clean_str(value):
    return value.strip() if isinstance(value, str) else ""


def action_instruction(params):
    for key in ("instruction", "instructions", "prompt"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def parse_labels(raw):
    if isinstance(raw, str):
        raw = raw.split(",")
    if not isinstance(raw, (list, tuple)) or not raw or not all(isinstance(v, str) and v.strip() for v in raw):
        raise LaceleafError("invalid_argument", "labels must be a non-empty list of non-empty category strings")
    labels = [v.strip() for v in raw]
    if len(set(labels)) != len(labels):
        raise LaceleafError("invalid_argument", "duplicate label. Labels must be unique")
    return labels


def label_descriptions(value):
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except json.JSONDecodeError as exc:
            raise LaceleafError("invalid_argument", "label_descriptions must be a JSON object") from exc
    if not isinstance(value, Mapping):
        raise LaceleafError("invalid_argument", "label_descriptions must be a mapping of label to description")
    return dict(value)


def parse_fields(raw_fields: Any) -> dict[str, Any]:
    """Normalize string, sequence, or mapping field definitions into a Laceleaf schema dict."""
    if isinstance(raw_fields, str) and raw_fields.lstrip().startswith(("{", "[")):
        try:
            raw_fields = json.loads(raw_fields)
        except json.JSONDecodeError as exc:
            raise LaceleafError("invalid_argument", f"Invalid fields JSON: {exc.msg}") from exc
    if isinstance(raw_fields, Mapping):
        return {name: _field_type(spec) for name, spec in raw_fields.items()}
    if isinstance(raw_fields, str):
        items: list[Any] = [raw_fields]
    elif isinstance(raw_fields, Sequence) and not isinstance(raw_fields, (bytes, bytearray)):
        items = list(raw_fields)
    else:
        return {}
    schema: dict[str, Any] = {}
    for item in items:
        if isinstance(item, Mapping):
            if "name" in item and "field" in item:
                raise LaceleafError("invalid_argument", "field entry cannot set both 'name' and 'field'")
            key = "name" if "name" in item else ("field" if "field" in item else None)
            if key is None or not isinstance(item[key], str) or not item[key].strip():
                raise LaceleafError("invalid_argument", f"field entry must include a non-empty 'name': {item!r}")
            name = item[key].strip()
            spec = {k: v for k, v in item.items() if k != key and not (k == "label" and v == name)}
            schema[name] = spec if spec else "VARCHAR"
        elif isinstance(item, str):
            for part in item.split(","):
                piece = part.strip()
                if not piece:
                    continue
                if ":" in piece:
                    fname, ftype = piece.split(":", 1)
                    if fname.strip():
                        schema[fname.strip()] = ftype.strip()
                else:
                    schema[piece] = "VARCHAR"
        else:
            raise LaceleafError("invalid_argument", f"invalid field entry: {item!r}")
    return {name: _field_type(spec) for name, spec in schema.items()}


def geocode_cache_name(provider: str = "geocodio", base_url: str = "", options: Mapping[str, Any] | None = None) -> str:
    """Deterministic internal cache table name shared by geocode.py and derived_layer()."""
    clean_provider = (provider or "geocodio").strip().lower() or "geocodio"
    clean_base = (base_url or "").strip().rstrip("/")
    clean_opts = dict(options) if isinstance(options, Mapping) else {}
    digest = hashlib.sha256(json.dumps([clean_provider, clean_base, clean_opts], sort_keys=True).encode()).hexdigest()
    return f"_geocode_{digest[:16]}"


def table_name(value: Any, label: str) -> str:
    """Validate a SQL identifier for an action parameter, raising LaceleafError on failure."""
    from marquis.bucket_ops import check_ident

    try:
        return check_ident(value, label)
    except ValueError as exc:
        raise LaceleafError("invalid_argument", str(exc)) from exc


def source_columns(rel: Any, name: str, raw: Any, *, verb: str = "extractable") -> list[str]:
    """Resolve explicit or default text/user columns on a source table relation."""
    if isinstance(raw, str):
        cols = [c.strip() for c in raw.split(",") if c.strip()] or None
    elif raw is None:
        cols = None
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        cols = [c.strip() for c in raw if isinstance(c, str) and c.strip()] or None
    else:
        raise LaceleafError("invalid_argument", "source_columns must be a column name or list of column names")
    if cols is not None:
        available = set(rel.columns)
        if missing := [c for c in cols if c not in available]:
            raise LaceleafError("invalid_argument", f"unknown source column(s) on {name!r}: {', '.join(missing)}")
        return cols
    citations = set(rel.cite_columns)
    user = [c for c in rel.columns if c not in _SKIP_SOURCE_COLS and c not in citations and not c.startswith("_")]
    eligible = set(user)
    text = [
        c for c, dt in zip(rel.columns, getattr(rel, "dtypes", None) or ())
        if c in eligible and any(k in str(dt).upper() for k in ("CHAR", "TEXT"))
    ]
    if not (resolved := text or user):
        raise LaceleafError("invalid_argument", f"source table {name!r} has no {verb} columns")
    return resolved


def confidence_column(fields):
    return f"{next(iter(fields))}_confidence" if len(fields) == 1 else "confidence"


def check_output_columns(rel, source, schema, params, category=None):
    """Reject outputs that the parent table would hide under a physical column."""
    names = list(schema)
    if params.get("include_confidence"):
        names.append(confidence_column([category] if category else schema))
    existing = {col.casefold() for col in rel.columns}
    for name in names:
        if not isinstance(name, str) or not name.strip():
            raise LaceleafError("invalid_argument", "Output field names must be nonempty strings")
        if name.casefold() in existing:
            hint = " Use source_columns for input and choose another field (default category)." if category else " Choose a new output field name."
            raise LaceleafError("invalid_argument", f"{source!r} already has a column named {name!r}.{hint}")


def build_extract_tool(*, params=None, category=None, **kwargs):
    import laceleaf_tools

    try:
        options = params or {}
        context = options.get("context", "")
        if not isinstance(context, str) or not isinstance(options.get("include_confidence", False), bool):
            raise LaceleafError("invalid_argument", "context must be text and include_confidence must be a boolean")
        if context.strip():
            kwargs["instruction"] = f"Dataset context: {context.strip()}\n\n{kwargs.get('instruction', '')}".strip()
        if options.get("include_confidence"):
            schema = kwargs["schema"]
            name = confidence_column([category] if category else schema)
            if name.casefold() in {c.casefold() for c in schema}:
                raise LaceleafError("invalid_argument", f"Choose a different field name, {name!r} is the confidence column")
            kwargs["schema"] = {
                **schema,
                name: {
                    "type": "float",
                    "ge": 0,
                    "le": 1,
                    "description": "Model confidence in this answer from 0 to 1. Omit for missing answers.",
                },
            }
        return laceleaf_tools.extract(**kwargs)
    except LaceleafError as exc:
        msg = str(exc)
        if exc.code == "invalid_argument" and ("unknown type" in msg or "unknown key" in msg):
            raise LaceleafError(
                "invalid_argument",
                f"{msg}. For fixed categories or descriptions use {{'field': {{'choices': ['a', 'b'], 'description': '...'}}}}.",
            ) from exc
        raise


def match_counts(output, fields, total, rows):
    """Count rows with at least one populated field in a one-to-one layer."""
    from marquis.bucket_ops import quote_ident

    present = " OR ".join(
        f"({quote_ident(col)} IS NOT NULL AND trim(CAST({quote_ident(col)} AS VARCHAR)) <> '')"
        for col in fields
    )
    matched = int(output.filter(present).count()) if rows else 0
    return matched, max(0, total - matched)


def scoped_table(bucket, name, review):
    """Use the same scope as Table, including rows beyond the current browser page."""
    from marquis.bucket_ops import review_key, review_source

    rel = bucket[name]
    if review == "all":
        return rel
    source, args, _, _ = review_source(name, bucket.names(), review_key(rel), review)
    return bucket.sql("SELECT t.*" + source, params=args)


def new_output(bucket, params, default):
    from marquis.bucket_ops import (
        allocate_table_name,
        check_ident,
        is_reserved_table_name,
    )

    names = {name.lower() for name in bucket.names()}
    name = params.get("output_table") or allocate_table_name(default, names)
    check_ident(name, "output table")
    if name.lower() in names or is_reserved_table_name(name.lower()):
        raise ValueError("Choose a new output table name")
    return name


def canonical_args(action, params):
    """Shared by job planning and direct Python runs of the three extraction starters."""
    args = dict(params)
    instruction = action_instruction(args)
    args.pop("instructions", None)
    args.pop("prompt", None)
    if instruction:
        args["instruction"] = instruction
    if args.get("source_table") is not None:
        if not isinstance(args["source_table"], str):
            raise LaceleafError("invalid_argument", "source_table must be a table name")
        args["source_table"] = args["source_table"].strip()
    if action == "enrich":
        table = _clean_str(args.pop("table", None))
        src = args["source_table"] = args.get("source_table") or table
        target = _clean_str(args.pop("output_table", None)) or (table if table != src else "")
        if target:
            args["output_table"] = target
        for alias in ("columns", "column"):
            value = args.pop(alias, None)
            if args.get("fields") is None:
                args["fields"] = value
    else:
        output = args.pop("output_table", None)
        args["table"] = args.get("table") or output or ""
    if action == "classify":
        args["field"] = _clean_str(args.get("field")) or "category"
        if args.get("include_reason") in (None, ""):
            args["include_reason"] = True
        if "labels" in args:
            args["labels"] = parse_labels(args["labels"])
        if args.get("label_descriptions") is not None:
            args["label_descriptions"] = label_descriptions(args["label_descriptions"])
    else:
        args["fields"] = parse_fields(args.get("fields"))
    return args


def _output_target(args, src, enrich):
    from marquis.bucket_ops import is_reserved_table_name

    if enrich:
        if not src:
            raise LaceleafError("invalid_argument", "Set source_table to an existing table name (for example 'countries').")
        if src in {"files", "page_text"}:
            raise LaceleafError("invalid_argument", "enrich adds columns to tabular tables. For documents, use extract or classify.")
        table = args.get("output_table")
        if table and (is_reserved_table_name(table_name(table, "output table").lower()) or table.lower() == src.lower()):
            raise LaceleafError("invalid_argument", f"invalid output_table {table!r}. Omit output_table to auto-name the derived layer.")
    else:
        table = args["table"]
        if not table or is_reserved_table_name(table_name(table, "table").lower()):
            raise LaceleafError("invalid_argument", f"invalid table name: {table!r}. Set table to the NEW output table name.")
    return table


def _document_input(bucket, names, files, mode, transcript):
    options = {}
    if transcript and mode != "text":
        raise LaceleafError("invalid_argument", "Use text mode to extract from transcripts.")
    source = "transcripts" if transcript else "page_text" if mode == "text" else "files"
    if source not in names:
        hint = "Transcribe the recordings first." if transcript else "Read the documents first."
        raise LaceleafError("unknown_name", f"{source!r} does not exist yet. {hint}")
    over = filter_files(bucket[source], files)
    if mode == "text":
        options.update(input="selection", source="text" if transcript else None)
        order = "file, t0, segment" if transcript else "file, page"
        empty = ("No matching transcript segments. Transcribe the recordings first." if transcript else
                 "No matching document text. Check filenames and run Read pages or OCR first.")
    else:
        over = over.filter("kind IN ('pdf', 'image')")
        if mode == "pdf" and over.filter("kind = 'image'").count():
            mode = "images"
        options.update(input_mode=mode, source=bucket["page_text"] if "page_text" in names else None)
        order = "file"
        empty = "No matching PDF or image files found. For audio or video, transcribe first and use source_table='transcripts'."
    return over.order(order), options, empty


def run_llm_extraction(bucket, action, definitions, params, *, category_schema=None):
    """Resolve one input scope, then use the same model, progress and summary path for every scope."""
    from marquis.bucket_ops import allocate_table_name, quote_ident

    args = canonical_args(action, params)
    unknown = args.keys() - {p["name"] for p in definitions} - {"engine"}
    if unknown:
        raise LaceleafError("invalid_argument", f"Unknown {action} parameters: {sorted(unknown)}. Use describe_action('{action}').")
    enrich = action == "enrich"
    src = args.get("source_table")
    multi = args.get("multi", False)
    if not isinstance(multi, bool):
        raise LaceleafError("invalid_argument", f"multi must be a boolean, not {multi!r}")
    raw_mode = args.get("input_mode")
    mode = "text" if raw_mode is None else str(raw_mode).lower().strip() or "text"
    if mode not in ("text", "pdf", "images"):
        raise LaceleafError("invalid_argument", "input_mode must be one of text, pdf, images")
    names = bucket.names()
    table = _output_target(args, src, enrich)
    schema, default = category_schema(args) if category_schema else (args["fields"], "")
    if not schema:
        raise LaceleafError("invalid_argument", "fields must define at least one column")
    fields = list(schema)
    table = table or allocate_table_name(f"{src}_{fields[0]}", {n.lower() for n in names})
    category = args.get("field")
    result = {"table": table}
    if category:
        result.update(field=category, labels=schema[category]["choices"])
    elif not enrich:
        result["multi"] = multi
    options = {}
    grouping = {}
    files = args.get("files")
    raw_cols = args.get("source_columns")
    if src == "files" and (raw_cols.strip() if isinstance(raw_cols, str) else raw_cols):
        raise LaceleafError("invalid_argument", "source_table='files' cannot be combined with source_columns. Omit both to use page_text.")
    transcript = src == "transcripts" and action == "extract_fields"
    tabular = bool(src and src not in {"files", "page_text"} and not transcript)
    if tabular:
        if files is not None:
            raise LaceleafError("invalid_argument", "files only applies to documents. Choose files or source_table.")
        if mode != "text":
            raise LaceleafError("invalid_argument", f"input_mode={mode!r} only applies to documents, not source_table={src!r}.")
        table_name(src, "source table")
        if src not in names:
            raise LaceleafError("unknown_name", f"unknown source table: {src!r}")
        over = bucket[src]
        if not multi:
            check_output_columns(over, src, schema, args, category)
        options["source"] = source_columns(over, src, raw_cols)
        result.update(source_table=src, source_columns=options["source"])
        if not category:
            result.update(columns=fields, mode="generated" if enrich else "extracted")
    else:
        over, options, empty = _document_input(bucket, names, files, mode, transcript)
        if mode == "text":
            grouping["group_by"] = "file"
        if not over.count():
            if category:
                return dict(result, rows=0, message=empty), None
            return {"rows": 0, "message": empty}
        if not category:
            result["input_mode"] = options.get("input_mode", "text")

    tool = build_extract_tool(params=args, category=category, schema=schema, multi=multi, grounded=not enrich,
                              engine=_clean_str(args.get("engine")) or "litellm", instruction=_clean_str(args.get("instruction")) or default,
                              model=_clean_str(args.get("model")) or resolve_engine("MARQUIS_EXTRACT_MODEL", prefix=""), **options)
    if tabular and not category and not multi:
        total = int(over.count())
        label = f"Add {', '.join(fields)} to {src}" if enrich else f"Extract {', '.join(fields)} from {src}"
        report_progress(dict(phase=action, done=0, total=total, label=label, source_table=src,
                             layer=table, columns=fields, mode=result["mode"]))
    rel = bucket.run(tool, over=over, into=table, reuse=True, strict=False, on_progress=progress_callback(action), **grouping)
    if not enrich:
        bindings = {f"field_{c}": dict(kind="text", column=c)
                    for c, dtype in zip(rel.columns, rel.types) if c in fields and str(dtype) == "VARCHAR"}
        if "cite" in rel.cite_columns:
            bindings["cite"] = dict(kind="cite", column="cite")
        bucket.set_bindings(table, {**rel.bindings, **bindings})
    failed, error = check_summary(rel)
    if failed:
        result.update(failed=failed, error=error)
    output = rel.for_inputs(over) if tabular else filter_files(rel, files)
    rows = result["rows"] = int(output.count())
    if category:
        return result, output
    if tabular and not multi:
        matched, missing = match_counts(output, fields, total, rows)
        result.update(open_table=src, matched=matched, missing=missing, missing_col=fields[0] if len(fields) == 1 else None)
        if enrich:
            message = f"{matched} of {total} rows populated" + (f" ({missing} missing)" if missing else "")
            return dict(result, open_view="table", message=message)
    if not rows:
        result["message"] = "No matching fields extracted. There are no new rows or citations to show."
    elif not output.filter(" OR ".join(f"{quote_ident(c)} IS NOT NULL" for c in fields)).limit(1).count():
        result["message"] = "No matching fields extracted. All requested fields are null."
    return result
