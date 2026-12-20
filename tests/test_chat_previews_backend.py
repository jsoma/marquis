"""Backend tests for #18446: stable project_key and durable chat preview turn events."""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from starlette.testclient import TestClient

from conftest import fake_action
from marquis.agent import (
    _emit_previews,
    build_system_prompt,
    create_agent,
    make_agent_handler,
    run_agent_turn,
)
from marquis.server import ShellRuntime, create_app
from marquis.store import Store


def _seq_model(tool_calls: list[tuple[str, dict[str, Any]]], reply: str = "Done.") -> FunctionModel:
    def _fn(messages, _info):
        step = sum(1 for m in messages for p in m.parts if isinstance(p, ToolReturnPart))
        if step < len(tool_calls):
            name, args = tool_calls[step]
            return ModelResponse(parts=[ToolCallPart(name, args)])
        return ModelResponse(parts=[TextPart(reply)])

    return FunctionModel(_fn)


def test_project_key_is_deterministic_stable_across_restarts_and_in_api_state(tmp_path: Path) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    expected_a = hashlib.sha256(str(proj_a.resolve()).encode("utf-8")).hexdigest()[:16]
    expected_b = hashlib.sha256(str(proj_b.resolve()).encode("utf-8")).hexdigest()[:16]

    with ShellRuntime(proj_a) as rt1, TestClient(create_app(rt1)) as client1:
        state1 = client1.get("/api/state").json()
        assert state1["project_key"] == expected_a
        assert len(state1["project_key"]) == 16
        assert state1["instance_id"] == rt1.instance_id
        inst1 = state1["instance_id"]

    with ShellRuntime(proj_a) as rt2, TestClient(create_app(rt2)) as client2:
        state2 = client2.get("/api/state").json()
        assert state2["project_key"] == expected_a
        assert state2["instance_id"] != inst1

    with ShellRuntime(proj_b) as rt_b:
        assert rt_b.project_key == expected_b
        assert rt_b.project_key != expected_a


def test_store_hoists_preview_events_without_schema_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "shell.db"
    store = Store(db_path)
    try:
        with sqlite3.connect(db_path) as con:
            tables = sorted(
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            )
            assert tables == [
                "agent_state", "bookmarks", "derived_columns", "labels",
                "source_groups", "turn_events", "turns",
            ]
            turn_cols = [r[1] for r in con.execute("PRAGMA table_info(turns)").fetchall()]
            assert turn_cols == ["id", "seq", "prompt", "reply", "status", "error", "created_at", "updated_at"]

        t1 = store.create_turn("empty previews")
        assert t1["previews"] == []
        assert store.get_turn(t1["id"])["previews"] == []

        p1 = {"pane": {"kind": "table", "table": "items", "as": "table"}, "caption": "Items", "source_tool": "show_preview", "job_id": None}
        p2 = {"pane": {"kind": "search", "q": "bridge"}, "caption": "", "source_tool": "search_corpus", "job_id": None}
        store.append_event(t1["id"], "thinking", {"text": "Looking"})
        store.append_event(t1["id"], "preview", p1)
        store.append_event(t1["id"], "preview", p2)

        loaded = store.get_turn(t1["id"])
        assert loaded["previews"] == [p1, p2]
        assert [e["kind"] for e in loaded["events"]] == ["thinking", "preview", "preview"]
    finally:
        store.close()

    reopened = Store(db_path)
    try:
        turns = reopened.list_turns()
        assert len(turns) == 1
        assert turns[0]["previews"] == [p1, p2]
    finally:
        reopened.close()


def test_emit_previews_helper_deduplicates_canonical_json() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []

    def _emit(kind: str, **payload: Any) -> None:
        recorded.append((kind, payload))

    seen: set[str] = set()
    emitted = _emit_previews(
        _emit,
        seen,
        [
            {"kind": "table", "table": "contracts", "as": "table"},
            {"as": "table", "table": "contracts", "kind": "table"},
            {"kind": "search", "q": "asphalt"},
        ],
        caption="Overview",
        source_tool="show_preview",
        job_id=None,
    )
    assert emitted == [
        {"kind": "table", "table": "contracts", "as": "table"},
        {"kind": "search", "q": "asphalt"},
    ]
    assert recorded == [
        ("preview", {"pane": {"kind": "table", "table": "contracts", "as": "table"}, "caption": "Overview", "source_tool": "show_preview", "job_id": None}),
        ("preview", {"pane": {"kind": "search", "q": "asphalt"}, "caption": "Overview", "source_tool": "show_preview", "job_id": None}),
    ]


def test_show_preview_works_without_tab_id_validates_and_persists(tmp_path: Path) -> None:
    ag = create_agent("test")
    assert "show_preview" in ag._function_toolset.tools
    assert "show_preview" in build_system_prompt()

    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upsert_table("contracts", [{"id": "c1", "vendor": "Acme"}], key="id")
        turn = rt.store.create_turn("preview contracts")
        sent: list[tuple[str, dict[str, Any]]] = []
        orig_publish = rt.events.publish

        def _capture(name: str, data: dict[str, Any]) -> None:
            sent.append((name, data))
            orig_publish(name, data)

        rt.events.publish = _capture  # type: ignore[method-assign]

        model = _seq_model([
            ("show_preview", {"panes": [{"kind": "table", "table": "missing_table"}]}),
            ("show_preview", {
                "panes": [
                    {"kind": "table", "table": "contracts", "as": "table"},
                    {"as": "table", "kind": "table", "table": "contracts"},
                ],
                "caption": "Contracts snapshot",
            }),
        ], reply="Here is a preview.")

        res = asyncio.run(run_agent_turn(rt, turn["prompt"], model=model, tab_id=None, ui_context={}, turn_id=turn["id"]))
        rt.complete_turn(turn["id"], res.output, res.messages_json)

        assert res.ui_commands == []
        assert [d for n, d in sent if n == "ui_command"] == []

        returns = [p.content for m in res.all_messages for p in m.parts if isinstance(p, ToolReturnPart)]
        assert returns[0]["ok"] is False
        assert "missing_table" in returns[0]["error"]
        assert returns[1] == {
            "ok": True,
            "previews": [
                {"kind": "table", "table": "contracts", "as": "table"},
                {"as": "table", "kind": "table", "table": "contracts"},
            ],
            "count": 2,
        }

        saved_turn = rt.store.get_turn(turn["id"])
        assert saved_turn["previews"] == [{
            "pane": {"kind": "table", "table": "contracts", "as": "table"},
            "caption": "Contracts snapshot",
            "source_tool": "show_preview",
            "job_id": None,
        }]
        sse_previews = [d for n, d in sent if n == "turn_event" and d["kind"] == "preview"]
        assert len(sse_previews) == 1
        assert sse_previews[0]["payload"] == saved_turn["previews"][0]

        with TestClient(create_app(rt)) as client:
            assert client.get(f"/api/turns/{turn['id']}").json()["previews"] == saved_turn["previews"]
            state_turns = client.get("/api/state").json()["turns"]
            assert state_turns[-1]["previews"] == saved_turn["previews"]


def test_open_panes_and_search_corpus_emit_and_dedup_previews(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.upsert_table("contracts", [{"id": "c1", "vendor": "Acme"}], key="id")
        # Stub search_page to return 1 hit for "asphalt" and 0 hits for "nothing"
        def _fake_search_page(query: str, **kwargs: Any) -> dict[str, Any]:
            if query == "asphalt":
                return {
                    "hits": [{"file": "memo.pdf", "page": 1, "snippet": "asphalt paving", "text": "asphalt paving", "score": 1.0}],
                    "has_more": False,
                    "offset": 0,
                }
            return {"hits": [], "has_more": False, "offset": 0}

        rt.ops.search_page = _fake_search_page  # type: ignore[method-assign]

        turn = rt.store.create_turn("open and search")
        model = _seq_model([
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "as": "table"}], "replace": True}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "as": "table"}, {"kind": "source"}], "replace": False}),
            ("search_corpus", {"query": "nothing"}),
            ("search_corpus", {"query": "asphalt"}),
            ("search_corpus", {"query": "asphalt"}),
        ], reply="Opened and searched.")

        asyncio.run(make_agent_handler(rt, model=model)({
            "id": turn["id"],
            "prompt": turn["prompt"],
            "ui_context": {"tab_id": "tab-1", "panes": []},
        }))

        saved = rt.store.get_turn(turn["id"])
        assert saved["status"] == "done"
        assert saved["previews"] == [
            {"pane": {"kind": "table", "table": "contracts", "as": "table"}, "caption": "", "source_tool": "open_panes", "job_id": None},
            {"pane": {"kind": "source"}, "caption": "", "source_tool": "open_panes", "job_id": None},
            {"pane": {"kind": "search", "q": "asphalt"}, "caption": "", "source_tool": "search_corpus", "job_id": None},
        ]


def test_job_completion_emits_binding_aware_previews_and_skips_missing_tables(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt:
        # 1. Geocode action writing a real table with geo binding -> emits table + map
        fake_action(rt, "geocode", """
def run(bucket, params):
    rel = bucket.sql("SELECT '1' AS id, 'Denver' AS city, {'lat': 39.7, 'lon': -104.9}::STRUCT(lat DOUBLE, lon DOUBLE) AS point")
    bucket.add_table(
        "geo_points",
        rel,
        key="id",
        bindings={"geo": {"kind": "geo", "column": "point"}},
    )
    return {"table": "geo_points", "open_table": "geo_points", "open_view": "map", "rows": 1, "message": "1 of 1 geocoded"}
""")
        # 2. detect_faces writing a real table with box binding -> emits gallery
        fake_action(rt, "detect_faces", """
def run(bucket, params):
    rows = [{"id": "f1", "x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5, "frame_ref": "frames:1"}]
    bucket.add_table(
        "faces",
        rows,
        key="id",
        bindings={"box": {"kind": "box", "columns": ["x0", "y0", "x1", "y1"], "ref": "frame_ref", "to": "frames.unit_ref"}},
    )
    return {"table": "faces", "rows": 1}
""")
        # 3. transcribe writing a real table with time binding -> emits clips
        fake_action(rt, "transcribe", """
def run(bucket, params):
    rows = [{"id": "s1", "t0": 0.0, "t1": 5.0, "file_ref": "files:1", "text": "hello"}]
    bucket.add_table(
        "transcripts",
        rows,
        key="id",
        bindings={"time": {"kind": "time", "columns": ["t0", "t1"], "source": "file_ref"}},
    )
    return {"table": "transcripts", "rows": 1}
""")
        # 3b. sample_frames writing a real table with time + image binding -> emits clips
        fake_action(rt, "sample_frames", """
def run(bucket, params):
    rows = [{"id": "sf1", "t0": 0.0, "t1": 2.0, "file_ref": "files:1"}]
    bucket.add_table(
        "frames",
        rows,
        key="id",
        bindings={"time": {"kind": "time", "columns": ["t0", "t1"], "source": "file_ref"}},
    )
    return {"table": "frames", "rows": 1}
""")
        # 3c. Custom action with geo binding and open_view="map" -> emits map
        fake_action(rt, "custom_map", """
def run(bucket, params):
    rel = bucket.sql("SELECT '1' AS id, {'lat': 40.0, 'lon': -105.0}::STRUCT(lat DOUBLE, lon DOUBLE) AS point")
    bucket.add_table(
        "mapped_places",
        rel,
        key="id",
        bindings={"geo": {"kind": "geo", "column": "point"}},
    )
    return {"table": "mapped_places", "open_view": "map", "rows": 1}
""")
        # 4. Generic action writing a plain table -> emits table
        fake_action(rt, "extract_plain", """
def run(bucket, params):
    bucket.add_table("extracted", [{"id": "e1", "name": "Acme"}], key="id")
    return {"output": "extracted", "rows": 1}
""")
        # 5. Fake action returning a table name that does NOT exist in bucket (e.g. quick_job in E2E) -> emits nothing
        fake_action(rt, "quick_job", """
def run(bucket, params):
    return {"rows": 2, "table": "quick_missing"}
""")

        sent: list[tuple[str, dict[str, Any]]] = []
        orig_publish = rt.events.publish

        def _capture(name: str, data: dict[str, Any]) -> None:
            sent.append((name, data))
            orig_publish(name, data)

        rt.events.publish = _capture  # type: ignore[method-assign]

        t_geo = rt.store.create_turn("geocode")
        r_geo = rt.jobs.run("geocode", {"table": "cities", "address_column": "city"}, turn_id=t_geo["id"])
        assert rt.store.get_turn(t_geo["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "geo_points", "as": "table"}, "caption": "1 of 1 geocoded", "source_tool": "action:geocode", "job_id": r_geo["job_id"]},
            {"pane": {"kind": "table", "table": "geo_points", "as": "map"}, "caption": "1 of 1 geocoded", "source_tool": "action:geocode", "job_id": r_geo["job_id"]},
        ]

        t_faces = rt.store.create_turn("faces")
        r_faces = rt.jobs.run("detect_faces", {}, turn_id=t_faces["id"])
        assert rt.store.get_turn(t_faces["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "faces", "as": "gallery"}, "caption": "Detect faces", "source_tool": "action:detect_faces", "job_id": r_faces["job_id"]},
        ]

        t_trans = rt.store.create_turn("transcribe")
        r_trans = rt.jobs.run("transcribe", {}, turn_id=t_trans["id"])
        assert rt.store.get_turn(t_trans["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "transcripts", "as": "clips"}, "caption": "Transcribe", "source_tool": "action:transcribe", "job_id": r_trans["job_id"]},
        ]

        t_frames = rt.store.create_turn("sample frames")
        r_frames = rt.jobs.run("sample_frames", {}, turn_id=t_frames["id"])
        assert rt.store.get_turn(t_frames["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "frames", "as": "clips"}, "caption": "Sample frames", "source_tool": "action:sample_frames", "job_id": r_frames["job_id"]},
        ]

        t_cmap = rt.store.create_turn("custom map")
        r_cmap = rt.jobs.run("custom_map", {}, turn_id=t_cmap["id"])
        assert rt.store.get_turn(t_cmap["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "mapped_places", "as": "map"}, "caption": "Custom map", "source_tool": "action:custom_map", "job_id": r_cmap["job_id"]},
        ]

        t_plain = rt.store.create_turn("extract")
        r_plain = rt.jobs.run("extract_plain", {}, turn_id=t_plain["id"])
        assert rt.store.get_turn(t_plain["id"])["previews"] == [
            {"pane": {"kind": "table", "table": "extracted", "as": "table"}, "caption": "Extract plain", "source_tool": "action:extract_plain", "job_id": r_plain["job_id"]},
        ]

        t_fake = rt.store.create_turn("fake job")
        rt.jobs.run("quick_job", {}, turn_id=t_fake["id"])
        assert rt.store.get_turn(t_fake["id"])["previews"] == []

        # No turn_id -> no crash, no preview events
        rt.jobs.run("extract_plain", {}, turn_id=None)

        # Confirm SSE turn_event broadcasts happened for every persisted job preview
        sse_job_previews = [d["payload"] for n, d in sent if n == "turn_event" and d["kind"] == "preview"]
        assert len(sse_job_previews) == 7

        geo_id = t_geo["id"]
        geo_expected = rt.store.get_turn(geo_id)["previews"]

    # Reload persistence across runtime restart via GET /api/state and GET /api/turns/{id}
    with ShellRuntime(proj) as rt2, TestClient(create_app(rt2)) as client:
        turn_resp = client.get(f"/api/turns/{geo_id}")
        assert turn_resp.status_code == 200
        assert turn_resp.json()["previews"] == geo_expected

        state_resp = client.get("/api/state")
        assert state_resp.status_code == 200
        by_id = {t["id"]: t for t in state_resp.json()["turns"]}
        assert by_id[geo_id]["previews"] == geo_expected
        assert by_id[t_fake["id"]]["previews"] == []


def test_job_preview_derivation_error_never_breaks_job_completion(tmp_path: Path, monkeypatch) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        fake_action(rt, "plain_ok", """
def run(bucket, params):
    bucket.add_table("ok_tbl", [{"id": "1"}], key="id")
    return {"table": "ok_tbl", "rows": 1}
""")
        monkeypatch.setattr(rt.ops, "list_tables", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        turn = rt.store.create_turn("run ok")
        res = rt.jobs.run("plain_ok", {}, turn_id=turn["id"])
        assert res["ok"] is True
        assert rt.jobs.get_job(res["job_id"])["status"] == "done"
        assert rt.store.get_turn(turn["id"])["previews"] == []


def test_sync_run_action_and_open_panes_deduplicate_within_same_turn(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=0) as rt:
        fake_action(rt, "extract_plain", """
def run(bucket, params):
    bucket.add_table("extracted", [{"id": "e1", "name": "Acme"}], key="id")
    return {"table": "extracted", "rows": 1}
""")
        turn = rt.store.create_turn("run and open")
        model = _seq_model([
            ("run_action", {"name": "extract_plain", "params": {}, "wait": True}),
            ("open_panes", {"panes": [{"kind": "table", "table": "extracted", "as": "table"}], "replace": True}),
        ], reply="Done.")
        asyncio.run(make_agent_handler(rt, model=model)({
            "id": turn["id"],
            "prompt": turn["prompt"],
            "ui_context": {"tab_id": "tab-sync", "panes": []},
        }))
        saved = rt.store.get_turn(turn["id"])
        assert saved["status"] == "done"
        assert len(saved["previews"]) == 1
        assert saved["previews"][0]["pane"] == {"kind": "table", "table": "extracted", "as": "table"}
        assert saved["previews"][0]["source_tool"] == "action:extract_plain"


def test_nonexistent_deleted_or_whitespace_turn_id_emits_zero_rows_and_zero_sse(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    with ShellRuntime(proj) as rt:
        rt.upsert_table("items", [{"id": "1"}], key="id")
        deleted_turn = rt.store.create_turn("will be deleted")
        with rt.store._lock, rt.store._db:
            rt.store._db.execute("DELETE FROM turns WHERE id = ?", (deleted_turn["id"],))

        sent: list[tuple[str, dict[str, Any]]] = []
        orig_publish = rt.events.publish
        rt.events.publish = lambda name, data: (sent.append((name, data)), orig_publish(name, data))  # type: ignore[method-assign]

        for bad_turn_id in ("turn_does_not_exist", deleted_turn["id"], "   ", ""):
            rt.jobs._emit_job_previews(
                bad_turn_id,
                "extract_plain",
                "job_1",
                {"table": "items"},
                {"title": "Extract plain"},
            )
            assert rt.store.append_preview_if_new(bad_turn_id, {"pane": {"kind": "table", "table": "items"}}) is None

        assert [d for n, d in sent if n == "turn_event"] == []
        with sqlite3.connect(rt.db_path) as con:
            count = con.execute("SELECT COUNT(*) FROM turn_events").fetchone()[0]
            assert count == 0


def test_parallel_open_panes_and_run_action_plus_concurrent_append_deduplicate_atomically(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=0) as rt:
        rt.upsert_table("extracted", [{"id": "e0", "name": "Init"}], key="id")
        fake_action(rt, "extract_plain", """
def run(bucket, params):
    bucket.add_table("extracted", [{"id": "e1", "name": "Acme"}], key="id")
    return {"table": "extracted", "rows": 1}
""")
        sent: list[tuple[str, dict[str, Any]]] = []
        orig_publish = rt.events.publish
        rt.events.publish = lambda name, data: (sent.append((name, data)), orig_publish(name, data))  # type: ignore[method-assign]

        # Single ModelResponse emitting [open_panes, run_action(wait=True)] in parallel
        calls = 0

        def _parallel_model(messages, _info):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ModelResponse(parts=[
                    ToolCallPart("open_panes", {"panes": [{"kind": "table", "table": "extracted", "as": "table"}], "replace": True}),
                    ToolCallPart("run_action", {"name": "extract_plain", "params": {}, "wait": True}),
                ])
            return ModelResponse(parts=[TextPart("All done.")])

        turn = rt.store.create_turn("parallel open and extract")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(_parallel_model))({
            "id": turn["id"],
            "prompt": turn["prompt"],
            "ui_context": {"tab_id": "tab-par", "panes": []},
        }))

        saved = rt.store.get_turn(turn["id"])
        assert saved["status"] == "done"
        assert len(saved["previews"]) == 1
        assert saved["previews"][0]["pane"] == {"kind": "table", "table": "extracted", "as": "table"}
        sse_previews = [d for n, d in sent if n == "turn_event" and d["kind"] == "preview"]
        assert len(sse_previews) == 1

        # Direct concurrent stress test on Store.append_preview_if_new across 8 threads
        t_conc = rt.store.create_turn("concurrent previews")
        barrier = threading.Barrier(8)

        def _worker(idx: int) -> dict[str, Any] | None:
            pane = {"kind": "table", "table": "extracted", "as": "table"} if idx % 2 == 0 else {"as": "table", "table": "extracted", "kind": "table"}
            barrier.wait()
            return rt.store.append_preview_if_new(t_conc["id"], {"pane": pane, "caption": f"w{idx}", "source_tool": "test", "job_id": None})

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(8)))

        non_none = [r for r in results if r is not None]
        assert len(non_none) == 1
        assert len(rt.store.get_turn(t_conc["id"])["previews"]) == 1


def test_store_with_events_filters_malformed_preview_rows(tmp_path: Path) -> None:
    store = Store(tmp_path / "shell.db")
    try:
        turn = store.create_turn("malformed previews")
        valid = {"pane": {"kind": "table", "table": "items", "as": "table"}, "caption": "Valid", "source_tool": "show_preview", "job_id": None}
        # Insert malformed preview payloads directly in turn_events
        with store._lock, store._db:
            store._db.execute("INSERT INTO turn_events VALUES (?, ?, 'preview', ?, 1.0)", (turn["id"], 1, json.dumps(["not-a-dict"])))
            store._db.execute("INSERT INTO turn_events VALUES (?, ?, 'preview', ?, 2.0)", (turn["id"], 2, json.dumps({"caption": "missing pane"})))
            store._db.execute("INSERT INTO turn_events VALUES (?, ?, 'preview', ?, 3.0)", (turn["id"], 3, json.dumps({"pane": "not-a-dict"})))
        assert store.append_preview_if_new(turn["id"], {"caption": "bad"}) is None
        assert store.append_preview_if_new(turn["id"], valid) is not None

        loaded = store.get_turn(turn["id"])
        assert loaded["previews"] == [valid]
        assert store.list_turns()[0]["previews"] == [valid]
    finally:
        store.close()


def test_geocode_without_geo_binding_emits_table_only(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        # Geocode output table WITHOUT a geo binding -> table only (no map)
        fake_action(rt, "geocode", """
def run(bucket, params):
    bucket.add_table("geo_no_binding", [{"id": "1", "city": "Denver"}], key="id")
    return {"table": "geo_no_binding", "open_table": "geo_no_binding", "open_view": "map", "rows": 1}
""")
        # Non-geocode table WITH a point column struct but NO geo binding -> table only (no map)
        fake_action(rt, "unbound_points", """
def run(bucket, params):
    rel = bucket.sql("SELECT '1' AS id, {'lat': 39.7, 'lon': -104.9}::STRUCT(lat DOUBLE, lon DOUBLE) AS point")
    bucket.add_table("points_unbound", rel, key="id")
    return {"table": "points_unbound", "open_view": "map", "rows": 1}
""")

        t1 = rt.store.create_turn("geocode unbound")
        r1 = rt.jobs.run("geocode", {"table": "cities", "address_column": "city"}, turn_id=t1["id"])
        assert rt.store.get_turn(t1["id"])["previews"] == [{
            "pane": {"kind": "table", "table": "geo_no_binding", "as": "table"},
            "caption": "Geocode city (geocodio)",
            "source_tool": "action:geocode",
            "job_id": r1["job_id"],
        }]

        t2 = rt.store.create_turn("unbound points")
        r2 = rt.jobs.run("unbound_points", {}, turn_id=t2["id"])
        assert rt.store.get_turn(t2["id"])["previews"] == [{
            "pane": {"kind": "table", "table": "points_unbound", "as": "table"},
            "caption": "Unbound points",
            "source_tool": "action:unbound_points",
            "job_id": r2["job_id"],
        }]
