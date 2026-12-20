"""Send distinct addresses to a geocoder and map the selected rows."""
import os

import laceleaf
import laceleaf_tools
from marquis._action_runner import report_progress
from marquis.actions.helpers import (
    geocode_cache_name,
    new_output,
    progress_callback,
    scoped_table,
)
from marquis.bucket_ops import (
    normalized_address,
    quote_ident,
    review_key,
    table_role,
)
from laceleaf.errors import LaceleafError

TITLE = "Geocode addresses"
_KEYLESS_ALTERNATIVES = [
    {"provider": "photon", "label": "Photon (no API key)", "needs_key": False},
    {"provider": "nominatim", "label": "Nominatim (no API key)", "needs_key": False},
]
PARAMS = [
    {"name": "table", "type": "table", "supports_scope": True, "label": "Table", "required": True},
    {"name": "address_column", "type": "column", "from": "table", "label": "Address column", "required": True},
    {"name": "output_table", "type": "text", "label": "Output table", "placeholder": "Auto: <table>_geocoded"},
    {
        "name": "provider",
        "type": "select",
        "label": "Provider",
        "default": "geocodio",
        "options": [
            {"value": "geocodio", "label": "Geocodio (API key)"},
            {"value": "mapbox", "label": "Mapbox (permanent storage, API key)"},
            {"value": "google", "label": "Google Maps (API key)"},
            {"value": "opencage", "label": "OpenCage (API key)"},
            {"value": "here", "label": "HERE (API key)"},
            {"value": "photon", "label": "Photon (no key)"},
            {"value": "nominatim", "label": "Nominatim (self-hosted URL recommended)"},
        ],
    },
    {
        "name": "api_key",
        "type": "secret",
        "label": "Provider API key",
        "when": {"provider": ["geocodio", "mapbox", "google", "opencage", "here"]},
        "env_by": {
            "provider": {
                "geocodio": "GEOCODIO_API_KEY",
                "mapbox": "MAPBOX_API_KEY",
                "google": "GOOGLE_MAPS_API_KEY",
                "opencage": "OPENCAGE_API_KEY",
                "here": "HERE_API_KEY",
            }
        },
    },
    {
        "name": "base_url",
        "type": "text",
        "label": "Custom geocoder URL",
        "when": {"provider": ["nominatim", "photon"]},
        "placeholder": "http://localhost:8080 (optional)",
    },
]

_PROVIDER_ENV = next(p["env_by"]["provider"] for p in PARAMS if p["name"] == "api_key")


def _source_fields(source, columns, *, skip_layer_key=False):
    # The map always consumes the newest coordinates. Preserve existing fields
    # even when a previous run already created an original_ alias.
    taken = {name.casefold() for name in columns}
    fields = []
    types = {}
    dtypes = dict(zip(source.columns, source.types))
    citations = set(source.cite_columns)
    for name in columns:
        if name == "unit_ref" or (skip_layer_key and name == "key"):
            continue
        alias = name
        field = f"t.{quote_ident(name)}"
        if name.casefold() in {"point", "source_ref", "geocode_status"}:
            alias = "original_" + name
            while alias.casefold() in taken:
                alias = "original_" + alias
            taken.add(alias.casefold())
            field += f" AS {quote_ident(alias)}"
        fields.append(field)
        # SQL projections retain encoded strings but lose citation metadata.
        if name in citations:
            types[alias] = list[laceleaf.Citation] if str(dtypes[name]).endswith("[]") else laceleaf.Citation
    return ", ".join(fields), types


def run(bucket, params):
    table, column = params["table"], params["address_column"]
    provider = (params.get("provider") or "geocodio").strip().lower() or "geocodio"
    if "api_key" in params and params.get("api_key") is not None and str(params.get("api_key")).strip():
        if provider not in _PROVIDER_ENV:
            raise LaceleafError("invalid_argument", f"Provider {provider!r} does not accept an api_key parameter.")
        raise LaceleafError(
            "invalid_argument",
            f"Do not pass api_key in params; save {_PROVIDER_ENV[provider]} via the API keys modal instead.",
        )

    rows = scoped_table(bucket, table, params.get("review", "all"))
    if column not in rows.columns:
        raise ValueError(f"Select an address column (column {column!r} not in {table!r})")

    env_var = _PROVIDER_ENV.get(provider)
    if env_var and not os.environ.get(env_var, "").strip():
        missing = dict(env_var=env_var, provider=provider, alternatives=list(_KEYLESS_ALTERNATIVES),
                       reason=f"Geocoding with {provider} requires {env_var}.")
        return dict(missing_secret=missing, source_table=table, address_column=column, provider=provider)

    output = new_output(bucket, params, table + "_geocoded")
    base = (params.get("base_url") or "").strip().rstrip("/")
    options = params.get("options") or {}
    tool = laceleaf_tools.geocode(provider=provider, field="normalized_address", base_url=base, options=options)
    cache = geocode_cache_name(provider, base, options)
    normalized = normalized_address(f"t.{quote_ident(column)}")
    distinct = bucket.sql(
        f"SELECT DISTINCT {normalized} AS normalized_address FROM selected_rows t "
        f"WHERE {normalized} <> ''",
        tables={"selected_rows": rows},
    )
    distinct_count = int(distinct.count())
    target = dict(source_table=table, columns=["point", "geocode_status"], mode="geocoded")
    report_progress(dict(target, phase="geocode", done=0, total=distinct_count, layer=output,
                         label=f"Geocode {column} ({provider})", cache_table=cache, join_col=column))

    failed = done = 0
    if distinct_count:
        bucket.add_table("geocode_addresses", distinct, key="normalized_address")
        selected = bucket.sql(
            "SELECT a.* FROM geocode_addresses a SEMI JOIN requested USING(normalized_address)",
            tables={"requested": distinct},
        )
        hits = bucket.run(tool, over=selected, into=cache, on_progress=progress_callback("geocode"))
        failed, done = hits.summary.failed, hits.summary.processed
        if hits.summary.stopped:
            raise ValueError(hits.summary.stop_reason or "Geocoding stopped")
        lookup = quote_ident(cache)
    else:
        lookup = "(SELECT NULL::VARCHAR normalized_address, NULL::STRUCT(lat DOUBLE, lon DOUBLE) point, NULL::VARCHAR geocode_status WHERE false)"
    src_meta_kind = bucket.names().get(table, "table")
    skip_layer_key = table_role(table, src_meta_kind) == "layer" and "key" not in bucket[table].key_columns
    fields, types = _source_fields(bucket[table], rows.columns, skip_layer_key=skip_layer_key)
    sql = f"""SELECT t.{quote_ident(review_key(bucket[table]))} AS source_ref, c.point,
        CASE WHEN coalesce({normalized}, '')='' THEN 'empty' ELSE coalesce(c.geocode_status,'error') END geocode_status,
        {fields}
        FROM selected_rows t LEFT JOIN {lookup} c ON {normalized}=c.normalized_address"""
    result = bucket.sql(sql, tables={"selected_rows": rows})
    bindings = {
        "geo": {"kind": "geo", "column": "point"},
        "source": {"kind": "ref", "ref": "source_ref", "to": f"{table}.{review_key(bucket[table])}"},
    }
    if types:
        bindings["cite"] = dict(kind="cite", column="cite" if "cite" in types else next(iter(types)))
    written = bucket.add_table(output, result, bindings=bindings, types=types or None)
    total_rows = int(written.count())
    matched = int(written.filter("point IS NOT NULL").count()) if total_rows else 0
    missing = max(0, total_rows - matched)
    message = f"{matched} of {total_rows} rows geocoded" + (f" ({missing} missing)" if missing else "")
    return dict(target, table=output, open_table=output, open_view="map", rows=total_rows, matched=matched,
                missing=missing, missing_col="point", failed=failed, lookups=done, message=message)
