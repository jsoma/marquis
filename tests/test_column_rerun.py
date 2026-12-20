import pytest
import laceleaf
from laceleaf.errors import LaceleafError

from marquis.actions import result_layer
from marquis.actions.assets import enrich, extract_fields as extract
from marquis.actions.helpers import parse_fields
from marquis.bucket_ops import BucketOps
from marquis.store import Store


def test_rerun_params():
    assert parse_fields(' ["a", "b"]') == parse_fields(["a", "b"])
    with pytest.raises(LaceleafError, match="JSON"):
        parse_fields('{oops')
    layer = result_layer("enrich", {"table": "docs", "columns": '{"region":{"description":"Where"}}',
                                    "instructions": "  Find region  "})
    assert layer["spec"]["action_params"] == {
        "source_table": "docs", "output_table": "docs_region",
        "instruction": "Find region", "fields": {"region": {"description": "Where"}},
    }
    layer = result_layer("extract_fields", {"source_table": "transcripts", "output_table": "topics",
                                     "fields": "topic", "prompt": "Read this"})
    assert layer["source_table"] == ""
    assert layer["spec"]["action_params"] == {
        "source_table": "transcripts", "table": "topics", "instruction": "Read this",
        "fields": {"topic": "VARCHAR"},
    }


@pytest.mark.parametrize("action", [extract, enrich])
def test_native_preflight(tmp_path, action):
    b = laceleaf.open(tmp_path / "data", create=True)
    b.add_table("docs", [{"Text": "city", "topic_CONFIDENCE": 1, "confidence": 1}])
    for fields in (["text"], ["topic"], ["topic", "other"]):
        with pytest.raises(LaceleafError, match="already has a column"):
            action.run(b, dict(source_table="docs", table="answers", include_confidence=True, fields=fields))


def test_overlay_replacement(tmp_path):
    store = Store(tmp_path / "shell.db")
    b = laceleaf.open(tmp_path / "data", create=True)
    b.add_table("docs", [{"text": "city"}])
    ops = BucketOps(b, derived_layers=store.list_derived_columns)
    ref = b["docs"].rows()[0]["unit_ref"]
    b.add_table("old", [{"source_ref": ref, "category": "A", "category_reason": "why", "category_confidence": 1.0}])
    old = result_layer("classify", dict(source_table="docs", output_table="original", prompt="Choose",
                                        labels="A,B", label_descriptions='{"A":"local"}', include_confidence=True))
    old["layer_name"] = "old"
    store.register_columns("first", old)
    store.finish_columns("first", "done", True)
    new = result_layer("classify", dict(source_table="docs", table="new", labels=["A","B"],
                                        field="Category", include_reason=False))
    for job in ["failed", "second"]:
        store.register_columns(job, new)
        data = ops.table_data("docs", {})
        assert data["rows"][0]["category"] == "A"
        assert "Category" not in data["columns"]
        assert data["rows"][0]["category_reason"] == "why"
        if job == "failed":
            store.finish_columns(job, "error", False)
    b.add_table("new", [{"source_ref": ref, "Category": "B"}])
    store.finish_columns("second", "done", True)
    assert [r["layer_name"] for r in store.list_derived_columns("docs")] == ["new"]
    data = ops.table_data("docs", {})
    assert data["rows"][0]["Category"] == "B"
    assert set(data["column_meta"]) == {"Category"}
    settings = ops.table_data("old", {})["column_meta"]["category"]["action_params"]
    assert settings["table"] == "old" and settings["label_descriptions"] == {"A": "local"}
    assert settings["instruction"] == "Choose" and "output_table" not in settings
    # A pre-pruning snapshot must not incur a join to the old layer either.
    joins, cols, *_ = ops._resolve_derived("docs", b["docs"], b.names(), "unit_ref", [old, new])
    assert len(joins) == 1 and cols == ["Category"]


def test_shared_score_and_out_of_order_completion(tmp_path):
    store = Store(tmp_path / "shell.db")
    for table, fields in [("both", ["city", "region"]), ("first", ["CITY"]), ("last", ["region"])]:
        store.register_columns(table, result_layer("enrich", dict(
            source_table="docs", output_table=table, fields=fields, include_confidence=table=="both")))
    store.finish_columns("first", "done", True)
    store.finish_columns("both", "done", True)
    assert store.list_derived_columns("docs")[0]["columns"] == ["region", "confidence"]
    store.finish_columns("last", "done", True)
    assert [r["columns"] for r in store.list_derived_columns("docs")] == [["CITY"], ["region"]]


def test_edit_and_rerun_classification(tmp_path):
    import laceleaf_tools
    from marquis.actions.assets import classify

    b = laceleaf.open(tmp_path / "data", create=True)
    b.add_table("docs", [{"text": "city"}])
    store = Store(tmp_path / "shell.db")
    ops = BucketOps(b, derived_layers=store.list_derived_columns)

    def model(system_prompt, user_content, **kwargs):
        assert "local" in system_prompt
        label = "B" if "second pass" in system_prompt else "A"
        return {"found": [{"field": "category", "quote": "city", "value": label}]}

    params = dict(source_table="docs", output_table="kinds", prompt="first pass",
                  labels="A,B", label_descriptions='{"A":"local"}')
    laceleaf_tools.register_extractor("rerun_test", model, version="1")
    try:
        for expected in ("A", "B"):
            store.register_columns(expected, result_layer("classify", params))
            classify.run(b, {**params, "engine": "rerun_test"})
            store.finish_columns(expected, "done", True)
            data = ops.table_data("docs", {})
            assert data["rows"][0]["category"] == expected
            params = data["column_meta"]["category"]["action_params"]
            assert params["table"] == "kinds"
            params["instruction"] = "second pass"
    finally:
        laceleaf_tools.unregister_extractor("rerun_test")


def test_choice_counts_and_preview_flags(tmp_path):
    b = laceleaf.open(tmp_path / "data", create=True)
    choices = [f"c{i}" for i in range(57)]
    b.add_table("tags", [{"tag": "C56", "text": "😀" * 401}, {"tag": "c0", "text": "a" * 399 + "…"}])
    layer = result_layer("classify", dict(table="tags", field="tag", labels=choices))
    ops = BucketOps(b, derived_layers=lambda _: [layer])
    counts = ops.table_data("tags", {"values": "tag"})
    assert counts == {"values": [{"value": v, "count": int(v in ("c0", "c56"))} for v in choices], "has_more": False,
        "blank_count": 0, "column_type": "text", "distinct_count": 2}
    preview = ops.table_data("tags", {"preview": "1", "sort": "tag"})
    assert {r["tag"]: flags for r, flags in zip(preview["rows"], preview["_truncated"])} == {"C56": ["text"], "c0": []}


def test_normalization_keeps_editable_settings_separate():
    from marquis.actions import normalize_starter

    raw = dict(table="cities", column="region", prompt="Find region", extra="pass through")
    pending, layer = normalize_starter("enrich", raw)
    assert pending == dict(source_table="cities", fields={"region": "VARCHAR"},
                           instruction="Find region", extra="pass through")
    assert layer["spec"]["action_params"]["output_table"] == "cities_region"
    assert "extra" not in layer["spec"]["action_params"]
    assert normalize_starter("enrich", pending) == (pending, layer)
    assert normalize_starter("custom", raw) == (raw, None)
    assert normalize_starter("geocode", {"api_key": "secret"}) == ({}, None)
    labels = ["City, State", "Other"]
    pending, layer = normalize_starter("classify", dict(output_table="tags", labels=labels))
    assert pending["labels"] == labels
    assert layer["spec"]["schema"]["category"]["choices"] == labels


@pytest.mark.parametrize("action", [extract, enrich])
def test_invalid_options_fail_before_progress(tmp_path, monkeypatch, action):
    b = laceleaf.open(tmp_path / "data", create=True)
    b.add_table("docs", [{"text": "city"}])
    progress = []
    monkeypatch.setattr("marquis.actions.helpers.report_progress", progress.append)
    with pytest.raises(LaceleafError, match="include_confidence"):
        action.run(b, dict(source_table="docs", table="answers", fields=["topic"], include_confidence="yes"))
    assert progress == []


def test_read_pages_with_pending_table(tmp_path, monkeypatch):
    from marquis.actions.assets import read_pages

    b = laceleaf.open(tmp_path / "data", create=True)
    for name in ("pending", "files", "page_text_embedded", "page_text_pending"):
        b.add_table(name, [{"text": "city"}])
    b.add_table("page_text", [{"garbled": True, "input_unit_ref": "other"}])
    monkeypatch.setattr(read_pages.laceleaf_tools, "ocr", lambda *args, **kw: kw["pages"])
    monkeypatch.setattr(read_pages, "check_summary", lambda rel: (0, None))
    assert read_pages.run(b, {})["reread"] == 2
