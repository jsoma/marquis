"""Focused tests for Lane B: narrowed core chat agent, per-tab ui_command events, and workspace/pane/group tools."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from marquis import agent as agent_mod
from marquis.agent import (
    AgentDeps,
    TurnResult,
    build_system_prompt,
    create_agent,
    format_turn_prompt,
    make_agent_handler,
    run_agent_turn,
)
from marquis.store import EventBus


class _MockStore:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def latest_messages_json(self) -> None:
        return None

    def append_event(self, turn_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        ev = {"turn_id": turn_id, "kind": kind, "payload": payload}
        self.events.append(ev)
        return ev


class _MockOps:
    def __init__(self, tables: dict[str, dict[str, Any]]) -> None:
        self._tables = tables

    def list_tables(self) -> dict[str, dict[str, Any]]:
        return dict(self._tables)


class _MockRuntime:
    def __init__(
        self,
        *,
        tables: dict[str, dict[str, Any]] | None = None,
        bound_group_tables: set[str] | None = None,
        include_ops: bool = True,
    ) -> None:
        self.events = EventBus()
        self.store = _MockStore()
        self.ops = _MockOps(tables or {"files": {"role": "source"}, "contracts": {"role": "layer"}, "mentions": {"role": "layer"}}) if include_ops else None
        self.bound_group_tables = set(bound_group_tables if bound_group_tables is not None else {"mentions"})
        self.group_edits: list[tuple[str, dict[str, Any]]] = []
        self.completed_turns: list[tuple[str, str, str | None, str | None]] = []

    def inspect_workspace(self, ui_context: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "tables": self.ops.list_tables() if self.ops else {},
            "actions": [],
            "jobs": [],
            "groups": [],
            "ui_context": dict(ui_context or {}),
        }

    def complete_turn(self, turn_id: str, output: str, messages_json: str | None = None, error: str | None = None) -> None:
        self.completed_turns.append((turn_id, output, messages_json, error))

    def edit_group(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        table = body.get("source_table")
        if table not in self.bound_group_tables:
            raise ValueError(f"Table {table!r} does not have an explicitly bound group column.")
        self.group_edits.append((kind, dict(body)))
        self.events.publish("data_changed", {"source": "groups", "kind": kind, "table": table})
        return {"ok": True, "kind": kind, **body}


def _one_tool_model(tool_name: str, args: dict[str, Any], reply: str = "Done.") -> tuple[FunctionModel, list[Any], list[Any]]:
    seen_prompts: list[Any] = []
    tool_returns: list[Any] = []

    def _fn(messages, _info):
        seen_prompts.append(messages[-1])
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                tool_returns.append(part.content)
                return ModelResponse(parts=[TextPart(reply)])
        return ModelResponse(parts=[ToolCallPart(tool_name, args)])

    return FunctionModel(_fn), seen_prompts, tool_returns


def test_removed_custom_code_tools_and_registered_workspace_tools() -> None:
    ag = create_agent("test")
    registered = set(ag._function_toolset.tools.keys())

    removed = {
        "read_view", "commit_view", "read_action", "commit_action", "get_elements", "get_tools",
        "open_arrangement", "save_arrangement",
    }
    assert registered.isdisjoint(removed), f"Unexpected removed tools still registered: {registered & removed}"

    expected_new = {
        "open_panes",
        "select_row",
        "rename_group",
        "merge_groups",
        "exclude_member",
    }
    expected_kept = {
        "inspect_workspace",
        "inspect_attachment",
        "find_similar_to_attachment",
        "table_stats",
        "inspect_columns",
        "run_sql",
        "search_corpus",
        "describe_action",
        "run_action",
    }
    assert expected_new.issubset(registered)
    assert expected_kept.issubset(registered)

    for removed_symbol in ("CTX_D_TS", "get_elements_info", "get_tools_info"):
        assert not hasattr(agent_mod, removed_symbol)

    deps = AgentDeps(runtime=None)
    assert deps.tab_id is None
    assert not hasattr(deps, "committed_views")
    assert "committed_views" not in TurnResult.__dataclass_fields__
    assert "ui_commands" in TurnResult.__dataclass_fields__

    prompt = build_system_prompt()
    for phrase in (
        "open_panes", "select_row",
        "rename_group", "merge_groups", "exclude_member",
        "extract_fields", "sample_frames", "unit_ref",
    ):
        assert phrase in prompt
    for forbidden in (
        "ctx.html", "commit_view", "commit_action", "views/<slug>.js", "actions/<name>.py", "lit-html",
        "open_arrangement", "save_arrangement",
    ):
        assert forbidden not in prompt


def test_format_turn_prompt_strips_tab_id_and_preserves_pane_context() -> None:
    ui_context = {
        "tab_id": "tab-secret-99",
        "panes": [
            {"kind": "table", "table": "contracts", "as": "table", "filter": {"min": ["amount:1000"]}, "overlays": ["points"]},
            {"kind": "source"},
        ],
        "focus": 0,
        "selection": {"table": "contracts", "key": "contracts:c-17"},
    }
    rendered = format_turn_prompt("Inspect high-value contracts", ui_context=ui_context)
    assert "tab-secret-99" not in rendered
    assert "tab_id" not in rendered
    header = rendered.split("\n\n", 1)[0]
    assert header.startswith("[UI context] ")
    parsed = json.loads(header.removeprefix("[UI context] "))
    assert parsed == {
        "panes": ui_context["panes"],
        "focus": 0,
        "selection": {"table": "contracts", "key": "contracts:c-17"},
    }


def test_open_panes_emits_ui_command_records_result_and_validates() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        panes = [
            {"kind": "table", "table": "contracts", "as": "map:geom", "filter": {"filter": ["status:open"], "q": "bridge"}},
            {"kind": "search", "q": "asphalt"},
        ]
        model, prompts, returns = _one_tool_model("open_panes", {"panes": panes, "replace": True})
        with rt.events.subscription() as q:
            assert q is not None
            res = await run_agent_turn(
                rt,
                "Show contracts on a map alongside search",
                model=model,
                ui_context={"tab_id": "tab-alpha", "panes": [{"kind": "table", "table": "files"}], "focus": 0, "selection": None},
                turn_id="turn-1",
            )
            emitted: list[tuple[str, dict[str, Any]]] = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None:
                    emitted.append(item)

        # tab_id stripped from model prompt
        assert "tab-alpha" not in str(prompts[0])
        assert "tab_id" not in str(prompts[0])

        expected_cmd = {
            "tab_id": "tab-alpha",
            "command": "open_panes",
            "args": {"panes": panes, "replace": True},
        }
        assert res.ui_commands == [expected_cmd]
        ui_events = [data for name, data in emitted if name == "ui_command"]
        assert ui_events == [expected_cmd]
        assert returns == [{"ok": True, "command": "open_panes", "replace": True, "panes": panes, "count": 2}]

        # turn_event tool_result preserves serializable panes preview list and summary keys
        tool_result_events = [
            ev["payload"] for ev in rt.store.events if ev["kind"] == "tool_result" and ev["payload"]["name"] == "open_panes"
        ]
        assert len(tool_result_events) == 1
        summary = tool_result_events[0]["result"]
        assert summary["ok"] is True
        assert summary["command"] == "open_panes"
        assert summary["replace"] is True
        assert summary["count"] == 2
        assert summary["panes"] == panes

        # Validation rejects unknown table when runtime.ops exists and invalid kind
        bad_model, _, bad_returns = _one_tool_model("open_panes", {"panes": [{"kind": "table", "table": "nonexistent"}]})
        bad_res = await run_agent_turn(rt, "Open missing table", model=bad_model, tab_id="tab-alpha")
        assert bad_res.ui_commands == []
        assert bad_returns[0]["ok"] is False
        assert "nonexistent" in bad_returns[0]["error"]

        bad_kind_model, _, bad_kind_returns = _one_tool_model("open_panes", {"panes": [{"kind": "bogus"}]})
        bad_kind_res = await run_agent_turn(rt, "Open bogus pane", model=bad_kind_model, tab_id="tab-alpha")
        assert bad_kind_res.ui_commands == []
        assert bad_kind_returns[0]["ok"] is False

        # Passes through cleanly when runtime.ops is absent
        rt_no_ops = _MockRuntime(include_ops=False)
        pass_model, _, pass_returns = _one_tool_model("open_panes", {"panes": [{"kind": "table", "table": "any_table"}], "replace": False})
        pass_res = await run_agent_turn(rt_no_ops, "Append pane", model=pass_model, tab_id="tab-beta")
        assert pass_returns[0]["ok"] is True
        assert pass_res.ui_commands == [{
            "tab_id": "tab-beta",
            "command": "open_panes",
            "args": {"panes": [{"kind": "table", "table": "any_table"}], "replace": False},
        }]

    asyncio.run(_run())


def test_select_row_emits_select_and_optional_source_or_group_panes() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        model, _, returns = _one_tool_model(
            "select_row",
            {"table": "contracts", "key": "row-42", "open_source": True},
        )
        with rt.events.subscription() as q:
            assert q is not None
            res = await run_agent_turn(rt, "Inspect contract row-42", model=model, tab_id="tab-src")
            emitted = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None:
                    emitted.append(item)

        expected = [
            {"tab_id": "tab-src", "command": "select_row", "args": {"table": "contracts", "key": "row-42"}},
            {"tab_id": "tab-src", "command": "open_panes", "args": {"panes": [{"kind": "source"}], "replace": False}},
        ]
        assert res.ui_commands == expected
        assert [d for n, d in emitted if n == "ui_command"] == expected
        assert returns == [{
            "ok": True,
            "command": "select_row",
            "table": "contracts",
            "key": "row-42",
            "open_source": True,
            "open_group": False,
        }]

        # open_group=True appends a group pane
        model_g, _, _ = _one_tool_model("select_row", {"table": "mentions", "key": "m-7", "open_group": True})
        res_g = await run_agent_turn(rt, "Open group", model=model_g, tab_id="tab-grp")
        assert res_g.ui_commands == [
            {"tab_id": "tab-grp", "command": "select_row", "args": {"table": "mentions", "key": "m-7"}},
            {"tab_id": "tab-grp", "command": "open_panes", "args": {"panes": [{"kind": "group"}], "replace": False}},
        ]

    asyncio.run(_run())


def test_group_curation_tools_call_edit_group_without_ui_commands_and_surface_errors() -> None:
    async def _run() -> None:
        rt = _MockRuntime(bound_group_tables={"mentions"})

        def _multi_group_model(messages, _info):
            step = sum(1 for m in messages for p in m.parts if isinstance(p, ToolReturnPart))
            if step == 0:
                return ModelResponse(parts=[ToolCallPart("rename_group", {"table": "mentions", "group_id": "g1", "label": "Acme Corp"})])
            if step == 1:
                return ModelResponse(parts=[ToolCallPart("merge_groups", {"table": "mentions", "group_id": "g2", "into": "g1"})])
            if step == 2:
                return ModelResponse(parts=[ToolCallPart("exclude_member", {"table": "mentions", "group_id": "g1", "cite": "doc.pdf#p2"})])
            if step == 3:
                return ModelResponse(parts=[ToolCallPart("rename_group", {"table": "contracts", "group_id": "g9", "label": "Invalid"})])
            return ModelResponse(parts=[TextPart("Updated groups.")])

        with rt.events.subscription() as q:
            assert q is not None
            res = await run_agent_turn(rt, "Curate mention groups", model=FunctionModel(_multi_group_model), tab_id="tab-g")
            emitted = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None:
                    emitted.append(item)

        assert res.ui_commands == []
        assert [d for n, d in emitted if n == "ui_command"] == []
        assert rt.group_edits == [
            ("labels", {"source_table": "mentions", "group_id": "g1", "label": "Acme Corp"}),
            ("merge", {"source_table": "mentions", "group_id": "g2", "into": "g1"}),
            ("exclude", {"source_table": "mentions", "group_id": "g1", "cite": "doc.pdf#p2"}),
        ]

        tool_returns = [
            p.content
            for m in res.all_messages
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        ]
        assert tool_returns[0] == {"ok": True, "table": "mentions", "group_id": "g1", "label": "Acme Corp"}
        assert tool_returns[1] == {"ok": True, "table": "mentions", "group_id": "g2", "into": "g1"}
        assert tool_returns[2] == {"ok": True, "table": "mentions", "group_id": "g1", "cite": "doc.pdf#p2"}
        assert tool_returns[3]["ok"] is False
        assert "not have an explicitly bound group column" in tool_returns[3]["error"]

    asyncio.run(_run())


def test_two_tabs_emit_strictly_isolated_tab_ids() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        model_a, _, _ = _one_tool_model("open_panes", {"panes": [{"kind": "table", "table": "files"}], "replace": True})
        model_b, _, _ = _one_tool_model("select_row", {"table": "contracts", "key": "c-9", "open_source": True})

        with rt.events.subscription() as q:
            assert q is not None
            res_a, res_b = await asyncio.gather(
                run_agent_turn(rt, "Open files", model=model_a, ui_context={"tab_id": "tab-A", "panes": []}),
                run_agent_turn(rt, "Select c-9", model=model_b, tab_id="tab-B", ui_context={"panes": []}),
            )
            bus_ui_events = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None and item[0] == "ui_command":
                    bus_ui_events.append(item[1])

        assert all(cmd["tab_id"] == "tab-A" for cmd in res_a.ui_commands)
        assert all(cmd["tab_id"] == "tab-B" for cmd in res_b.ui_commands)
        assert res_a.ui_commands == [{
            "tab_id": "tab-A",
            "command": "open_panes",
            "args": {"panes": [{"kind": "table", "table": "files"}], "replace": True},
        }]
        assert res_b.ui_commands == [
            {"tab_id": "tab-B", "command": "select_row", "args": {"table": "contracts", "key": "c-9"}},
            {"tab_id": "tab-B", "command": "open_panes", "args": {"panes": [{"kind": "source"}], "replace": False}},
        ]

        tab_a_bus = [e for e in bus_ui_events if e["tab_id"] == "tab-A"]
        tab_b_bus = [e for e in bus_ui_events if e["tab_id"] == "tab-B"]
        assert tab_a_bus == res_a.ui_commands
        assert tab_b_bus == res_b.ui_commands
        assert len(bus_ui_events) == 3

    asyncio.run(_run())


def test_make_agent_handler_forwards_tab_id_from_ui_context() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        model, _, _ = _one_tool_model("open_panes", {"panes": [{"kind": "search", "q": "budget"}], "replace": True}, reply="Opened search.")
        handler = make_agent_handler(rt, model=model)
        with rt.events.subscription() as q:
            assert q is not None
            await handler({
                "id": "turn-h1",
                "prompt": "Search budget",
                "ui_context": {"tab_id": "tab-handler", "panes": [], "focus": 0, "selection": None},
            })
            ui_events = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None and item[0] == "ui_command":
                    ui_events.append(item[1])

        assert ui_events == [{
            "tab_id": "tab-handler",
            "command": "open_panes",
            "args": {"panes": [{"kind": "search", "q": "budget"}], "replace": True},
        }]
        assert len(rt.completed_turns) == 1
        turn_id, output, messages_json, error = rt.completed_turns[0]
        assert turn_id == "turn-h1"
        assert output == "Opened search."
        assert messages_json and "open_panes" in messages_json
        assert error is None

    asyncio.run(_run())


def test_in_turn_ui_context_tracks_open_panes_and_select_row() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        new_pane = {"kind": "table", "table": "contracts", "as": "table", "filter": {"filter": ["status:open"]}}

        def _seq_model(messages, _info):
            step = sum(1 for m in messages for p in m.parts if isinstance(p, ToolReturnPart))
            if step == 0:
                return ModelResponse(parts=[ToolCallPart("open_panes", {"panes": [new_pane], "replace": True})])
            if step == 1:
                return ModelResponse(parts=[ToolCallPart("inspect_workspace", {})])
            if step == 2:
                return ModelResponse(parts=[ToolCallPart("open_panes", {"panes": [{"kind": "source"}], "replace": False})])
            if step == 3:
                # open_source=True should not duplicate the already-open source pane in ui_context.
                return ModelResponse(parts=[ToolCallPart("select_row", {"table": "contracts", "key": "contracts:c-1", "open_source": True})])
            if step == 4:
                return ModelResponse(parts=[ToolCallPart("inspect_workspace", {})])
            return ModelResponse(parts=[TextPart("Inspected.")])

        res = await run_agent_turn(
            rt,
            "Open filtered contracts and inspect",
            model=FunctionModel(_seq_model),
            ui_context={"tab_id": "tab-seq", "panes": [{"kind": "search", "q": "old"}], "focus": 0, "selection": None},
        )

        inspections = [
            p.content["ui_context"]
            for m in res.all_messages
            for p in m.parts
            if isinstance(p, ToolReturnPart) and p.tool_name == "inspect_workspace"
        ]
        assert len(inspections) == 2
        assert inspections[0]["panes"] == [new_pane]
        assert inspections[1]["panes"] == [new_pane, {"kind": "source"}]
        assert inspections[1]["selection"] == {"table": "contracts", "key": "contracts:c-1"}

    asyncio.run(_run())


def test_pane_filter_validation_rejects_malformed_shapes_and_accepts_valid_dict() -> None:
    async def _run() -> None:
        rt = _MockRuntime()
        valid_filter = {"q": "bridge", "missing": "notes", "filter": ["status:open"], "min": ["amount:100"], "blank": ["notes"]}
        bad_cases = [
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": "status:open"}]}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": {"filter": "status:open"}}]}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": {"bogus": "x"}}]}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": {"q": 123}}]}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": {"missing": 123}}]}),
            ("open_panes", {"panes": [{"kind": "table", "table": "contracts", "filter": {"min": [42]}}]}),
        ]

        for tool_name, args in bad_cases:
            model, _, returns = _one_tool_model(tool_name, args)
            res = await run_agent_turn(rt, "Try bad filter", model=model, tab_id="tab-f")
            assert res.ui_commands == []
            assert returns[0]["ok"] is False
            assert '{q?, q_col?, review?, missing?, filter?: ["col:value"], min?: ["col:value"], max?: ["col:value"], blank?: ["col"]}' in returns[0]["error"]

        ok_pane = {"kind": "table", "table": "contracts", "filter": valid_filter}
        ok_open_model, _, ok_open_returns = _one_tool_model("open_panes", {"panes": [ok_pane]})
        ok_open_res = await run_agent_turn(rt, "Open valid filter", model=ok_open_model, tab_id="tab-f")
        assert ok_open_returns[0]["ok"] is True
        assert ok_open_res.ui_commands[0]["args"]["panes"] == [ok_pane]

        ok_preview_model, _, ok_preview_returns = _one_tool_model(
            "show_preview",
            {"panes": [{"kind": "table", "table": "contracts", "filter": {"missing": "notes"}}]},
        )
        await run_agent_turn(rt, "Preview missing filter", model=ok_preview_model)
        assert ok_preview_returns[0]["ok"] is True
        assert ok_preview_returns[0]["previews"] == [{"kind": "table", "table": "contracts", "filter": {"missing": "notes"}}]

    asyncio.run(_run())


def test_ui_steering_tools_require_tab_id_while_server_mutations_do_not() -> None:
    async def _run() -> None:
        rt = _MockRuntime(bound_group_tables={"mentions"})

        def _steer_model(messages, _info):
            step = sum(1 for m in messages for p in m.parts if isinstance(p, ToolReturnPart))
            if step == 0:
                return ModelResponse(parts=[ToolCallPart("open_panes", {"panes": [{"kind": "table", "table": "files"}]})])
            if step == 1:
                return ModelResponse(parts=[ToolCallPart("select_row", {"table": "contracts", "key": "contracts:c-1", "open_source": True})])
            if step == 2:
                return ModelResponse(parts=[ToolCallPart("rename_group", {"table": "mentions", "group_id": "g1", "label": "Acme"})])
            return ModelResponse(parts=[TextPart("Checked.")])

        with rt.events.subscription() as q:
            assert q is not None
            res = await run_agent_turn(rt, "Run without tab_id", model=FunctionModel(_steer_model), tab_id=None, ui_context={})
            bus_ui_events = []
            while not q.empty():
                item = q.get_nowait()
                if item is not None and item[0] == "ui_command":
                    bus_ui_events.append(item[1])

        assert res.ui_commands == []
        assert bus_ui_events == []

        returns = [p.content for m in res.all_messages for p in m.parts if isinstance(p, ToolReturnPart)]
        for idx in (0, 1):
            assert returns[idx]["ok"] is False
            assert returns[idx]["error"] == "No active browser tab_id in ui_context; cannot steer browser panes without a target tab."
        assert returns[2]["ok"] is True
        assert rt.group_edits == [("labels", {"source_table": "mentions", "group_id": "g1", "label": "Acme"})]

    asyncio.run(_run())
