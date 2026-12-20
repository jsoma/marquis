"""Focused tests for Phase 2 Lane 2: PDF visual routing, sample_frames wait, fail-fast schema, and tool summaries."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from starlette.testclient import TestClient

from marquis.agent import _tool_summary, create_agent, make_agent_handler
from marquis.server import ShellRuntime, create_app
from test_chat_inputs import ask


def test_pdf_choice_card_maps_pdf_label_to_images_mode(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []
    ran: list[tuple[str, dict]] = []

    def model(messages, info):
        calls.append(str(messages))
        if len(calls) <= 2:
            return ModelResponse(parts=[ToolCallPart("run_action", dict(
                name="extract_fields", wait=True, params=dict(files=["check-19.pdf"], input_mode="text")
            ))])
        return ModelResponse(parts=[TextPart("Done")])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        monkeypatch.setattr(rt.jobs, "describe_action", lambda name: {"params": [{"name": "files"}, {"name": "input_mode"}]})

        def fake_run(name: str, params: dict | None = None, **_kwargs):
            ran.append((name, dict(params or {})))
            return {"ok": True, "action": name, "status": "done", "result": {"table": (params or {}).get("input_mode")}}

        monkeypatch.setattr(rt.jobs, "run", fake_run)
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        turn = ask(client, prompt="Extract check invoices")
        question, = [e["payload"] for e in turn["events"] if e["kind"] == "user_question"]
        assert [o["id"] for o in question["options"]] == ["text", "images"]
        ask(client, prompt="PDF", question_id=question["question_id"])
        assert ran == [("extract_fields", {"files": ["check-19.pdf"], "input_mode": "images"})]


def test_run_action_fails_fast_on_invalid_extract_schema() -> None:
    started: list[tuple[str, dict]] = []

    class FakeJobs:
        def describe_action(self, name: str):
            return {"params": [{"name": "table"}, {"name": "fields"}]}

        def start(self, name: str, params: dict, **_kwargs):
            started.append((name, dict(params)))
            return {"ok": True, "job_id": "job_bad", "action": name, "status": "running"}

    ctx = SimpleNamespace(deps=SimpleNamespace(runtime=SimpleNamespace(jobs=FakeJobs()), turn_id=None, pdf_mode="text", needs_pdf_choice=False))
    agent = create_agent("test")
    tool = agent._function_toolset.tools["run_action"].function
    res = tool(ctx, "extract_fields", {
        "table": "bad_out",
        "fields": [{"name": "bad_col", "type": "totally_invalid_type"}],
    }, wait=False)
    assert res["ok"] is False
    assert "totally_invalid_type" in res["error"]
    assert started == []


def test_run_action_sample_frames_waits_synchronously_for_fast_completion() -> None:
    seen_waits: list[float] = []

    class FakeJobs:
        def describe_action(self, name: str):
            return {"params": [{"name": "every"}]}

        def start(self, name: str, params: dict, *, wait_seconds: float = 0, **_kwargs):
            seen_waits.append(wait_seconds)
            return {"ok": True, "job_id": "job_f1", "action": name, "status": "done", "result": {"table": "frames", "rows": 12}}

    ctx = SimpleNamespace(deps=SimpleNamespace(runtime=SimpleNamespace(jobs=FakeJobs()), turn_id="t1", pdf_mode=None, needs_pdf_choice=False))
    agent = create_agent("test")
    tool = agent._function_toolset.tools["run_action"].function
    res = tool(ctx, "sample_frames", {"every": 5}, wait=False)
    assert seen_waits == [30]
    assert res["status"] == "done" and res["result"]["rows"] == 12


def test_tool_summary_includes_similarity_matches_and_messages() -> None:
    sim = _tool_summary({
        "ok": True,
        "mode": "visual",
        "scanned_candidates": 12,
        "total_candidates": 12,
        "coverage_complete": True,
        "matches": [
            {"file": "check-19.pdf", "similarity_pct": 96.4},
            {"file": "check-20.pdf", "similarity_pct": 95.1},
        ],
    })
    assert sim == {
        "ok": True,
        "mode": "visual",
        "scanned_candidates": 12,
        "total_candidates": 12,
        "coverage_complete": True,
        "matches": 2,
        "top_files": ["check-19.pdf", "check-20.pdf"],
    }

    zero = _tool_summary({"ok": True, "result": {"rows": 0, "message": "No matching document text."}})
    assert zero["rows"] == 0 and zero["message"] == "No matching document text."
