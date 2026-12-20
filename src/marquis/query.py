"""Shared JSON encoding, table classification, and Laceleaf bucket operations."""
from __future__ import annotations

import copy
import csv
import io
import json
import math
import re
import tempfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import laceleaf

from marquis.store import overlay_columns

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_SYSTEM_TABLE_NAMES = frozenset({"files", "geocode_addresses", "review_flags", "pages", "page_text"})
_RESERVED_TABLE_NAMES = _SYSTEM_TABLE_NAMES | {"transcripts"}
_STATS_CACHE_MAX = 128


def _non_finite_str(val: float) -> str:
    if math.isnan(val):
        return "NaN"
    return "Infinity" if val > 0 else "-Infinity"


def whole_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fit tool pages to the existing history budget, always returning at least one complete row."""
    used = 0
    for i, row in enumerate(rows):
        used += len(json_dumps(row))
        if i and used > 64_000:
            return rows[:i]
    return rows


def to_jsonable(val: Any) -> Any:
    """Convert Laceleaf/Python values into plain JSON-serializable structures."""
    if val is None or isinstance(val, (bool, int)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else _non_finite_str(val)
    if isinstance(val, Mapping):
        return {str(k): to_jsonable(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [to_jsonable(v) for v in val]
    return val if isinstance(val, str) else json_default(val)


def json_default(obj: Any) -> Any:
    if isinstance(obj, laceleaf.Citation):
        return obj.ref
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        f = float(obj)
        return f if math.isfinite(f) else _non_finite_str(f)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return f"<{len(obj)} bytes>"
    return str(obj)


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), default=json_default)


def check_ident(val: Any, label: str = "identifier") -> str:
    if not isinstance(val, str) or not _IDENT_RE.match(val):
        raise ValueError(f"invalid {label}: {val!r}")
    return val


def table_role(name: str, kind: str) -> Literal["system", "layer", "table"]:
    """Classify a bucket relation as 'system', 'layer', or 'table'."""
    if name in _SYSTEM_TABLE_NAMES or name.startswith("page_text_") or name.startswith("_"):
        return "system"
    if name == "transcripts" or kind == "layer":
        return "layer"
    return "table"


def is_reserved_table_name(name: str) -> bool:
    """Return True if a table name collides with app-owned system/layer names."""
    return name in _RESERVED_TABLE_NAMES or name.startswith("page_text") or name.startswith("_")


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def normalized_address(expr):
    return rf"lower(trim(regexp_replace(CAST({expr} AS VARCHAR), '\s+', ' ', 'g')))"


def review_key(rel):
    return "unit_ref" if "unit_ref" in rel.columns else next(iter(rel.key_columns), rel.columns[0])


def _review_predicate(review, status_expr, params):
    if review == "all":
        return ""
    if review not in ("verified", "flagged", "unflagged"):
        raise ValueError("Unknown review filter")
    params.append("flagged" if review == "unflagged" else review)
    op = "!=" if review == "unflagged" else "="
    return f"{status_expr} {op} ?"


def _latest_join(table, alias, column, source_expr, columns):
    order = quote_ident("unit_ref") if "unit_ref" in columns else "1"
    key = quote_ident(column)
    return (
        f" LEFT JOIN (SELECT * FROM {quote_ident(table)} "
        f"QUALIFY row_number() OVER (PARTITION BY {key} ORDER BY {order} DESC) = 1"
        f") AS {alias} ON CAST({source_expr} AS VARCHAR) = CAST({alias}.{key} AS VARCHAR)"
    )


def review_source(name, names, key, review):
    """Shared row scope for Table, CSV and project actions."""
    source = f" FROM {quote_ident(name)} AS t"
    params = []
    status_expr = note_expr = "''"
    if "review_flags" in names and name != "review_flags":
        source += (f" LEFT JOIN review_flags AS rf ON rf.table_name = ? "
                   f"AND rf.record_id = CAST(t.{quote_ident(key)} AS VARCHAR)")
        params.append(name)
        status_expr, note_expr = "coalesce(rf.status, '')", "coalesce(rf.note, '')"
    if predicate := _review_predicate(review, status_expr, params):
        source += f" WHERE {predicate}"
    return source, params, status_expr, note_expr


def _project(rel, columns):
    return rel if len(columns) == len(rel.columns) else rel.project(", ".join(map(quote_ident, columns)))


def _csv_values(row):
    return [json.dumps(to_jsonable(v), ensure_ascii=False, separators=(",", ":"))
            if isinstance(v, (dict, list)) else v for v in row.values()]


def _sorted_csv(reader, directory, direction):
    """Sort only the two trailing keys and byte positions, even for book-length cells."""
    import pyarrow as pa
    from laceleaf import duck

    with (reader, tempfile.TemporaryDirectory(dir=directory) as scratch,
        tempfile.TemporaryFile(dir=scratch) as payload,
        duck.connect(config={"temp_directory": scratch}) as con):
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(reader.schema.names[:-2])
        header = buf.getvalue().encode("utf-8-sig")
        schema = pa.schema([("sort_key", reader.schema.types[-2]), ("tie", reader.schema.types[-1]),
                            ("pos", pa.int64()), ("size", pa.int64())])

        def positions():
            for batch in reader:
                offsets, sizes = [], []
                for row in batch.select(range(batch.num_columns - 2)).to_pylist():
                    buf.seek(0)
                    buf.truncate()
                    writer.writerow(_csv_values(row))
                    offsets.append(payload.tell())
                    sizes.append(payload.write(buf.getvalue().encode()))
                yield pa.record_batch([batch.column(-2), batch.column(-1), pa.array(offsets), pa.array(sizes)],
                                      schema=schema)

        con.register("positions", pa.RecordBatchReader.from_batches(schema, positions()))
        result = con.execute(f"SELECT pos, size FROM positions ORDER BY sort_key {direction}, tie")
        yield header
        chunk = bytearray()
        while rows := result.fetchmany(2048):
            for pos, size in rows:
                payload.seek(pos)
                chunk.extend(payload.read(size))
                if len(chunk) >= 128 * 1024:
                    yield bytes(chunk)
                    chunk.clear()
        if chunk:
            yield bytes(chunk)


def _csv_batches(reader):
    with reader:
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(reader.schema.names)
        yield buf.getvalue().encode("utf-8-sig")
        buf.seek(0)
        buf.truncate()
        for batch in reader:
            for row in batch.to_pylist():
                writer.writerow(_csv_values(row))
                if buf.tell() >= 128 * 1024:
                    yield buf.getvalue().encode("utf-8")
                    buf.seek(0)
                    buf.truncate()
        if buf.tell():
            yield buf.getvalue().encode("utf-8")


def _field_meta(entry, col):
    spec = entry.get("spec")
    if not spec:
        return {}
    field = spec["schema"].get(col, {})
    info = dict(field) if isinstance(field, Mapping) else {"type": field}
    info.setdefault("type", "str")
    info.setdefault("description", "")
    params = spec["action_params"]
    output_key = "output_table" if spec["action"] == "enrich" else "table"
    params = {**params, output_key: entry["layer_name"]}
    return {**info, "action": spec["action"], "action_params": params}


def _is_point(dtype):
    return dtype == "STRUCT(lat DOUBLE, lon DOUBLE)"


def _column_type(dtype):
    if dtype == "VARCHAR[]":
        return "list"
    if dtype == "BOOLEAN":
        return "boolean"
    if dtype == "DATE" or dtype.startswith("TIMESTAMP"):
        return "date"
    if dtype.startswith("DECIMAL") or dtype in {
        "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
        "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE",
    }:
        return "numeric"
    return "text"


def _blank(expr, kind):
    empty = f"len({expr}) = 0" if kind == "list" else f"trim(CAST({expr} AS VARCHAR)) = ''"
    return f"({expr} IS NULL OR {empty})"


def _bound(value, dtype, kind):
    if kind == "date":
        return date.fromisoformat(value) if dtype == "DATE" else datetime.fromisoformat(value)
    if kind == "numeric":
        number = float(value)
        if math.isfinite(number):
            return int(value) if re.fullmatch(r"[+-]?\d+", value) else number
    raise ValueError(f"Invalid range bound {value!r} for {dtype}")


def _table_filters(query, expressions, types, kinds, facet, params):
    """Build the same scope for rows, field counts and export. A facet omits its own predicates."""
    def items(key):
        if hasattr(query, "getlist"):
            return query.getlist(key)
        return [query[key]] if key in query else []

    def check(col):
        if col not in kinds:
            raise ValueError(f"Unknown filter column: {col}")

    clauses = []
    scope = query.get("q_col")
    if scope:
        check(scope)
    if term := query.get("q"):
        matches = []
        for col in [scope] if scope else kinds:
            expr = expressions[col]
            text = f"array_to_string({expr}, ' ')" if kinds[col] == "list" else f"CAST({expr} AS VARCHAR)"
            matches.append(f"contains(lower({text}), lower(?))")
            params.append(term)
        clauses.append("(" + " OR ".join(matches or ["FALSE"]) + ")")

    if missing := (query.get("missing") or "").strip():
        check(missing)
        if missing != facet:
            clauses.append(_blank(expressions[missing], kinds[missing]))

    blanks = set(items("blank"))
    for col in blanks:
        check(col)
    selected = {}
    bounds = {}
    for key in ("filter", "min", "max"):
        for item in items(key):
            col, sep, value = item.partition(":")
            if not sep:
                raise ValueError(f"Expected column:value for {key}")
            if key != "filter" or col not in expressions:
                check(col)
            if key == "filter":
                selected.setdefault(col, []).append(value)
            else:
                op = ">=" if key == "min" else "<="
                bounds.setdefault(col, []).append((op, _bound(value, types[col], kinds[col])))

    for col in (selected.keys() | bounds.keys() | blanks) - {facet}:
        expr, kind = expressions[col], kinds.get(col, "text")
        tests = []
        if col in selected:
            choices = "list_transform(?, lambda x: lower(x))"
            if kind == "list":
                tests.append(f"list_has_any(list_transform({expr}, lambda x: lower(x)), {choices})")
            else:
                tests.append(f"list_contains({choices}, lower(CAST({expr} AS VARCHAR)))")
            params.append(selected[col])
        for op, bound in bounds.get(col, []):
            tests.append(f"{expr} {op} ?")
            params.append(bound)
        alternatives = [" AND ".join(tests)] if tests else []
        if col in blanks:
            alternatives.append(_blank(expr, kind))
        clauses.append("(" + " OR ".join(alternatives) + ")")
    return clauses


def _histogram(bucket, source, params, expr, low, high):
    """Half-open bins except for the inclusive last endpoint. Only aggregate counts leave DuckDB."""
    if low is None:
        return None
    span = high - low
    n = 1 if low == high else 12
    if type(low) is date:
        # Date inputs have day precision. Include the whole last day when dividing the interval.
        days = span.days + 1
        n = min(n, days)
        cuts = [date.fromordinal(low.toordinal() + days * i // n) for i in range(1, n)]
    else:
        cuts = [low + span * i / n for i in range(1, n)]
    edges = [low, *cuts, high]
    cases = " ".join(f"WHEN x < ? THEN {i}" for i in range(len(cuts)))
    index = f"CASE {cases} ELSE {n - 1} END" if cuts else "0"
    sql = f"SELECT {index} AS bin_id, count(*) FROM (SELECT {expr} AS x{source}) bins WHERE x IS NOT NULL GROUP BY 1"
    counts = dict(bucket.sql(sql, params=[*cuts, *params] or None).fetchall())
    return to_jsonable(dict(min=low, max=high, bins=[
        dict(lo=edges[i], hi=edges[i+1], count=counts.get(i, 0)) for i in range(n)
    ]))


def _facet_data(bucket, source, params, key, expr, kind, choices, offset):
    ranged = kind in ("numeric", "date")
    stats = f"count(*) FILTER (WHERE {_blank(expr, kind)})"
    if ranged:
        # Non-finite values remain searchable but cannot be slider endpoints.
        finite = f"CASE WHEN isfinite({expr}) THEN {expr} END"
        stats += f", min({finite}), max({finite})"
    blank_count, *limits = bucket.sql("SELECT " + stats + source, params=params or None).fetchone()
    result = dict(column_type=kind, blank_count=blank_count)
    if ranged:
        result["histogram"] = _histogram(bucket, source, params, finite, *limits)

    # Count a list item only once per row, even with different casing.
    if kind == "list":
        items = f"SELECT t.{quote_ident(key)} AS row_key, unnest({expr}) AS v" + source
        items = f"SELECT min(v) AS v FROM ({items}) GROUP BY row_key, lower(v)"
    else:
        items = f"SELECT CAST({expr} AS VARCHAR) AS v" + source
    counts = f"""SELECT min(v) AS val, count(*) AS hits FROM ({items})
                 WHERE v IS NOT NULL AND trim(v) <> '' GROUP BY lower(v)"""
    if choices:
        page = """SELECT choice AS val, coalesce(c.hits, 0) AS hits, pos
                  FROM unnest(?::VARCHAR[]) WITH ORDINALITY AS labels(choice, pos)
                  LEFT JOIN counts c ON lower(choice) = lower(c.val) WHERE trim(choice) <> ''"""
        params = [*params, choices]
        order = "pos"
    else:
        page = f"SELECT * FROM counts ORDER BY hits DESC, val LIMIT 50 OFFSET {offset}"
        order = "hits DESC, val"
    sql = f"""WITH counts AS ({counts})
              SELECT val, hits, total FROM (SELECT count(*) AS total FROM counts) totals
              LEFT JOIN ({page}) page ON true ORDER BY {order}"""
    rows = bucket.sql(sql, params=params or None).fetchall()
    total = rows[0][2]
    return dict(result, distinct_count=total, has_more=not choices and offset + 50 < total,
                values=[dict(value=v, count=count) for v, count, _ in rows if v is not None])


class Query:
    def _get_derived_entries(self, override):
        raw = override if override is not None else (
            self.derived_layers(None) if callable(self.derived_layers) else ()
        )
        return [entry for entry in raw or () if isinstance(entry, Mapping)]

    def _resolve_derived(
        self,
        name: str,
        rel: Any,
        names: Mapping[str, str],
        key: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> tuple[list[str], list[str], dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, str]]:
        """Build deduplicated LEFT JOINs and column expressions for derived layers on ``name``."""
        native_cols = set(rel.columns)
        joins, expressions, types, meta, citations = [], {}, {}, {}, {}
        overlays = [e for e in entries if e.get("layer_name") and e["layer_name"] != name and e.get("columns")]
        for idx, (entry, fields) in enumerate(zip(overlays, overlay_columns(overlays, native_cols))):
            if not fields:
                continue
            layer, cache = entry["layer_name"], entry.get("cache_table")
            mode = entry.get("mode") or "extracted"
            alias = f"_drv_{idx}"
            joined = {}

            def join(table, ref, expr):
                relation = self.bucket[table]
                if ref in relation.columns:
                    joins.append(_latest_join(table, alias, ref, expr, set(relation.columns)))
                    joined.update(zip(relation.columns, map(str, relation.types)))

            if layer in names and layer != cache and not layer.startswith("_"):
                if "unit_ref" in native_cols:
                    join(layer, "input_unit_ref", "t.unit_ref")
                if not joined:
                    join(layer, "source_ref", f"t.{quote_ident(key)}")
            elif cache in names and (column := entry.get("join_col")):
                address = f"t.{quote_ident(column)}" if column in native_cols else expressions.get(column)
                if address:
                    join(cache, "normalized_address", normalized_address(address))

            for col in fields:
                expressions[col] = f"{alias}.{quote_ident(col)}" if col in joined else "NULL::VARCHAR"
                types[col] = joined.get(col, "VARCHAR")
                if col in joined and mode == "extracted" and "cite" in joined:
                    citations[col] = f"{alias}.cite"
                meta[col] = dict(_field_meta(entry, col), derived=True, mode=mode,
                                 status=entry.get("status") or "ready", layer=layer)
        return joins, list(expressions), expressions, types, meta, citations

    def head_revision(self) -> int:
        with self.lock:
            return self.bucket.revision

    def table_stats(self, name: str) -> dict[str, Any]:
        """Compute bounded, revision-cached compact per-column stats for one table, layer, or view."""
        with self.lock:
            rev = self.bucket.revision
            cache_key = (rev, name)
            if cache_key in self._stats_cache:
                self._stats_cache.move_to_end(cache_key)
                return copy.deepcopy(self._stats_cache[cache_key])

            names = self.bucket.names()
            if name not in names:
                raise KeyError(f"unknown table: {name!r}")
            kind = names[name]
            rel = self.bucket[name]
            cols = list(rel.columns)
            types = list(rel.types)
            key_columns = list(rel.key_columns)
            preview = cols[:50]

        from .table_stats import compute_table_stats

        result = compute_table_stats(self.bucket, name, kind, cols, types, key_columns, preview, rev)

        with self.lock:
            if self.bucket.revision == rev:
                self._stats_cache[cache_key] = copy.deepcopy(result)
                self._stats_cache.move_to_end(cache_key)
                while len(self._stats_cache) > _STATS_CACHE_MAX:
                    self._stats_cache.popitem(last=False)
        return result

    def list_tables(
        self,
        *,
        typed_preview: bool = False,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """List all bucket relations with metadata only (zero SQL scans)."""
        out: dict[str, dict[str, Any]] = {}
        all_derived = self._get_derived_entries(derived_layers)
        by_source: dict[str, list[Mapping[str, Any]]] = {}
        for item in all_derived:
            src = item.get("source_table")
            if isinstance(src, str) and src:
                by_source.setdefault(src, []).append(item)
        with self.lock:
            names = self.bucket.names()
            for name, kind in sorted(names.items()):
                rel = self.bucket[name]
                cols = list(rel.columns)
                types = [str(t) for t in rel.types]
                column_meta: dict[str, dict[str, Any]] = {}
                if src_entries := by_source.get(name):
                    _, _, _, _, dmeta, _ = self._resolve_derived(name, rel, names, review_key(rel), src_entries)
                    column_meta = dmeta
                preview = cols[:50] if typed_preview else cols
                entry: dict[str, Any] = {
                    "kind": kind,
                    "role": table_role(name, kind),
                    "key_columns": list(rel.key_columns),
                    "key": review_key(rel),
                    "bindings": rel.bindings,
                    "cite_columns": list(rel.cite_columns),
                    "point_columns": [c for c, dtype in zip(cols, types) if _is_point(dtype)],
                    "columns": (
                        [{"name": c, "type": t} for c, t in zip(preview, types)]
                        if typed_preview
                        else preview
                    ),
                    "column_count": len(cols),
                    "columns_truncated": len(cols) > len(preview),
                }
                if column_meta:
                    entry["column_meta"] = column_meta
                out[name] = entry
        return out

    def inspect_workspace(
        self,
        actions: list[dict[str, Any]],
        jobs: list[dict[str, Any]],
        ui_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return metadata-only workspace snapshot (tables, actions, jobs, and ui_context)."""
        return {
            "tables": self.list_tables(typed_preview=True),
            "actions": list(actions),
            "jobs": list(jobs),
            "ui_context": dict(ui_context) if isinstance(ui_context, Mapping) else {},
        }

    def inspect_columns(self, name: str, q: str = "", offset: int = 0, limit: int = 50) -> dict[str, Any]:
        with self.lock:
            rel = self.bucket[name]
            cols = [{"name": c, "type": str(t)} for c, t in zip(rel.columns, rel.types) if q.casefold() in c.casefold()]
            offset, limit = max(0, offset), min(100, max(1, limit))
            return {"columns": cols[offset:offset+limit], "total": len(cols), "offset": offset,
                    "has_more": offset + limit < len(cols)}

    def run_sql(self, sql: str, params: Any = None, *, preview_rows: int | None = None,
                offset: int = 0, col_offset: int = 0) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("sql requires a non-empty query string")
        with self.lock:
            rel = self.bucket.sql(sql, params=params)
            if preview_rows is None:
                return {"columns": list(rel.columns), "rows": rel.to_records(citations=False)}
            total = int(rel.count())
            offset, col_offset = max(0, offset), max(0, col_offset)
            columns = rel.columns[col_offset:col_offset + 50]
            rows = (_project(rel, columns).limit(preview_rows, offset).to_records(citations=False)
                    if columns else [])
            rows = whole_rows(rows)
            more = bool(rows) and offset + len(rows) < total
            return {"columns": columns, "rows": rows, "total_rows": total,
                    "next_offset": offset + len(rows) if more else None, "column_count": len(rel.columns),
                    "offset": offset, "col_offset": col_offset, "truncated": more,
                    "columns_truncated": col_offset + len(columns) < len(rel.columns)}

    def _table_filter_context(
        self,
        name: str,
        query: Mapping[str, str],
        *,
        export: bool = False,
        facet: str | None = None,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Resolve table metadata, derived LEFT JOINs, review join, and shared WHERE predicates."""
        names = self.bucket.names()
        if name not in names:
            raise KeyError(f"Unknown table: {name}")
        rel = self.bucket[name]
        cols = list(rel.columns)
        col_set = set(cols)
        layer = table_role(name, names[name]) == "layer"
        key = review_key(rel)
        citations = set(rel.cite_columns)
        entries = self._get_derived_entries(derived_layers)
        hide_geocode_ref = any(
            e.get("mode") == "geocoded" and e.get("layer_name") == name
            for e in entries
        )
        native_visible = [
            c for c in cols
            if c not in {"unit_ref", "input_unit_ref", "cite"}
            and not (hide_geocode_ref and c == "source_ref")
            and not (layer and c == "key")
            and not c.startswith("_")
            and c not in citations
            and not c.endswith("_cite")
        ]

        src_entries = [e for e in entries if e.get("source_table") == name]
        drv_joins, drv_cols, drv_expr, drv_types, column_meta, drv_cite_expr = self._resolve_derived(
            name, rel, names, key, src_entries,
        )
        visible = [*native_visible, *drv_cols]
        types = dict(zip(cols, map(str, rel.types)))
        types.update(drv_types)
        col_expr: dict[str, str] = {c: f"t.{quote_ident(c)}" for c in cols}
        col_expr.update(drv_expr)

        review = query.get("review", "all")
        base_from, params, status_expr, note_expr = review_source(name, names, key, "all")
        source = base_from + "".join(drv_joins)

        where_clauses: list[str] = []
        if predicate := _review_predicate(review, status_expr, params):
            where_clauses.append(predicate)

        selection = query.get("selection") if not export else None
        if selection is not None:
            # Keyed table rewrites advance the final .revision. Only UI
            # selections follow edits. Ref filters and citations stay exact.
            expr = col_expr[key]
            if (key == "unit_ref" and names[name] == "table" and rel.key_columns
                    and re.fullmatch(re.escape(name) + r":[0-9]+[.][0-9]+", selection)):
                where_clauses.append(f"starts_with({expr}, ?)")
                params.append(selection.rpartition(".")[0] + ".")
            else:
                where_clauses.append(f"{expr} = ?")
                params.append(selection)

        kinds = {c: _column_type(types[c]) for c in visible}
        where_clauses.extend(_table_filters(query, col_expr, types, kinds, facet, params))
        if where_clauses:
            source += " WHERE " + " AND ".join(where_clauses)

        return {
            "names": names,
            "rel": rel,
            "cols": cols,
            "col_set": col_set,
            "key": key,
            "citations": citations,
            "entries": entries,
            "native_visible": native_visible,
            "drv_cols": drv_cols,
            "drv_expr": drv_expr,
            "drv_cite_expr": drv_cite_expr,
            "column_meta": column_meta,
            "visible": visible,
            "types": types,
            "col_expr": col_expr,
            "kinds": kinds,
            "source": source,
            "params": params,
            "status_expr": status_expr,
            "note_expr": note_expr,
            "where_clauses": where_clauses,
        }

    def _filtered_map_source(
        self,
        name: str,
        query: Mapping[str, str],
        *,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[str | None, tuple[Any, ...]]:
        ctx = self._table_filter_context(name, query, export=False, facet=None, derived_layers=derived_layers)
        if not ctx["where_clauses"]:
            return None, ()
        return f"SELECT t.*{ctx['source']}", tuple(ctx["params"])

    def table_map_meta(
        self,
        name: str,
        query: Mapping[str, str],
        *,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return tile metadata for ``name`` using the same filter semantics as ``table_data``."""
        from laceleaf.ui.map_tiles import map_meta

        with self.lock:
            source_sql, source_params = self._filtered_map_source(name, query, derived_layers=derived_layers)
            return map_meta(
                self.bucket,
                name,
                label_col=query.get("label") or None,
                point_col=query.get("point") or None,
                source_sql=source_sql,
                source_params=source_params,
            )

    def table_map_tile(
        self,
        name: str,
        z: int,
        x: int,
        y: int,
        query: Mapping[str, str],
        *,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[bytes, bool]:
        """Return ``(mvt_bytes, immutable)`` for ``name`` using the same filter semantics as ``table_data``."""
        from laceleaf.ui.map_tiles import map_tile

        with self.lock:
            source_sql, source_params = self._filtered_map_source(name, query, derived_layers=derived_layers)
            return map_tile(
                self.bucket,
                name,
                z,
                x,
                y,
                label_col=query.get("label") or None,
                point_col=query.get("point") or None,
                requested_version=query.get("v") or None,
                source_sql=source_sql,
                source_params=source_params,
            )

    def table_map_points(
        self,
        name: str,
        query: Mapping[str, str],
        *,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return paged rows at ``(lat, lon)`` for ``name`` using the same filter semantics as ``table_data``."""
        from laceleaf.ui.map_tiles import map_points

        raw_lat = query.get("lat")
        raw_lon = query.get("lon")
        if raw_lat is None or raw_lat == "" or raw_lon is None or raw_lon == "":
            raise ValueError("lat and lon query parameters are required")
        try:
            lat = float(raw_lat)
            lon = float(raw_lon)
            offset = int(query.get("offset") or 0)
            limit = int(query.get("limit") or 100)
        except ValueError:
            raise ValueError("lat/lon/offset/limit must be numeric") from None

        with self.lock:
            source_sql, source_params = self._filtered_map_source(name, query, derived_layers=derived_layers)
            return map_points(
                self.bucket,
                name,
                lat,
                lon,
                offset=offset,
                limit=limit,
                label_col=query.get("label") or None,
                point_col=query.get("point") or None,
                source_sql=source_sql,
                source_params=source_params,
            )

    def table_data(
        self,
        name: str,
        query: Mapping[str, str],
        *,
        export: bool = False,
        derived_layers: Sequence[Mapping[str, Any]] | None = None,
    ):
        """Use the same projection, derived-column joins, review join and sort for previews and downloads."""
        with self.lock:
            facet = None if export else query.get("values")
            ctx = self._table_filter_context(name, query, export=export, facet=facet, derived_layers=derived_layers)
            names = ctx["names"]
            rel = ctx["rel"]
            cols = ctx["cols"]
            col_set = ctx["col_set"]
            key = ctx["key"]
            citations = ctx["citations"]
            entries = ctx["entries"]
            native_visible = ctx["native_visible"]
            drv_cols = ctx["drv_cols"]
            drv_expr = ctx["drv_expr"]
            drv_cite_expr = ctx["drv_cite_expr"]
            column_meta = ctx["column_meta"]
            visible = ctx["visible"]
            types = ctx["types"]
            col_expr = ctx["col_expr"]
            kinds = ctx["kinds"]
            source = ctx["source"]
            params = ctx["params"]
            status_expr = ctx["status_expr"]
            note_expr = ctx["note_expr"]
            where_clauses = ctx["where_clauses"]

            # Physical output columns keep the same edit settings without claiming to be overlays.
            for entry in entries:
                if entry["layer_name"] == name and entry.get("spec"):
                    for col in entry["spec"]["schema"]:
                        if col in col_set:
                            column_meta[col] = _field_meta(entry, col)
            for col in native_visible:
                if types[col] == "VARCHAR[]":
                    column_meta.setdefault(col, {})["type"] = "list[str]"

            start = max(0, int(query.get("col_offset", 0)))
            fields = visible[start:] if "col_limit" not in query else visible[start:start + max(1, int(query["col_limit"]))]
            requested = query.getlist("cols") if hasattr(query, "getlist") else []
            if requested and not export:
                fields = list(dict.fromkeys(requested))
                if any(c not in col_expr for c in fields):
                    raise ValueError("Unknown projection column")
                selected = list(dict.fromkeys([*fields, key]))
            else:
                requested = []
                selected = list(fields)
                if not export:
                    extra = (key, "cite", *rel.cite_columns, *(f"{f}_cite" for f in fields))
                    selected.extend(c for c in dict.fromkeys(extra) if c in col_set and c not in fields)

            def available(c):
                while c.casefold() in taken:
                    c = "marquis_" + c
                return c

            taken = {c.casefold() for c in [*cols, *drv_cols]}
            status, note = available("review_status"), available("review_note")

            if facet is not None:
                if facet not in kinds:
                    raise ValueError(f"Unknown values column: {facet}")
                return _facet_data(self.bucket, source, params, key, col_expr[facet], kinds[facet],
                                   column_meta.get(facet, {}).get("choices"), max(0, int(query.get("offset", 0))))

            detail = query.get("row") if not export else None
            preview = not export and detail is None and query.get("preview") == "1"
            text = [c for c in fields if c != key and c not in citations and types[c] == "VARCHAR"] if preview else []
            text_set = set(text)
            proj = []
            proj_names = []
            for c in selected:
                expr = col_expr[c]
                if export and query.get("split_points") == "1" and _is_point(types[c]):
                    for coord in ("lat", "lon"):
                        header = available(f"{c}_{coord}")
                        taken.add(header.casefold())
                        proj.append(f"({expr}).{coord} AS {quote_ident(header)}")
                        proj_names.append(header)
                    continue
                if c in drv_expr:
                    expr = f"{expr} AS {quote_ident(c)}"
                proj.append(expr)
                proj_names.append(c)
            if not export and not requested:
                for f in fields:
                    cite_col = f"{f}_cite"
                    if f in drv_cite_expr and cite_col not in col_set:
                        proj.append(f"{drv_cite_expr[f]} AS {quote_ident(cite_col)}")
                        proj_names.append(cite_col)
            if not requested:
                proj.append(f"{status_expr} AS {status}")
                proj_names.append(status)
                if not export or "review_flags" in names:
                    proj.append(f"{note_expr} AS {note}")
                    proj_names.append(note)
            total = None
            if not export and detail is None:
                total = self.bucket.sql("SELECT count(*)" + source, params=params or None).fetchone()[0]
            after = query.get("after") if not export and not query.get("sort") else None
            if detail is not None or after is not None:
                source += " AND " if where_clauses else " WHERE "
                op = "=" if detail is not None else ">"
                source += f"t.{quote_ident(key)} {op} ?"
                params.append(detail if detail is not None else after)
            sql = "SELECT " + ", ".join(proj) + source
            sort = query.get("sort") or (None if export else key)
            if sort:
                direction = query.get("dir", "asc").lower()
                if sort not in [*visible, status, note, key] or direction not in ("asc", "desc"):
                    raise ValueError("Invalid sort column or direction")
                order = quote_ident(sort) if sort in (status, note) else col_expr[sort]
                if requested and sort in (status, note):
                    order = f"CAST({status_expr if sort == status else note_expr} AS VARCHAR)"
                if export:
                    expr = status_expr if sort == status else note_expr if sort == note else order
                    sql = "SELECT " + ", ".join([*proj, expr, f"t.{quote_ident(key)}"]) + source
                    reader = self.bucket.sql(sql, params=params or None).to_arrow_reader(max(1, min(128, 65536 // len(proj))))
                    return _sorted_csv(reader, self.bucket.path, direction)
                sql += f" ORDER BY {order} {direction}"
                if sort != key:
                    sql += f", t.{quote_ident(key)}"

            if export:
                data = self.bucket.sql(sql, params=params or None)
                return _csv_batches(data.to_arrow_reader(max(1, min(128, 65536 // len(proj)))))
            offset = max(0, int(query.get("offset", 0)))
            limit = min(2000, max(1, int(query.get("limit", 500))))
            if detail is not None:
                return {"rows": self.bucket.sql(sql, params=params or None).limit(1).to_records(citations=False)}
            page_offset = 0 if after is not None else offset
            if text_set:
                # Clip display text after ORDER BY + LIMIT so wide tables don't allocate thousands of left() buffers before sorting.
                outer = ", ".join(
                    f"left({quote_ident(c)}, 401) AS {quote_ident(c)}" if c in text_set else quote_ident(c)
                    for c in proj_names
                )
                page_sql = f"SELECT {outer} FROM ({sql} LIMIT ? OFFSET ?) AS _page"
                rows = self.bucket.sql(page_sql, params=[*params, limit, page_offset]).to_records(citations=False)
            else:
                rows = self.bucket.sql(sql, params=params or None).limit(limit, page_offset).to_records(citations=False)
            out: dict[str, Any] = {
                "rows": rows,
                "columns": fields,
                "column_count": len(visible),
                "col_offset": start,
                "key_column": key,
                "review_status_column": status,
                "review_note_column": note,
                "total_rows": total,
                "column_types": kinds,
                "unfiltered_total_rows": (self.bucket.sql(f"SELECT count(*) FROM {quote_ident(name)}").fetchone()[0]
                                          if where_clauses else total),
                "offset": offset,
                "has_more": offset + limit < total,
                "column_meta": column_meta,
            }
            if preview:
                # One extra code point distinguishes clipped cells from literal ellipses.
                out["_truncated"] = []
                for row in out["rows"]:
                    clipped = [c for c in text if len(row[c] or "") > 400]
                    for c in clipped:
                        row[c] = row[c][:400] + "…"
                    out["_truncated"].append(clipped)
            if missing_col := (query.get("missing") or "").strip():
                out["missing_filter"] = missing_col
            return out

    def search(self, q: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self.search_page(q, **kwargs)["hits"]

    def search_page(self, q: str, *, limit: int = 100, offset: int = 0, **kwargs: Any) -> dict[str, Any]:
        limit, offset = min(1000, max(1, int(limit or 100))), max(0, int(offset))
        with self.lock:
            hits = self._search(q, limit=limit+1, offset=offset, **kwargs)
            page = hits[:limit]
            for hit in page:
                hit.setdefault("kind", "transcript" if hit.get("t0") is not None else "page")
            files = list({h["file"] for h in page if h.get("file")})
            if files and "files" in self.bucket.names():
                rows = self.bucket.sql(
                    "SELECT file, unit_ref, kind, has_audio FROM files WHERE file IN (SELECT unnest(?))",
                    params=[files]).to_records(citations=False)
                media = {r["file"]: r for r in rows}
                for hit in page:
                    info = media.get(hit.get("file"), {})
                    hit.update(file_unit_ref=info.get("unit_ref"), file_kind=info.get("kind"),
                               has_audio=info.get("has_audio"))
            return {"hits": page, "has_more": len(hits) > limit, "offset": offset}

    def _search(
        self,
        q: str,
        *,
        kind: str | None = None,
        file: str | Sequence[str] | None = None,
        table: str | None = None,
        col: str | None = None,
        val: str | None = None,
        where: str | None = None,
        params: Any = None,
        limit: int, offset: int,
    ) -> list[dict[str, Any]]:
        if not isinstance(q, str) or not q.strip():
            return []
        files = [file] if isinstance(file, str) else file or []
        flist = [f.strip() for f in files if isinstance(f, str) and f.strip()]
        with self.lock:
            names = self.bucket.names()
            kind = (kind or "all").strip() or "all"
            if kind in {"pages", "documents"}:
                kind = "page_text"
            elif kind in {"audio", "media"}:
                kind = "transcripts"
            requested = ("page_text", "transcripts") if kind == "all" else (kind,)
            targets = [r for r in requested if r in names]
            if not targets:
                return []

            farg: Any = flist or None
            if table and col and val is not None:
                rel = self.bucket.sql(
                    f'SELECT DISTINCT file FROM "{check_ident(table, "table")}" '
                    f'WHERE CAST("{check_ident(col, "column")}" AS VARCHAR) = ?',
                    params=[val],
                )
                if flist:
                    farg = self.bucket.sql("SELECT file FROM matches WHERE file IN (SELECT unnest(?))",
                                           tables={"matches": rel}, params=[flist])
                else:
                    farg = rel

            return self.bucket.search(
                targets[0] if len(targets) == 1 else targets, q, snippets=True, highlights=False,
                surface=True, files=farg, where=where, params=params,
            ).limit(limit, offset).to_records()
