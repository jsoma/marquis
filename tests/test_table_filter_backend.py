import csv
import io
from datetime import date, datetime

import pytest
import laceleaf
from starlette.datastructures import QueryParams

from marquis.bucket_ops import BucketOps


@pytest.fixture
def ops(tmp_path):
    with laceleaf.open(tmp_path / "bucket", create=True) as bucket:
        bucket.add_table("docs", [
            dict(num=i, city=city, tags=tags, price=price, filed=date(2025, 1, i),
                 seen=datetime(2025, 1, 1, 12, i), active=i % 2 == 1)
            for i, (city, tags, price) in enumerate([
                (None, [], 10), ("", ["Arts", "arts"], 20), ("  ", None, None),
                ("York", ["New", "York"], 30), ("Paris", ["Arts"], 40),
            ], 1)
        ])
        yield BucketOps(bucket)


def check_scope(ops, query, expected):
    qp = QueryParams(query)
    data = ops.table_data("docs", qp)
    assert data["unfiltered_total_rows"] == 5
    assert data["total_rows"] == len(expected)
    assert sorted(row["num"] for row in data["rows"]) == expected
    text = b"".join(ops.table_data("docs", qp, export=True)).decode("utf-8-sig")
    assert sorted(int(row["num"]) for row in csv.DictReader(io.StringIO(text))) == expected


def test_blank_alternatives_and_other_facets(ops):
    check_scope(ops, {"blank": "city"}, [1, 2, 3])
    check_scope(ops, {"missing": "tags"}, [1, 3])
    check_scope(ops, [("blank", "city"), ("blank", "tags")], [1, 3])
    filters = [("blank", "city"), ("filter", "city:york"), ("min", "num:2")]
    check_scope(ops, filters, [2, 3, 4])
    facet = ops.table_data("docs", QueryParams([*filters, ("values", "city")]))
    assert facet == dict(column_type="text", blank_count=2, distinct_count=2, has_more=False,
                         values=[dict(value="Paris", count=1), dict(value="York", count=1)])
    tags = ops.table_data("docs", {"values": "tags", "missing": "tags"})
    assert tags["blank_count"] == 2 and tags["distinct_count"] == 3
    assert tags["values"][0] == {"value": "Arts", "count": 2}


def test_search_and_types(ops):
    check_scope(ops, {"q": "w yo"}, [4])
    check_scope(ops, {"q": "YoR", "q_col": "city"}, [4])
    check_scope(ops, {"q": "Arts", "q_col": "city"}, [])
    check_scope(ops, {"q": "%"}, [])
    data = ops.table_data("docs", {"q": "art", "col_limit": "1"})
    assert data["total_rows"] == 2
    assert data["column_types"] == dict(num="numeric", price="numeric", city="text", tags="list",
                                        active="boolean", filed="date", seen="date")
    assert ops.table_data("docs", {"q": "art", "values": "city"})["blank_count"] == 1


def test_range_facets(ops):
    check_scope(ops, [("min", "price:20"), ("max", "price:30"), ("blank", "price"),
                      ("min", "filed:2025-01-03"), ("max", "seen:2025-01-01T12:04:00")], [3, 4])
    for col, lo, hi, count in [("price", 20, 40, 3), ("filed", "2025-01-02", "2025-01-05", 4),
                               ("seen", "2025-01-01T12:02:00", "2025-01-01T12:05:00", 4)]:
        result = ops.table_data("docs", {"values": col, "min": "num:2", "max": f"{col}:{lo}"})
        hist = result["histogram"]
        assert (hist["min"], hist["max"]) == (lo, hi)
        assert 1 < len(hist["bins"]) <= 12
        assert sum(b["count"] for b in hist["bins"]) == count
        assert hist["bins"][0]["lo"] == lo and hist["bins"][-1]["hi"] == hi
    single = ops.table_data("docs", {"values": "price", "filter": "num:1"})
    assert single["histogram"]["bins"] == [dict(lo=10, hi=10, count=1)]
    empty = ops.table_data("docs", {"values": "price", "filter": "num:3"})
    assert empty["histogram"] is None and empty["blank_count"] == 1 and not empty["values"]


def test_rejects_invalid_filters(ops):
    for query in [{"q_col": "unit_ref"}, {"blank": "bogus"}, {"min": "city:3"}, {"min": "num:NaN"},
                  {"max": "num:inf"}, {"max": "filed:invalid"}, {"min": "missing:2"}, {"max": "oops"}]:
        with pytest.raises(ValueError):
            ops.table_data("docs", query)


def test_derived_and_review(ops):
    b = ops.bucket
    ref = b["docs"].rows()[0]["unit_ref"]
    b.add_table("scores", [{"source_ref": ref, "score": 0.75}])
    b.add_table("review_flags", [{"table_name": "docs", "record_id": ref, "status": "verified", "note": ""}])
    ops.derived_layers = lambda _: [dict(source_table="docs", layer_name="scores", columns=["score"])]
    check_scope(ops, {"min": "score:0.75", "review": "verified"}, [1])
    check_scope(ops, {"blank": "score"}, [2, 3, 4, 5])
    facet = ops.table_data("docs", {"values": "score", "review": "verified", "blank": "score"})
    assert facet["blank_count"] == 0 and facet["histogram"]["max"] == 0.75


def test_routes_keep_filter_scope_across_pages_and_sorted_csv(tmp_path):
    import httpx

    from marquis.server import ShellRuntime, ShellServer

    with ShellRuntime(tmp_path) as rt, ShellServer(rt) as srv, httpx.Client(base_url=srv.url) as client:
        rt.bucket.add_table("items", [dict(num=i, text=text) for i, text in enumerate(["A", "B", "C", None])])
        params = [("filter", "text:A"), ("filter", "text:B"), ("blank", "text"), ("limit", "1"),
                  ("sort", "num"), ("dir", "desc")]
        url = "/api/tables/items/"
        page = client.get(url + "rows", params=params).raise_for_status().json()
        assert page["total_rows"] == 3 and page["unfiltered_total_rows"] == 4
        assert [r["num"] for r in page["rows"]] == [3]
        download = client.get(url + "export.csv", params=params).raise_for_status()
        assert [r[0] for r in list(csv.reader(io.StringIO(download.text)))[1:]] == ["3", "1", "0"]
        assert client.get(url + "rows", params={"min": "num:invalid"}).status_code == 400
