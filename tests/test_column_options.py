import pytest
import laceleaf
import laceleaf_tools
from starlette.datastructures import QueryParams
from laceleaf.errors import LaceleafError

from conftest import fake_action
from marquis.actions import derived_layer
from marquis.actions.assets import classify, enrich, extract_fields as extract
from marquis.bucket_ops import BucketOps
from marquis.store import Store


@pytest.mark.parametrize("action", [classify, extract, enrich])
def test_context_and_confidence(tmp_path, action):
    b = laceleaf.open(tmp_path / "bucket", create=True)
    b.add_table("docs", [{"text": "good city"}, {"text": "bad city"}])
    def model(system_prompt, user_content, **kwargs):
        assert "municipal documents" in system_prompt and "assess relevance" in system_prompt
        return {"found": [
            {"field": "topic", "quote": "city", "value": "local"},
            {"field": "topic_confidence", "quote": "city", "value": "1.1" if "bad" in str(user_content) else "0.82"},
        ]}

    params = dict(source_table="docs", table="scores", engine="confidence_test", instruction="assess relevance",
                  context="municipal documents", include_confidence=True)
    if action is classify:
        params.update(field="topic", labels=["local", "foreign"])
    else:
        params.update(fields={"topic": {"choices": ["local", "foreign"], "description": "Location"}})
    laceleaf_tools.register_extractor("confidence_test", model, version="1")
    try:
        result = action.run(b, params)
    finally:
        laceleaf_tools.unregister_extractor("confidence_test")
    assert result["rows"] == 2
    rows = b.sql("select topic, topic_confidence from scores order by topic_confidence nulls last").rows()
    assert rows == [{"topic": "local", "topic_confidence": 0.82}, {"topic": "local", "topic_confidence": None}]
    name = action.__name__.split(".")[-1]
    layer = derived_layer(name, params)
    store = Store(tmp_path / "shell.db")
    store.register_columns("one", layer)
    store.finish_columns("one", "done", True)
    ops = BucketOps(b)
    ops.derived_layers = Store(tmp_path / "shell.db").list_derived_columns
    data = ops.table_data("docs", {"filter": "topic:LOCAL"})
    assert data["total_rows"] == 2
    meta = data["column_meta"]["topic"]
    assert meta["choices"] == ["local", "foreign"]
    assert meta["action_params"]["context"] == "municipal documents"
    assert meta["action"] == name
    assert data["column_meta"]["topic_confidence"]["type"] == "float"


def test_table_value_filters(tmp_path):
    b = laceleaf.open(tmp_path / "bucket", create=True)
    b.add_table("docs", [{"name": "A:B", "tags": ["City", "city", "Arts"]},
                         {"name": "other", "tags": ["city"]}, {"name": "third", "tags": []}])
    ops = BucketOps(b)
    qp = QueryParams([("filter", "name:a:b"), ("filter", "tags:CITY")])
    data = ops.table_data("docs", qp)
    assert data["total_rows"] == 1 and data["rows"][0]["name"] == "A:B"
    assert data["column_meta"]["tags"]["type"] == "list[str]"
    assert ops.table_data("docs", {"values": "tags"}) == {
        "values": [{"value": "City", "count": 2}, {"value": "Arts", "count": 1}], "has_more": False,
        "blank_count": 1, "column_type": "list", "distinct_count": 2}
    with pytest.raises(ValueError):
        ops.table_data("docs", {"filter": "unknown:x"})
    csv = b"".join(ops.table_data("docs", qp, export=True)).decode("utf-8-sig")
    assert "A:B" in csv and "other" not in csv
    assert ops.table_data("docs", {"filter": "name:' OR 1=1 --"})["total_rows"] == 0


def test_multi_field_score_and_collisions(tmp_path):
    b = laceleaf.open(tmp_path / "b", create=True)
    b.add_table("docs", [{"text": "city"}])

    def model(system_prompt, user_content, **kwargs):
        return {"found": [
            {"field": "region", "value": "east"},
            {"field": "confidence", "value": "0.0"},
        ]}

    params = dict(source_table="docs", fields=["region", "size"], include_confidence=True, engine="multi_score")
    laceleaf_tools.register_extractor("multi_score", model, version="1")
    try:
        result = enrich.run(b, params)
        assert b[result["table"]].select("region, confidence").rows() == [{"region": "east", "confidence": 0.0}]
        assert derived_layer("enrich", params)["columns"] == ["region", "size", "confidence"]
        with pytest.raises(LaceleafError, match="confidence column"):
            enrich.run(b, {**params, "fields": ["region", "confidence"]})
        with pytest.raises(LaceleafError, match="boolean"):
            enrich.run(b, {**params, "include_confidence": "no"})
    finally:
        laceleaf_tools.unregister_extractor("multi_score")


def test_standalone_spec_survives_restart_without_overlay(tmp_path, monkeypatch):
    from marquis.server import ShellRuntime
    secret_file = tmp_path / "keys"
    secret_file.write_text("MY_API_KEY=private-credential\n")
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(secret_file))
    folder = tmp_path / "project"
    with ShellRuntime(folder) as rt:
        fake_action(rt, "extract_fields", """
def run(bucket, params):
    bucket.add_table("meetings", [{"tone": "neutral"}])
    return {"table": "meetings", "rows": 1}
""")
        rt.jobs.run("extract_fields", {"source_table": "transcripts", "table": "meetings",
                                "context": "committee private-credential", "api_key": "do-not-copy",
                                "fields": {"tone": {"choices": ["neutral", "heated"], "description": "Meeting tone"}}})
    with ShellRuntime(folder) as rt:
        meta = rt.ops.table_data("meetings", {})["column_meta"]["tone"]
        assert meta["description"] == "Meeting tone" and meta["choices"] == ["neutral", "heated"]
        assert "layer" not in meta and not rt.store.list_derived_columns("transcripts")
        assert meta["action_params"]["context"] == "committee [redacted]"
        assert "api_key" not in meta["action_params"]


def test_values_pagination(tmp_path):
    b = laceleaf.open(tmp_path / "b", create=True)
    b.add_table("cities", [{"city": f"city{i:02}"} for i in range(52)])
    ops = BucketOps(b)
    first = ops.table_data("cities", {"values": "city"})
    second = ops.table_data("cities", {"values": "city", "offset": "50"})
    assert first["has_more"] and len(first["values"]) == 50
    assert not second["has_more"] and [v["value"] for v in second["values"]] == ["city50", "city51"]


def test_classify_checks_all_output_names(tmp_path):
    b = laceleaf.open(tmp_path / "b", create=True)
    b.add_table("docs", [{"text": "city", "Topic_Reason": "existing", "city_confidence": 0.9}])
    params = dict(source_table="docs", table="scores", labels=["local"], include_confidence=True)
    for field in ("topic", "city"):
        with pytest.raises(LaceleafError, match="already has a column"):
            classify.run(b, {**params, "field": field})
    assert derived_layer("classify", {**params, "field": "reason"})["columns"] == [
        "reason", "reason_reason", "reason_confidence",
    ]


def test_filter_alternatives_and_facet_counts(tmp_path):
    b = laceleaf.open(tmp_path / "b", create=True)
    b.add_table("docs", [
        {"city": "A", "tags": ["Art", "Roads"]},
        {"city": "B", "tags": ["Transit"]},
        {"city": "C", "tags": ["Roads"]},
        {"city": "A", "tags": ["Books"]},
    ])
    ops = BucketOps(b)
    filters = [("filter", f) for f in ("city:a", "tags:roads", "city:B", "tags:TRANSIT")]
    result = ops.table_data("docs", QueryParams(filters))
    assert result["total_rows"] == 2
    assert sorted(row["city"] for row in result["rows"]) == ["A", "B"]
    for col, expected in [("city", ["A", "B", "C"]), ("tags", ["Art", "Books", "Roads", "Transit"])]:
        counts = ops.table_data("docs", QueryParams([*filters, ("values", col)]))
        assert counts["values"] == [{"value": v, "count": 1} for v in expected]
    csv = b"".join(ops.table_data("docs", QueryParams(filters), export=True)).decode("utf-8-sig")
    assert "Books" not in csv and "Transit" in csv and csv.count("Roads") == 1
