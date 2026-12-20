"""Column statistics computed outside the application lock on Laceleaf read cursors."""
from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from .bucket_ops import quote_ident, table_role, to_jsonable

_TABLE_SAMPLE_ROWS = 10_000
_VIEW_SAMPLE_ROWS = 1_000
_MIN_MAX_TYPE_IDS = frozenset({
    "tinyint", "smallint", "integer", "bigint", "hugeint",
    "utinyint", "usmallint", "uinteger", "ubigint", "uhugeint",
    "float", "double", "decimal",
    "date", "time", "timestamp", "timestamp with time zone",
    "timestamp_s", "timestamp_ms", "timestamp_ns",
})


def _stat_bound(val: Any) -> Any:
    """Convert a stat min/max value to strict JSON, mapping non-finite numbers to None."""
    if isinstance(val, (float, Decimal)):
        return float(val) if math.isfinite(float(val)) else None
    return to_jsonable(val)


def _metrics(col, kind):
    """Keep the SQL expression and the corresponding output name together."""
    q = quote_ident(col)
    metrics = dict(present=f"count({q})", distinct_approx=f"approx_count_distinct({q})")
    if kind in _MIN_MAX_TYPE_IDS:
        metrics.update(min=f"min({q})", max=f"max({q})")
    elif kind == "varchar":
        metrics.update(min_len=f"min(length({q}))", max_len=f"max(length({q}))", avg_len=f"avg(length({q}))")
    elif kind == "boolean":
        metrics["true_count"] = f"count(*) FILTER (WHERE {q})"
    return metrics


def compute_table_stats(bucket, name, kind, cols, types, key_columns, preview, expected_rev):
    table = quote_ident(name)
    result = dict(name=name, kind=kind, role=table_role(name, kind), key_columns=list(key_columns),
                  column_count=len(cols), columns_truncated=len(cols) > len(preview))
    columns = {c: dict(name=c, type=str(t)) for c, t in zip(preview, types)}
    metrics = {c: _metrics(c, str(getattr(t, "id", None) or t).lower()) for c, t in zip(preview, types)}

    def aggregate(fields, source, *, view_cte=None):
        expressions = [expr for c in fields for expr in metrics[c].values()]
        select = "SELECT "
        if view_cte:
            select = f"WITH {view_cte} AS MATERIALIZED ({source}) SELECT (SELECT count(*) FROM {view_cte}), "
            source = f"(SELECT * FROM {view_cte} LIMIT {_VIEW_SAMPLE_ROWS})"
        sql = f"{select}count(*), {', '.join(expressions)} FROM {source}"
        row = bucket.sql(sql).fetchone()
        if view_cte:
            probe, *row = row
            result["row_count"] = probe if probe <= _VIEW_SAMPLE_ROWS else None
            if probe > _VIEW_SAMPLE_ROWS:
                result["first_rows_only"] = row[0]
        n, *values = row
        values = iter(values)
        for c in fields:
            entry = columns[c]
            entry.update((key, _stat_bound(next(values))) for key in metrics[c])
            entry["null_count"] = n - entry.pop("present")
            if entry.get("avg_len") is not None:
                entry["avg_len"] = round(entry["avg_len"], 1)
        return n

    if kind == "view":
        limit = _VIEW_SAMPLE_ROWS
        if preview:
            cte = "__marquis_view_sample__" if name != "__marquis_view_sample__" else "__marquis_view_sample_2__"
            projection = ", ".join(map(quote_ident, preview))
            aggregate(preview, f"SELECT {projection} FROM {table} LIMIT {limit + 1}", view_cte=cte)
        else:
            n, = bucket.sql(f"SELECT count(*) FROM (SELECT 1 FROM {table} LIMIT {limit + 1})").fetchone()
            result["row_count"] = n if n <= limit else None
            if n > limit:
                result["first_rows_only"] = limit
    else:
        n, = bucket.sql(f"SELECT count(*) FROM {table}").fetchone()
        result["row_count"] = n
        sampled = [c for c in preview if n > _TABLE_SAMPLE_ROWS and "avg_len" in metrics[c]]
        full = [c for c in preview if c not in sampled]
        if n == 0:
            for c in full:
                columns[c].update({key: 0 if key in {"present", "distinct_approx", "true_count"} else None
                                   for key in metrics[c]})
                columns[c]["null_count"] = columns[c].pop("present")
        elif full:
            result["row_count"] = aggregate(full, table)
        if sampled:
            nulls = bucket.footer_null_counts(name, sampled, result["row_count"], expected_rev)
            projection = ", ".join(map(quote_ident, sampled))
            size = aggregate(sampled, f"(SELECT {projection} FROM {table} LIMIT {_TABLE_SAMPLE_ROWS})")
            result["text_sampled_rows"] = size
            for c in sampled:
                entry = columns[c]
                if c in nulls:
                    entry["null_count"] = nulls[c]
                else:
                    entry.update(nulls_in_sample=entry.pop("null_count"), null_sampled=size)
                entry.update(distinct_sampled=size, length_sampled=size)
    return dict(result, columns=list(columns.values()))
