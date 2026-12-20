import csv
import io
import json
from datetime import date, datetime, time as dtime
from decimal import Decimal
from unittest.mock import patch

import httpx
import pyarrow as pa
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from marquis.agent import AgentDeps, create_agent
from marquis.bucket_ops import BucketOps, to_jsonable
from marquis.server import ShellRuntime, ShellServer


def test_schema_and_row_windows(tmp_path):
    with (
        ShellRuntime(tmp_path) as rt,
        ShellServer(rt) as srv,
        httpx.Client(base_url=srv.url) as client,
    ):
        rt.bucket.add_table("wide", pa.table({f"c{i}": [i, i + 1] for i in range(65)}))
        meta = client.get("/api/state").json()["tables"]["wide"]
        assert "c64" in meta["columns"] and not meta["columns_truncated"]
        assert meta["column_count"] > 64
        ws_wide = rt.inspect_workspace()["tables"]["wide"]
        assert "sample_rows" not in ws_wide
        assert "row_count" not in ws_wide
        assert len(ws_wide["columns"]) == 50 and ws_wide["columns_truncated"]
        assert all(set(c.keys()) == {"name", "type"} for c in ws_wide["columns"])
        st_wide = rt.table_stats("wide")
        assert st_wide["row_count"] == 2 and "sampled" not in st_wide and "first_rows_only" not in st_wide
        assert len(st_wide["columns"]) == 50 and st_wide["columns_truncated"]
        c0 = next(c for c in st_wide["columns"] if c["name"] == "c0")
        assert c0["min"] == 0 and c0["max"] == 1 and c0["null_count"] == 0
        cols = client.get("/api/tables/wide/columns?q=C6&offset=1&limit=2").json()
        assert cols["has_more"] and cols["columns"][0]["name"] == "c60"
        rows = client.get(
            "/api/tables/wide/rows?col_offset=60&sort=c64&dir=desc&limit=1"
        ).json()
        assert rows["total_rows"] == 2 and rows["has_more"]
        assert rows["rows"][0]["c64"] == 65 and "unit_ref" in rows["rows"][0]
        assert "c0" not in rows["rows"][0]
        sql = "SELECT * FROM wide CROSS JOIN range(1500)"
        full = client.post("/api/sql", json={"sql": sql}).json()
        assert len(full["rows"]) == 3000 and full["rows"][-1]["c64"] in (64, 65)
        preview = rt.ops.run_sql(sql, preview_rows=25)
        last = rt.ops.run_sql(sql + " ORDER BY c0, range", preview_rows=25, offset=2975, col_offset=50)
        assert last["total_rows"] == 3000 and last["column_count"] == len(full["columns"])
        assert not last["truncated"] and not last["columns_truncated"]
        assert last["rows"][-1]["c64"] == 65 and last["rows"][-1]["range"] == 1499
        assert preview["truncated"] and preview["columns_truncated"]
        assert len(preview["rows"]) == 25 and len(preview["columns"]) == 50

        # Omitting col_limit returns all visible columns (>500) without a 500-column cap; explicit col_limit still caps.
        rt.bucket.add_table("ultra_wide", pa.table({f"c{i}": [i] for i in range(520)}))
        all_cols_page = client.get("/api/tables/ultra_wide/rows?limit=10").json()
        assert len(all_cols_page["columns"]) == 520 and "c519" in all_cols_page["rows"][0]
        capped_page = client.get("/api/tables/ultra_wide/rows?limit=10&col_limit=12").json()
        assert len(capped_page["columns"]) == 12 and "c12" not in capped_page["rows"][0]


def test_review_join_and_csv(tmp_path):
    with (
        ShellRuntime(tmp_path) as rt,
        ShellServer(rt) as srv,
        httpx.Client(base_url=srv.url) as client,
    ):
        rt.bucket.add_table(
            "items",
            [
                {"id": i, "review_status": "source", "review_note": "Δ"}
                for i in range(4)
            ],
        )
        key = rt.run_sql("SELECT unit_ref FROM items WHERE id=2")["rows"][0]["unit_ref"]
        note = 'Peña, "A"\r\ncontinued'
        rt.bucket.add_table(
            "review_flags",
            [
                {
                    "table_name": "items",
                    "record_id": key,
                    "status": "flagged",
                    "note": note,
                }
            ],
            key=["table_name", "record_id"],
        )
        url = "/api/tables/items/"
        page = client.get(url + "rows?review=flagged").json()
        (row,) = page["rows"]
        assert (
            row["review_status"] == "source"
            and row[page["review_status_column"]] == "flagged"
        )
        assert page["total_rows"] == 1 and row[page["review_note_column"]] == note
        assert client.get(url + "rows?review=unflagged").json()["total_rows"] == 3
        data = client.get(url + "export.csv?review=flagged&sort=id").content
        assert data.startswith(b"\xef\xbb\xbf")
        (record,) = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
        assert (
            record["marquis_review_note"] == note
            and record["id"] == "2"
            and "unit_ref" not in record
        )
        assert client.get(url + "rows?sort=unknown").status_code == 400


def test_search_windows(tmp_path):
    with (
        ShellRuntime(tmp_path) as rt,
        ShellServer(rt) as srv,
        httpx.Client(base_url=srv.url) as client,
    ):
        rt.bucket.add_table(
            "transcripts",
            [
                {"file": "a.wav", "text": "council meeting", "t0": i, "t1": i + 1}
                for i in range(55)
            ],
        )
        first = client.get("/api/search?q=council&limit=50").json()
        last = client.get("/api/search?q=council&offset=50").json()
        assert first["has_more"] and len(first["hits"]) == 50
        assert not last["has_more"] and len(last["hits"]) == 5
        assert len({h["unit_ref"] for h in first["hits"] + last["hits"]}) == 55
        assert first["hits"][0]["kind"] == "transcript"


def test_export_reader_survives_interleaved_sql_and_state(tmp_path):
    with (
        ShellRuntime(tmp_path) as rt,
        ShellServer(rt) as srv,
        httpx.Client(base_url=srv.url) as client,
    ):
        rt.bucket.add_table("items", pa.table({"id": range(10000)}))
        stream = rt.ops.table_data("items", {"sort": "id"}, export=True)
        start = next(stream) + next(stream)
        assert client.get("/api/state").status_code == 200
        assert client.post(
            "/api/sql", json={"sql": "SELECT count(*) AS n FROM items"}
        ).json()["rows"] == [{"n": 10000}]
        data = (start + b"".join(stream)).decode("utf-8-sig")
        assert [int(row["id"]) for row in csv.DictReader(io.StringIO(data))] == list(
            range(10000)
        )


def test_whole_text_with_continuation(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        body = "abc" * 50000
        rt.bucket.add_table("books", [{"id": i, "body": body + str(i)} for i in range(2)])
        sql = "SELECT body FROM books ORDER BY id"
        first = rt.ops.run_sql(sql, preview_rows=25)
        assert first["rows"] == [{"body": body + "0"}] and first["next_offset"] == 1
        last = rt.ops.run_sql(sql, preview_rows=25, offset=first["next_offset"])
        assert last["rows"] == [{"body": body + "1"}] and last["next_offset"] is None


def test_grid_preview_and_continuation_preserve_full_detail_and_export(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        body = "résumé " * 5000
        rt.bucket.add_table("books", [{"body": body + str(i)} for i in range(2)])
        page = rt.ops.table_data("books", {"preview": "1", "limit": 1})
        row = page["rows"][0]
        assert row["body"] == body[:400] + "…"
        second = rt.ops.table_data("books", {"after": row["unit_ref"], "offset": 1})
        assert second["total_rows"] == 2 and not second["has_more"]
        detail = rt.ops.table_data("books", {"row": row["unit_ref"]})
        values = [detail["rows"][0]["body"], second["rows"][0]["body"]]
        assert sorted(values) == [body + "0", body + "1"]
        data = b"".join(rt.ops.table_data("books", {}, export=True))
        rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        assert sorted(r["body"] for r in rows) == sorted(values)


def test_sorted_export_keeps_wide_payloads_and_closes_scratch(tmp_path):

    text = 'one, "two"\n東京' * 40000
    with ShellRuntime(tmp_path) as rt:
        rt.bucket.add_table("letters", [{"id": i, "body": text + str(i)} for i in (1, 3, 2)])
        root = rt.bucket.path
        result = rt.ops.table_data("letters", {"sort": "id", "dir": "desc"}, export=True)
        data = b"".join(result).decode("utf-8-sig")
        previous = csv.field_size_limit(len(data))
        try:
            rows = list(csv.DictReader(io.StringIO(data)))
        finally:
            csv.field_size_limit(previous)
        assert [r["body"] for r in rows] == [text + str(i) for i in (3, 2, 1)]
        assert all(set(r) == {"id", "body", "review_status"} for r in rows)
        before = set(root.iterdir())
        result = rt.ops.table_data("letters", {"sort": "id"}, export=True)
        next(result)
        result.close()
        assert set(root.iterdir()) == before


def test_inspect_workspace_zero_sql_and_500kb_book_table_stats(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        sentinel = "UNIQUE_BOOK_BODY_SENTINEL_99421"
        body = (f"{sentinel} Call me Ishmael. " * 20_000)[:510_000]
        rt.bucket.add_table(
            "books",
            [{"id": f"b{i}", "title": f"Book {i}", "body": body + ("!" * i)} for i in range(4)],
            key="id",
        )

        sql_calls: list[str] = []
        orig_sql = rt.bucket.sql

        def _spy_sql(query: str, *args, **kwargs):
            sql_calls.append(query)
            return orig_sql(query, *args, **kwargs)

        with patch.object(rt.bucket, "sql", side_effect=_spy_sql):
            ws = rt.inspect_workspace()

        assert sql_calls == []
        books = ws["tables"]["books"]
        assert "sample_rows" not in books
        assert "row_count" not in books
        ws_payload = json.dumps(ws, allow_nan=False)
        assert len(ws_payload.encode("utf-8")) < 2048
        assert sentinel not in ws_payload

        stats = rt.table_stats("books")
        assert stats["row_count"] == 4
        assert "sampled" not in stats
        assert "first_rows_only" not in stats
        assert "text_sampled_rows" not in stats
        stats_payload = json.dumps(stats, allow_nan=False)
        assert len(stats_payload.encode("utf-8")) < 2048
        assert sentinel not in stats_payload

        cols = {c["name"]: c for c in stats["columns"]}
        assert cols["body"]["null_count"] == 0
        assert cols["body"]["min_len"] == 510_000
        assert cols["body"]["max_len"] == 510_003
        assert cols["body"]["max_len"] >= 500_000
        assert cols["body"]["avg_len"] == 510_001.5
        assert "length_sampled" not in cols["body"]
        assert "distinct_sampled" not in cols["body"]


def test_table_stats_mixed_types_nulls_empty_and_nan_vs_run_sql(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        rt.bucket.add_table(
            "mixed",
            pa.table(
                {
                    "i": pa.array([10, 20, None], type=pa.int64()),
                    "f": pa.array([1.5, float("nan"), None], type=pa.float64()),
                    "inf_col": pa.array([float("-inf"), 1.0, float("inf")], type=pa.float64()),
                    "dec": pa.array([Decimal("10.25"), Decimal("20.50"), None], type=pa.decimal128(10, 2)),
                    "dt": pa.array([date(2026, 1, 2), date(2026, 12, 31), None], type=pa.date32()),
                    "tm": pa.array([dtime(8, 15, 0), dtime(17, 45, 30), None], type=pa.time64("us")),
                    "ts": pa.array(
                        [datetime(2026, 1, 2, 8, 0), datetime(2026, 6, 1, 12, 30), None],
                        type=pa.timestamp("us"),
                    ),
                    "txt": pa.array(["hi", "hello", None], type=pa.string()),
                    "flag": pa.array([True, False, None], type=pa.bool_()),
                    "lst": pa.array([[1, 2], [3], None], type=pa.list_(pa.int64())),
                    "st": pa.array([{"a": 1}, {"a": 2}, None], type=pa.struct([("a", pa.int64())])),
                    "bin": pa.array([b"abc", b"defg", None], type=pa.binary()),
                    "all_null_int": pa.array([None, None, None], type=pa.int64()),
                    "all_null_str": pa.array([None, None, None], type=pa.string()),
                    "all_null_bool": pa.array([None, None, None], type=pa.bool_()),
                }
            ),
        )
        rt.bucket.add_table(
            "empty",
            pa.table(
                {
                    "n": pa.array([], type=pa.int64()),
                    "s": pa.array([], type=pa.string()),
                    "b": pa.array([], type=pa.bool_()),
                }
            ),
        )

        sql_calls: list[str] = []
        orig_sql = rt.bucket.sql

        def _spy_sql(query: str, *args, **kwargs):
            sql_calls.append(query)
            return orig_sql(query, *args, **kwargs)

        with patch.object(rt.bucket, "sql", side_effect=_spy_sql):
            # list_tables(), inspect_columns(), and inspect_workspace() must all be metadata-only (zero SQL scans)
            meta = rt.ops.list_tables()
            assert isinstance(meta["mixed"]["columns"][0], str)
            assert "row_count" not in meta["mixed"]
            assert "sample_rows" not in meta["mixed"]
            col_page = rt.ops.inspect_columns("mixed")
            assert col_page["total"] >= 15
            ws = rt.inspect_workspace()
            assert "row_count" not in ws["tables"]["mixed"]
            assert "sample_rows" not in ws["tables"]["mixed"]
            assert sql_calls == []

            mixed = rt.table_stats("mixed")
            empty_calls_start = len(sql_calls)
            empty = rt.table_stats("empty")
            empty_calls = sql_calls[empty_calls_start:]

        assert all("SUMMARIZE" not in q.upper() for q in sql_calls)
        # Empty table stops after count(*) without scanning columns
        assert len(empty_calls) == 1

        # Stats serialize cleanly under strict RFC 8259 JSON (no NaN/Infinity literals)
        assert json.dumps(mixed, allow_nan=False)
        assert json.dumps(empty, allow_nan=False)

        assert mixed["row_count"] == 3 and "sampled" not in mixed and "text_sampled_rows" not in mixed
        cols = {c["name"]: c for c in mixed["columns"]}

        assert cols["i"]["null_count"] == 1
        assert cols["i"]["distinct_approx"] == 2
        assert cols["i"]["min"] == 10 and cols["i"]["max"] == 20

        # DuckDB sorts NaN > finite floats; table_stats coerces non-finite min/max to None
        assert cols["f"]["null_count"] == 1
        assert cols["f"]["min"] == 1.5
        assert cols["f"]["max"] is None
        assert cols["inf_col"]["min"] is None and cols["inf_col"]["max"] is None

        # to_jsonable preserves NaN/Inf/-Inf as strings for raw row data (never confusing NaN with NULL)
        raw_rows = rt.bucket.sql("SELECT f, inf_col FROM mixed ORDER BY i NULLS LAST").rows()
        json_rows = to_jsonable(raw_rows)
        assert json_rows == [
            {"f": 1.5, "inf_col": "-Infinity"},
            {"f": "NaN", "inf_col": 1.0},
            {"f": None, "inf_col": "Infinity"},
        ]
        assert to_jsonable(Decimal("NaN")) == "NaN"
        assert to_jsonable(Decimal("Infinity")) == "Infinity"
        assert to_jsonable(Decimal("-Infinity")) == "-Infinity"
        assert json.dumps(json_rows, allow_nan=False)

        assert cols["dec"]["min"] == 10.25 and cols["dec"]["max"] == 20.5
        assert cols["dt"]["min"] == "2026-01-02" and cols["dt"]["max"] == "2026-12-31"
        assert cols["tm"]["min"] == "08:15:00" and cols["tm"]["max"] == "17:45:30"
        assert cols["ts"]["min"] == "2026-01-02T08:00:00"
        assert cols["ts"]["max"] == "2026-06-01T12:30:00"

        assert cols["txt"]["null_count"] == 1
        assert cols["txt"]["min_len"] == 2 and cols["txt"]["max_len"] == 5 and cols["txt"]["avg_len"] == 3.5

        assert cols["flag"]["null_count"] == 1 and cols["flag"]["true_count"] == 1

        for complex_col in ("lst", "st", "bin"):
            assert set(cols[complex_col].keys()) == {"name", "type", "null_count", "distinct_approx"}
            assert cols[complex_col]["null_count"] == 1
            assert cols[complex_col]["distinct_approx"] == 2

        assert cols["all_null_int"]["null_count"] == 3
        assert cols["all_null_int"]["distinct_approx"] == 0
        assert cols["all_null_int"]["min"] is None and cols["all_null_int"]["max"] is None
        assert cols["all_null_str"]["null_count"] == 3
        assert cols["all_null_str"]["min_len"] is None
        assert cols["all_null_str"]["max_len"] is None
        assert cols["all_null_str"]["avg_len"] is None
        assert cols["all_null_bool"]["null_count"] == 3 and cols["all_null_bool"]["true_count"] == 0

        assert empty["row_count"] == 0 and "sampled" not in empty and "text_sampled_rows" not in empty
        ecols = {c["name"]: c for c in empty["columns"]}
        assert ecols["n"]["null_count"] == 0 and ecols["n"]["min"] is None and ecols["n"]["max"] is None
        assert ecols["s"]["null_count"] == 0 and ecols["s"]["min_len"] is None and ecols["s"]["avg_len"] is None
        assert ecols["b"]["null_count"] == 0 and ecols["b"]["true_count"] == 0


def test_table_stats_large_table_sampling_views_and_revision_cache(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        n = 12_500
        rt.bucket.add_table(
            "big",
            pa.table(
                {
                    "id": pa.array(range(n), type=pa.int64()),
                    "note": pa.array([None if i % 10 == 0 else f"row_{i}" for i in range(n)], type=pa.string()),
                    "flag": pa.array([i % 2 == 0 for i in range(n)], type=pa.bool_()),
                }
            ),
        )
        rt.bucket.save_view("v_small", "SELECT id, note FROM big WHERE id < 500")
        rt.bucket.save_view("v_exact", "SELECT id, note FROM big WHERE id < 1000")
        rt.bucket.save_view("v_large", "SELECT id, note FROM big WHERE id < 1500")
        rt.bucket.save_view("v_empty", "SELECT id, note FROM big WHERE id < 0")

        sql_calls: list[str] = []
        orig_sql = rt.bucket.sql

        def _spy_sql(query: str, *args, **kwargs):
            sql_calls.append(query)
            return orig_sql(query, *args, **kwargs)

        with patch.object(rt.bucket, "sql", side_effect=_spy_sql):
            # inspect_workspace stays 100% metadata-only even with large tables and views
            ws = rt.inspect_workspace()
            assert sql_calls == []
            assert set(ws["tables"].keys()) >= {"big", "v_small", "v_exact", "v_large", "v_empty"}

            # Large table (>10k rows): exact count(*) + full-table non-text/nulls + bounded LIMIT 10000 text sample
            big_stats = rt.table_stats("big")
            assert big_stats["row_count"] == n
            assert "sampled" not in big_stats
            assert "first_rows_only" not in big_stats
            assert big_stats["text_sampled_rows"] == 10_000
            assert len(sql_calls) == 3
            # Query 1 must scan full table with ZERO varchar column references (not even count("note"))
            assert "length(" not in sql_calls[1].lower()
            assert '"note"' not in sql_calls[1]
            assert '"unit_ref"' not in sql_calls[1]
            # Query 2 samples only varchar columns over LIMIT 10000
            assert "LIMIT 10000" in sql_calls[2]
            assert "USING SAMPLE" not in sql_calls[2].upper()
            assert '"id"' not in sql_calls[2] and '"flag"' not in sql_calls[2]
            big_cols = {c["name"]: c for c in big_stats["columns"]}
            assert big_cols["id"]["null_count"] == 0
            assert big_cols["id"]["min"] == 0 and big_cols["id"]["max"] == n - 1
            assert "length_sampled" not in big_cols["id"] and "distinct_sampled" not in big_cols["id"]
            assert big_cols["note"]["null_count"] == 1250  # exact from Parquet footer (10% of 12,500)
            assert "null_sampled" not in big_cols["note"]
            assert big_cols["note"]["length_sampled"] == 10_000
            assert big_cols["note"]["distinct_sampled"] == 10_000
            assert big_cols["flag"]["true_count"] == 6250  # exact full-table true count (50% of 12,500)
            assert "length_sampled" not in big_cols["flag"] and "distinct_sampled" not in big_cols["flag"]

            # Revision cache hit on repeated call: ZERO SQL queries; caller mutation cannot poison cache
            big_stats["row_count"] = -1
            big_stats["columns"][0]["null_count"] = -99
            before_cached = len(sql_calls)
            big_stats_cached = rt.table_stats("big")
            assert len(sql_calls) == before_cached
            assert big_stats_cached["row_count"] == n
            assert big_stats_cached["columns"][0]["null_count"] == 0

            # Views: never run full-table count(*), bounded at LIMIT 1001 / first_rows_only=1000
            view_start = len(sql_calls)
            vs = rt.table_stats("v_small")
            ve = rt.table_stats("v_exact")
            vl = rt.table_stats("v_large")
            v0 = rt.table_stats("v_empty")
            view_queries = sql_calls[view_start:]
            assert len(view_queries) == 4
            assert all("LIMIT 1001" in q and "LIMIT 1000" in q for q in view_queries)
            assert all(not q.strip().startswith('SELECT count(*) FROM "v_') for q in view_queries)

            assert vs["row_count"] == 500 and "first_rows_only" not in vs and "sampled" not in vs
            assert ve["row_count"] == 1000 and "first_rows_only" not in ve and "sampled" not in ve
            assert vl["row_count"] is None and vl["first_rows_only"] == 1000 and "sampled" not in vl
            vl_cols = {c["name"]: c for c in vl["columns"]}
            assert vl_cols["note"]["null_count"] == 100  # 10% of first 1,000 rows
            assert v0["row_count"] == 0 and "first_rows_only" not in v0 and "sampled" not in v0

        # Cache invalidates automatically after a write advances head_revision()
        rt.bucket.add_table(
            "big",
            pa.table(
                {
                    "id": pa.array([n, n + 1], type=pa.int64()),
                    "note": pa.array(["extra0", "extra1"], type=pa.string()),
                    "flag": pa.array([True, False], type=pa.bool_()),
                }
            ),
            mode="append",
        )
        big_after = rt.table_stats("big")
        assert big_after["row_count"] == n + 2
        assert big_after["text_sampled_rows"] == 10_000
        big_after_cols = {c["name"]: c for c in big_after["columns"]}
        assert big_after_cols["id"]["max"] == n + 1
        assert big_after_cols["note"]["null_count"] == 1250
        assert big_after_cols["note"]["length_sampled"] == 10_000

        # Unknown table raises KeyError
        with pytest.raises(KeyError):
            rt.table_stats("does_not_exist")

        # Bounded cache size <= 128 under LRU eviction
        for rev in range(200):
            rt.ops._stats_cache[(10_000 + rev, "dummy")] = {"name": "dummy"}
        rt.table_stats("v_small")
        assert len(rt.ops._stats_cache) <= 128


def test_table_stats_wide_quoted_zero_col_and_agent_tool(tmp_path):
    with (
        ShellRuntime(tmp_path) as rt,
        ShellServer(rt) as srv,
        httpx.Client(base_url=srv.url) as client,
    ):
        rt.bucket.add_table("wide_tbl", pa.table({f"col_{i}": [i, i + 10] for i in range(60)}))
        rt.bucket.add_table(
            "tricky_cols",
            pa.table(
                {
                    "select": [1, 5, None],
                    'a"b': ["short", "longer_text", None],
                    "order by": [True, True, False],
                    "nan_val": pa.array([float("nan"), float("inf"), None], type=pa.float64()),
                }
            ),
        )

        state_wide = client.get("/api/state").json()["tables"]["wide_tbl"]
        assert len(state_wide["columns"]) == state_wide["column_count"] >= 60
        assert not state_wide["columns_truncated"]
        assert "row_count" not in state_wide
        assert "sample_rows" not in state_wide

        ws = rt.inspect_workspace()
        ws_wide = ws["tables"]["wide_tbl"]
        assert "sample_rows" not in ws_wide
        assert "row_count" not in ws_wide
        assert len(ws_wide["columns"]) == 50
        assert ws_wide["columns_truncated"] is True
        assert ws_wide["column_count"] == state_wide["column_count"]

        st_wide = rt.table_stats("wide_tbl")
        assert st_wide["row_count"] == 2 and "sampled" not in st_wide and "text_sampled_rows" not in st_wide
        assert len(st_wide["columns"]) == 50
        assert st_wide["columns_truncated"] is True
        assert st_wide["column_count"] == state_wide["column_count"]

        tricky = rt.table_stats("tricky_cols")
        assert tricky["row_count"] == 3 and "sampled" not in tricky and "text_sampled_rows" not in tricky
        tcols = {c["name"]: c for c in tricky["columns"]}
        assert tcols["select"]["min"] == 1 and tcols["select"]["max"] == 5 and tcols["select"]["null_count"] == 1
        assert tcols['a"b']["min_len"] == 5 and tcols['a"b']["max_len"] == 11 and tcols['a"b']["avg_len"] == 8.0
        assert tcols["order by"]["true_count"] == 2 and tcols["order by"]["null_count"] == 0
        assert tcols["nan_val"]["min"] is None and tcols["nan_val"]["max"] is None

        # Agent tool round-trip: inspect_workspace, table_stats (valid + missing), run_sql (NaN/Inf/NULL)
        tool_returns: dict[str, object] = {}

        def _agent_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            del info
            for msg in messages:
                for part in getattr(msg, "parts", ()):
                    if isinstance(part, ToolReturnPart):
                        tool_returns[part.tool_name + ":" + part.tool_call_id] = part.content
            n_resp = len([m for m in messages if isinstance(m, ModelResponse)])
            if n_resp == 0:
                return ModelResponse(
                    parts=[
                        ToolCallPart("inspect_workspace", {}, tool_call_id="c1"),
                        ToolCallPart("table_stats", {"name": "tricky_cols"}, tool_call_id="c2"),
                        ToolCallPart("table_stats", {"name": "missing_tbl"}, tool_call_id="c3"),
                        ToolCallPart(
                            "run_sql",
                            {"sql": 'SELECT "select", nan_val FROM tricky_cols ORDER BY "select" NULLS LAST'},
                            tool_call_id="c4",
                        ),
                    ]
                )
            return ModelResponse(parts=[TextPart("done")])

        agent = create_agent(FunctionModel(_agent_fn))
        res = agent.run_sync("check stats", deps=AgentDeps(runtime=rt))
        assert res.output == "done"
        assert "row_count" not in tool_returns["inspect_workspace:c1"]["tables"]["tricky_cols"]
        assert tool_returns["table_stats:c2"]["row_count"] == 3
        assert tool_returns["table_stats:c3"]["ok"] is False
        sql_out = tool_returns["run_sql:c4"]
        assert sql_out["ok"] is True
        assert [r["select"] for r in sql_out["rows"]] == [1, 5, None]
        assert json.dumps(sql_out, allow_nan=False)

    # Zero-column relation guard (table + view)
    class _ZeroColRel:
        columns: list[str] = []
        types: list[object] = []
        key_columns: list[str] = []

    class _ZeroColResult:
        def __init__(self, n: int) -> None:
            self._n = n

        def fetchone(self):
            return (self._n,)

    class _ZeroColBucket:
        revision = 1

        def names(self):
            return {"zero": "table", "zero_v": "view"}

        def __getitem__(self, name):
            assert name in {"zero", "zero_v"}
            return _ZeroColRel()

        def sql(self, query: str):
            if query == 'SELECT count(*) FROM "zero"':
                return _ZeroColResult(0)
            if query == 'SELECT count(*) FROM (SELECT 1 FROM "zero_v" LIMIT 1001)':
                return _ZeroColResult(1001)
            raise AssertionError(f"unexpected query: {query}")

    ops = BucketOps(_ZeroColBucket())  # type: ignore[arg-type]
    zero_tbl = ops.table_stats("zero")
    assert zero_tbl["row_count"] == 0 and "sampled" not in zero_tbl and "first_rows_only" not in zero_tbl
    assert zero_tbl["columns"] == [] and zero_tbl["column_count"] == 0 and zero_tbl["columns_truncated"] is False
    zero_view = ops.table_stats("zero_v")
    assert zero_view["row_count"] is None and zero_view["first_rows_only"] == 1000 and "sampled" not in zero_view
    assert zero_view["columns"] == [] and zero_view["column_count"] == 0


def test_table_stats_30k_skew_exact_full_table_and_10k_boundary(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        n = 30_000
        rt.bucket.add_table(
            "skewed",
            pa.table(
                {
                    "id": pa.array(range(n), type=pa.int64()),
                    "year": pa.array([1990 + (i // 2_000) for i in range(n)], type=pa.int64()),
                    "note": pa.array([None if i < 15_000 else f"note_{i}" for i in range(n)], type=pa.string()),
                }
            ),
        )
        # Exact 10,000-row table must run a single full-table stats query with no text sampling
        rt.bucket.add_table(
            "exact_10k",
            pa.table(
                {
                    "id": pa.array(range(10_000), type=pa.int64()),
                    "note": pa.array([f"item_{i}" for i in range(10_000)], type=pa.string()),
                }
            ),
        )

        st = rt.table_stats("skewed")
        assert st["row_count"] == 30_000
        assert "sampled" not in st
        assert "first_rows_only" not in st
        assert st["text_sampled_rows"] == 10_000

        cols = {c["name"]: c for c in st["columns"]}
        assert cols["year"]["min"] == 1990
        assert cols["year"]["max"] == 2004
        assert cols["year"]["null_count"] == 0
        assert "length_sampled" not in cols["year"]
        assert "distinct_sampled" not in cols["year"]

        assert cols["id"]["min"] == 0
        assert cols["id"]["max"] == 29_999
        assert cols["id"]["null_count"] == 0
        assert "length_sampled" not in cols["id"]

        assert cols["note"]["null_count"] == 15_000
        assert "null_sampled" not in cols["note"]
        assert cols["note"]["length_sampled"] == 10_000
        assert cols["note"]["distinct_sampled"] == 10_000
        assert cols["note"]["min_len"] is None
        assert cols["note"]["max_len"] is None
        assert cols["note"]["avg_len"] is None

        # Exact 10,000 rows: no text sampling, single full-table stats query after count(*)
        sql_calls: list[str] = []
        orig_sql = rt.bucket.sql

        def _spy_sql(query: str, *args, **kwargs):
            sql_calls.append(query)
            return orig_sql(query, *args, **kwargs)

        with patch.object(rt.bucket, "sql", side_effect=_spy_sql):
            st_10k = rt.table_stats("exact_10k")
        assert len(sql_calls) == 2
        assert "LIMIT" not in sql_calls[1]
        assert st_10k["row_count"] == 10_000
        assert "text_sampled_rows" not in st_10k
        cols_10k = {c["name"]: c for c in st_10k["columns"]}
        assert "length_sampled" not in cols_10k["note"]
        assert "distinct_sampled" not in cols_10k["note"]
        assert cols_10k["note"]["min_len"] == 6 and cols_10k["note"]["max_len"] == 9

    # Non-text-only >10k relation must skip Query 2 entirely and omit text_sampled_rows
    class _IntOnlyRel:
        columns = ["id"]
        types = ["BIGINT"]
        key_columns: list[str] = []

    class _RowResult:
        def __init__(self, row) -> None:
            self._row = row

        def fetchone(self):
            return self._row

    class _IntOnlyBucket:
        revision = 1

        def __init__(self) -> None:
            self.queries: list[str] = []

        def names(self):
            return {"nums": "table"}

        def __getitem__(self, name):
            assert name == "nums"
            return _IntOnlyRel()

        def sql(self, query: str):
            self.queries.append(query)
            if query == 'SELECT count(*) FROM "nums"':
                return _RowResult((20_000,))
            return _RowResult((20_000, 20_000, 20_000, 0, 19_999))

    b = _IntOnlyBucket()
    ops_nums = BucketOps(b)  # type: ignore[arg-type]
    nums_st = ops_nums.table_stats("nums")
    assert len(b.queries) == 2
    assert nums_st["row_count"] == 20_000
    assert "text_sampled_rows" not in nums_st
    assert nums_st["columns"][0]["max"] == 19_999
    assert "length_sampled" not in nums_st["columns"][0]


def test_table_stats_footer_nulls_keyed_fallback_all_varchar_and_lock_free(tmp_path):
    import threading

    with ShellRuntime(tmp_path) as rt:
        n = 12_000
        # 1. Keyed table with 1 stored version per key: footer row total == count(*) -> exact footer null_count
        rt.bucket.add_table(
            "keyed_docs",
            pa.table(
                {
                    "id": pa.array(range(n), type=pa.int64()),
                    "body": pa.array([None if i >= 10_500 else f"doc_{i}" for i in range(n)], type=pa.string()),
                }
            ),
            key="id",
        )
        st_single = rt.table_stats("keyed_docs")
        cols_single = {c["name"]: c for c in st_single["columns"]}
        assert st_single["row_count"] == n
        assert cols_single["body"]["null_count"] == 1_500
        assert "null_sampled" not in cols_single["body"]
        assert cols_single["body"]["length_sampled"] == 10_000

        # 2. Overwrite some keys -> multi-version parts (footer_rows > count(*)) -> fallback to labeled null_sampled
        rt.bucket.add_table(
            "keyed_docs",
            pa.table(
                {
                    "id": pa.array(range(100), type=pa.int64()),
                    "body": pa.array([None for _ in range(100)], type=pa.string()),
                }
            ),
            key="id",
            mode="append",
        )
        st_multi = rt.table_stats("keyed_docs")
        cols_multi = {c["name"]: c for c in st_multi["columns"]}
        assert st_multi["row_count"] == n
        assert cols_multi["body"]["null_sampled"] == 10_000
        assert "null_count" not in cols_multi["body"]
        assert 0 <= cols_multi["body"]["nulls_in_sample"] <= 10_000
        assert cols_multi["body"]["length_sampled"] == 10_000

        # 3. All-varchar >10k table skips Query 1 completely (only count(*) + LIMIT 10000 text sample)
        rt.bucket.add_table(
            "only_text",
            pa.table(
                {
                    "body": pa.array([None if i % 4 == 0 else f"text_{i}" for i in range(n)], type=pa.string()),
                }
            ),
        )
        sql_calls: list[str] = []
        orig_sql = rt.bucket.sql

        def _spy_sql(query: str, *args, **kwargs):
            sql_calls.append(query)
            return orig_sql(query, *args, **kwargs)

        with patch.object(rt.bucket, "sql", side_effect=_spy_sql):
            st_text = rt.table_stats("only_text")
        assert len(sql_calls) == 2
        assert "LIMIT 10000" in sql_calls[1]
        cols_text = {c["name"]: c for c in st_text["columns"]}
        assert cols_text["body"]["null_count"] == n // 4
        assert "null_sampled" not in cols_text["body"]
        assert cols_text["body"]["length_sampled"] == 10_000

        # 4. Compute runs outside ops.lock: another thread can acquire ops.lock and query while table_stats runs SQL
        rt.ops._stats_cache.clear()
        entered_sql = threading.Event()
        release_sql = threading.Event()
        orig_sql_lock = rt.bucket.sql

        def _paused_sql(query: str, *args, **kwargs):
            if not entered_sql.is_set() and 'FROM "only_text"' in query:
                entered_sql.set()
                assert release_sql.wait(timeout=5.0), "timed out waiting for concurrent lock check"
            return orig_sql_lock(query, *args, **kwargs)

        out: dict[str, object] = {}

        def _run_stats() -> None:
            try:
                out["stats"] = rt.ops.table_stats("only_text")
            except Exception as exc:
                out["err"] = exc

        with patch.object(rt.bucket, "sql", side_effect=_paused_sql):
            t = threading.Thread(target=_run_stats)
            t.start()
            assert entered_sql.wait(timeout=5.0), "table_stats did not reach bucket.sql"
            acquired = rt.ops.lock.acquire(blocking=False)
            try:
                assert acquired, "BucketOps.lock must not be held while table_stats runs SQL"
                tables = rt.ops.list_tables()
                assert "only_text" in tables
                page = rt.ops.table_data("only_text", {"limit": "5"})
                assert len(page["rows"]) == 5
            finally:
                if acquired:
                    rt.ops.lock.release()
                release_sql.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
        assert "err" not in out
        assert out["stats"]["row_count"] == n  # type: ignore[index]


def test_wide_text_table_preview_clips_after_order_by_and_limit(tmp_path):
    """Regression for #18703: preview=1 applies left(..., 401) after ORDER BY + LIMIT so 5,000-column text tables
    do not OOM DuckDB, while preserving full-value sorting and 400-char preview clipping."""
    import laceleaf

    proj = tmp_path / "wide_proj"
    with ShellRuntime(proj) as rt:
        cols = {"id": list(range(12))}
        for j in range(4999):
            cols[f"c{j}"] = [f"val {i}-{j}" for i in range(12)]
        rt.bucket.add_table("wide_5k", pa.table(cols))
        rt.bucket.add_table(
            "long_sort",
            [
                {"id": "first_inserted", "body": "a" * 400 + "z"},
                {"id": "second_inserted", "body": "a" * 400 + "a"},
            ],
            key="id",
        )

    # Reopen cleanly and enforce DuckDB's 2.3 GiB memory cap (matching MemoryMax=3G in #18703).
    with ShellRuntime(proj) as rt:
        rt.bucket._acquire_handle().con.execute("SET memory_limit='2300MB'")
        with ShellServer(rt) as srv, httpx.Client(base_url=srv.url) as client:
            p1 = client.get("/api/tables/wide_5k/rows?limit=10&offset=0&preview=1")
            assert p1.status_code == 200, p1.text
            d1 = p1.json()
            assert len(d1["rows"]) == 10 and d1["total_rows"] == 12
            assert d1["column_count"] == 5000 and len(d1["columns"]) == 5000
            assert d1["rows"][0]["c4998"] == "val 0-4998"

            p2 = client.get("/api/tables/wide_5k/rows?limit=10&offset=10&preview=1")
            assert p2.status_code == 200, p2.text
            d2 = p2.json()
            assert len(d2["rows"]) == 2
            all_rows = d1["rows"] + d2["rows"]
            assert {r["id"] for r in all_rows} == set(range(12))
            assert all(r["c4998"] == f"val {r['id']}-4998" for r in all_rows)

            # Full-value sorting still wins over the 400-char preview clip.
            ls = client.get("/api/tables/long_sort/rows?sort=body&dir=asc&preview=1")
            assert ls.status_code == 200, ls.text
            ld = ls.json()
            assert [r["id"] for r in ld["rows"]] == ["second_inserted", "first_inserted"]
            assert ld["_truncated"] == [["body"], ["body"]]
            assert all(r["body"] == "a" * 400 + "…" for r in ld["rows"])
