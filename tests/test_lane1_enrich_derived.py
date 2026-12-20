"""Tests for Lane 1: derived_layer, enrich, geocode missing_secret/counts, and BucketOps derived joins."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import laceleaf
import laceleaf_tools
from laceleaf.errors import LaceleafError

from marquis.actions import BUILTINS, derived_layer
from marquis.actions.assets import enrich as enrich_action
from marquis.actions.assets import geocode as geocode_action
from marquis.actions.helpers import geocode_cache_name
from marquis.bucket_ops import BucketOps


def _make_countries_bucket(tmp_path: Path) -> laceleaf.Bucket:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    b.add_table(
        "countries",
        [
            {"Country": "Afghanistan", "Continent": "Asia"},
            {"Country": "Malta", "Continent": "Europe"},
            {"Country": "Tonga", "Continent": "Oceania"},
        ],
    )
    return b


def test_starter_actions_includes_enrich(tmp_path: Path) -> None:
    assert "enrich" in BUILTINS


def test_derived_layer_metadata() -> None:
    d_enrich = derived_layer("enrich", {"source_table": "countries", "fields": ["capital"]})
    assert d_enrich.pop("spec")["action"] == "enrich"
    assert d_enrich == {
        "source_table": "countries",
        "layer_name": "countries_capital",
        "columns": ["capital"],
        "mode": "generated",
        "cache_table": None,
        "join_col": None,
    }

    d_extract_tbl = derived_layer(
        "extract_fields",
        {"source_table": "countries", "table": "country_facts", "fields": {"capital": "str", "pop": "int"}},
    )
    assert d_extract_tbl.pop("spec")["action"] == "extract_fields"
    assert d_extract_tbl == {
        "source_table": "countries",
        "layer_name": "country_facts",
        "columns": ["capital", "pop"],
        "mode": "extracted",
        "cache_table": None,
        "join_col": None,
    }

    # Document-level extract does not overlay a source table.
    assert derived_layer("extract_fields", {"table": "parties", "fields": ["sender"]}) is None
    assert derived_layer("extract_fields", {"source_table": "page_text", "table": "parties", "fields": ["sender"]}) is None

    d_geo = derived_layer("geocode", {"table": "countries", "address_column": "Country", "provider": "nominatim"})
    assert d_geo == {
        "source_table": "countries",
        "layer_name": "countries_geocoded",
        "columns": ["point", "geocode_status"],
        "mode": "geocoded",
        "cache_table": geocode_cache_name("nominatim", "", {}),
        "join_col": "Country",
    }

    d_cls = derived_layer("classify", {"source_table": "countries", "table": "c_cls", "labels": ["a", "b"]})
    assert d_cls.pop("spec")["action"] == "classify"
    assert d_cls == {
        "source_table": "countries",
        "layer_name": "c_cls",
        "columns": ["category", "category_reason"],
        "mode": "extracted",
        "cache_table": None,
        "join_col": None,
    }


def test_geocode_missing_secret_and_rejects_inline_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    b = _make_countries_bucket(tmp_path)
    monkeypatch.delenv("GEOCODIO_API_KEY", raising=False)

    res = geocode_action.run(b, {"table": "countries", "address_column": "Country", "provider": "geocodio"})
    assert "missing_secret" in res
    ms = res["missing_secret"]
    assert ms["env_var"] == "GEOCODIO_API_KEY"
    assert ms["provider"] == "geocodio"
    alt_providers = {a["provider"] for a in ms["alternatives"]}
    assert {"photon", "nominatim"} <= alt_providers

    with pytest.raises(LaceleafError) as exc_info:
        geocode_action.run(
            b,
            {"table": "countries", "address_column": "Country", "provider": "nominatim", "api_key": "internal"},
        )
    assert exc_info.value.code == "invalid_argument"

    with pytest.raises(LaceleafError) as exc_info2:
        geocode_action.run(
            b,
            {"table": "countries", "address_column": "Country", "provider": "geocodio", "api_key": "fake"},
        )
    assert exc_info2.value.code == "invalid_argument"


def test_geocode_matched_and_missing_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    from dataclasses import replace

    pytest.importorskip("geopy")
    geo = importlib.import_module("laceleaf_tools.geo.geocode")
    monkeypatch.setattr(geo, "check_remote_url_offline", lambda *args, **kw: None)
    configure = laceleaf_tools.geocode
    monkeypatch.setattr(laceleaf_tools, "geocode", lambda **kwargs: replace(configure(**kwargs), rate_limit=None))

    def fake_single(provider: str, address: str, *args: Any):
        addr = address.strip().lower()
        if addr == "afghanistan":
            return (34.5553, 69.2075)
        if addr == "malta":
            return (35.8989, 14.5146)
        return None

    monkeypatch.setattr(geo, "_single", fake_single)
    b = _make_countries_bucket(tmp_path)
    provider = "photon"
    res = geocode_action.run(b, {"table": "countries", "address_column": "Country", "provider": provider})

    assert res["rows"] == 3
    assert res["matched"] == 2
    assert res["missing"] == 1
    assert res["missing_col"] == "point"
    assert res["source_table"] == "countries"
    assert res["open_table"] == res["table"]
    assert "2 of 3 rows geocoded (1 missing)" in res["message"]

    # Verify BucketOps hides raw source_ref on registered geocode outputs and supports live derived joins + missing= filter.
    derived = [
        {
            "source_table": "countries",
            "layer_name": res["table"],
            "columns": ["point", "geocode_status"],
            "mode": "geocoded",
            "status": "ready",
            "cache_table": geocode_cache_name(provider, "", {}),
            "join_col": "Country",
        }
    ]
    ops = BucketOps(b, derived_layers=lambda src=None: [d for d in derived if src is None or d["source_table"] == src])
    out_data = ops.table_data(res["table"], {})
    assert "source_ref" not in out_data["columns"]
    assert "point" in out_data["columns"]

    tables = ops.list_tables()
    # Physical columns stay untouched for SQL / laceleaf-map; derived metadata is exposed via column_meta.
    assert "point" not in tables["countries"]["columns"]
    assert "point" in tables[res["table"]]["columns"]
    assert tables["countries"]["column_meta"]["point"]["mode"] == "geocoded"
    assert tables["countries"]["column_meta"]["point"]["layer"] == res["table"]

    full_data = ops.table_data("countries", {})
    assert full_data["total_rows"] == 3
    assert "point" in full_data["columns"]
    assert full_data["column_meta"]["point"]["status"] == "ready"
    by_country = {r["Country"]: r for r in full_data["rows"]}
    assert by_country["Afghanistan"]["point"]["lat"] == pytest.approx(34.5553)
    assert by_country["Tonga"]["point"] is None

    missing_data = ops.table_data("countries", {"missing": "point"})
    assert missing_data["total_rows"] == 1
    assert missing_data["missing_filter"] == "point"
    assert [r["Country"] for r in missing_data["rows"]] == ["Tonga"]

    # CSV export includes derived columns and respects missing= filter.
    csv_text = b"".join(ops.table_data("countries", {"missing": "point"}, export=True)).decode("utf-8-sig")
    lines = [line.strip() for line in csv_text.splitlines() if line.strip()]
    assert "point" in lines[0]
    assert len(lines) == 2
    assert "Tonga" in lines[1]


def test_bucket_ops_populating_placeholder_and_live_geocode_cache(tmp_path: Path) -> None:
    b = _make_countries_bucket(tmp_path)
    derived = [
        {
            "source_table": "countries",
            "layer_name": "countries_capital",
            "columns": ["capital"],
            "mode": "generated",
            "status": "populating",
            "cache_table": None,
            "join_col": None,
        },
        {
            "source_table": "countries",
            "layer_name": "countries_geocoded",
            "columns": ["point", "geocode_status"],
            "mode": "geocoded",
            "status": "populating",
            "cache_table": "_geocode_live_cache",
            "join_col": "Country",
        },
    ]
    ops = BucketOps(b, derived_layers=lambda src=None: [d for d in derived if src is None or d["source_table"] == src])

    # Before any layer or cache table exists, columns still appear as null placeholders.
    data0 = ops.table_data("countries", {})
    assert "capital" in data0["columns"]
    assert "point" in data0["columns"]
    assert data0["column_meta"]["capital"] == {
        "derived": True,
        "mode": "generated",
        "status": "populating",
        "layer": "countries_capital",
    }
    assert all(r["capital"] is None and r["point"] is None for r in data0["rows"])

    # Once intermediate geocode cache commits partial lookups, countries table shows live lat/lon immediately.
    b.add_table(
        "_geocode_live_cache",
        [{"normalized_address": "afghanistan", "point": laceleaf.Point(34.5553, 69.2075), "geocode_status": "ok"}],
    )
    data1 = ops.table_data("countries", {})
    by_country = {r["Country"]: r for r in data1["rows"]}
    assert by_country["Afghanistan"]["point"]["lat"] == pytest.approx(34.5553)
    assert by_country["Malta"]["point"] is None


def test_enrich_action_and_extract_grounded_pair(tmp_path: Path) -> None:
    b = _make_countries_bucket(tmp_path)
    capitals = {"Afghanistan": "Kabul", "Malta": "Valletta"}

    def mock_extractor(system_prompt: str, user_content: str, **kwargs: Any) -> dict[str, Any]:
        is_grounded = "explicitly present" in system_prompt.lower()
        for country, cap in capitals.items():
            if country in str(user_content):
                if is_grounded:
                    # Grounded extract must omit facts not present in the row.
                    return {"found": []}
                return {"found": [{"field": "capital", "value": cap}]}
        return {"found": []}

    laceleaf_tools.register_extractor("mock_lane1_pair", mock_extractor)
    try:
        from marquis.actions.assets import extract_fields as extract_action

        ext_res = extract_action.run(
            b,
            {
                "table": "ext_capitals",
                "source_table": "countries",
                "fields": ["capital"],
                "instruction": "Extract the capital from this row.",
                "engine": "mock_lane1_pair",
            },
        )
        assert ext_res["matched"] == 0
        assert all(r["capital"] is None for r in b["ext_capitals"].rows())

        enr_res = enrich_action.run(
            b,
            {
                "source_table": "countries",
                "fields": ["capital"],
                "instruction": "Give the capital city of each country.",
                "engine": "mock_lane1_pair",
            },
        )
    finally:
        laceleaf_tools.unregister_extractor("mock_lane1_pair")

    assert enr_res["table"] == "countries_capital"
    assert enr_res["source_table"] == "countries"
    assert enr_res["open_table"] == "countries"
    assert enr_res["mode"] == "generated"
    assert enr_res["rows"] == 3
    assert enr_res["matched"] == 2
    assert enr_res["missing"] == 1
    assert enr_res["missing_col"] == "capital"

    rows = b["countries_capital"].rows()
    by_val = {r["capital"] for r in rows}
    assert by_val == {"Kabul", "Valletta", None}
    assert all(not r.get("cite") for r in rows)

    # Joined onto countries via BucketOps with sorting on derived column.
    derived = [
        {
            "source_table": "countries",
            "layer_name": "countries_capital",
            "columns": ["capital"],
            "mode": "generated",
            "status": "ready",
            "cache_table": None,
            "join_col": None,
        }
    ]
    ops = BucketOps(b, derived_layers=lambda src=None: derived if src in (None, "countries") else [])
    joined = ops.table_data("countries", {"sort": "capital", "dir": "asc"})
    assert joined["total_rows"] == 3
    by_country = {r["Country"]: r["capital"] for r in joined["rows"]}
    assert by_country == {"Afghanistan": "Kabul", "Malta": "Valletta", "Tonga": None}

    missing_cap = ops.table_data("countries", {"missing": "capital"})
    assert [r["Country"] for r in missing_cap["rows"]] == ["Tonga"]


def test_plain_csv_preserves_user_source_ref_and_key(tmp_path: Path) -> None:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    b.add_table(
        "user_csv",
        [
            {"Country": "Afghanistan", "source_ref": "report 1", "key": "foo"},
            {"Country": "Malta", "source_ref": "report 2", "key": "bar"},
        ],
    )
    ops = BucketOps(b)
    data = ops.table_data("user_csv", {})
    assert data["columns"] == ["Country", "source_ref", "key"]
    assert data["rows"][0]["source_ref"] == "report 1"
    assert data["rows"][0]["key"] == "foo"

    csv_text = b"".join(ops.table_data("user_csv", {}, export=True)).decode("utf-8-sig")
    header = csv_text.splitlines()[0].strip()
    assert header == "Country,source_ref,key,review_status"

    # Even an imported geocoded CSV with source_ref,lat,lon,geocode_status keeps source_ref when unregistered.
    b.add_table(
        "imported_geo",
        [{"name": "NY", "source_ref": "parcel-123", "lat": 40.71, "lon": -74.0, "geocode_status": "ok"}],
    )
    geo_data = ops.table_data("imported_geo", {})
    assert "source_ref" in geo_data["columns"]
    assert geo_data["rows"][0]["source_ref"] == "parcel-123"
    geo_csv = b"".join(ops.table_data("imported_geo", {}, export=True)).decode("utf-8-sig")
    assert "parcel-123" in geo_csv


def test_multi_field_enrich_omits_single_column_missing_link(tmp_path: Path) -> None:
    b = laceleaf.open(tmp_path / "bucket", create=True)
    b.add_table(
        "countries",
        [
            {"Country": "Malta", "Continent": "Europe"},
            {"Country": "Tonga", "Continent": "Oceania"},
        ],
    )

    def partial_extractor(system_prompt: str, user_content: str, **kwargs: Any) -> dict[str, Any]:
        if "Malta" in str(user_content):
            return {"found": [{"field": "currency", "value": "EUR"}]}
        return {"found": []}

    laceleaf_tools.register_extractor("mock_lane1_partial", partial_extractor)
    try:
        res = enrich_action.run(
            b,
            {
                "source_table": "countries",
                "fields": ["capital", "currency"],
                "instruction": "Give capital and currency.",
                "engine": "mock_lane1_partial",
            },
        )
    finally:
        laceleaf_tools.unregister_extractor("mock_lane1_partial")

    assert res["matched"] == 1
    assert res["missing"] == 1
    assert res["missing_col"] is None


def test_all_starter_actions_have_ast_parseable_params(tmp_path: Path) -> None:
    from marquis.jobs import _action_meta

    geo_meta = _action_meta("geocode")
    geo_names = [p["name"] for p in geo_meta["params"]]
    assert {"table", "address_column", "provider", "api_key"} <= set(geo_names)

    enr_meta = _action_meta("enrich")
    enr_names = [p["name"] for p in enr_meta["params"]]
    assert {"source_table", "fields", "instruction"} <= set(enr_names)
    assert enr_meta.get("examples")
