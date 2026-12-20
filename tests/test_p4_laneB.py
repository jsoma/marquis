"""Tests for #17665 Lane B: pre-flight action countdown, redaction, and sample_frames skip."""
from __future__ import annotations

import time
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from starlette.testclient import TestClient

from marquis.agent import make_agent_handler
from marquis.jobs import ActionStoppedError
from marquis.server import ShellRuntime, create_app


def _wait_turn(client: TestClient, turn_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = client.get(f"/api/turns/{turn_id}").json()
        if turn["status"] in ("done", "error", "needs_input"):
            return turn
        time.sleep(0.02)
    raise AssertionError(f"turn {turn_id} did not finish")


def _wait_job(rt: ShellRuntime, job_id: str, statuses: set[str], timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = rt.jobs.get_job(job_id)
        if job and job["status"] in statuses:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not reach {statuses}: {rt.jobs.get_job(job_id)}")


def test_countdown_env_default_and_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("MARQUIS_ACTION_COUNTDOWN_SECONDS", raising=False)
    with ShellRuntime(tmp_path / "p1") as rt:
        assert rt.action_countdown_seconds == 3.5

    monkeypatch.setenv("MARQUIS_ACTION_COUNTDOWN_SECONDS", "1.25")
    with ShellRuntime(tmp_path / "p2") as rt:
        assert rt.action_countdown_seconds == 1.25

    monkeypatch.setenv("MARQUIS_ACTION_COUNTDOWN_SECONDS", "not-a-number")
    with ShellRuntime(tmp_path / "p3") as rt:
        assert rt.action_countdown_seconds == 3.5


def test_agent_action_countdown_passes_countdown_and_redacts_params(tmp_path: Path, monkeypatch) -> None:
    seen_events: list[tuple[str, dict]] = []
    started_calls: list[tuple[str, dict, dict]] = []
    calls = 0

    def model(_messages, _info):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart(
                "run_action",
                {"name": "classify", "params": {"table": "tags", "labels": ["a"], "api_key": "top-secret-key"}},
            )])
        return ModelResponse(parts=[TextPart("Started classify.")])

    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=0.3) as rt:
        def fake_start(name: str, params: dict, **kwargs):
            started_calls.append((name, dict(params), dict(kwargs)))
            return {"ok": True, "job_id": "job_cd_1", "action": name, "status": "pending"}

        monkeypatch.setattr(rt.jobs, "start", fake_start)
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        orig_publish = rt.events.publish

        def spy_publish(kind, payload):
            seen_events.append((kind, payload))
            return orig_publish(kind, payload)

        rt.events.publish = spy_publish
        with TestClient(create_app(rt)) as client:
            res = client.post("/api/ask", json={"prompt": "run classify"}).json()
            turn = _wait_turn(client, res["turn_id"])
            assert turn["status"] == "done"

            tool_results = [e["payload"] for e in turn["events"] if e["kind"] == "tool_result"]
            assert tool_results and tool_results[0]["result"]["status"] == "pending"
            assert tool_results[0]["result"]["job_id"] == "job_cd_1"

    assert len(started_calls) == 1
    action_name, _params, kwargs = started_calls[0]
    assert action_name == "classify"
    assert kwargs["countdown_seconds"] == 0.3
    assert kwargs["agent"] is True
    assert "top-secret-key" not in str(seen_events)
    assert "top-secret-key" not in str(turn["events"])


def test_countdown_cancel_and_missing_start_endpoints(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=10.0) as rt:
        with TestClient(create_app(rt)) as client:
            job1 = rt.jobs.start("classify", {"table": "tags", "labels": ["a"]}, countdown_seconds=10.0)["job_id"]
            assert rt.jobs.get_job(job1)["status"] == "pending"

            stop_res = client.post(f"/api/jobs/{job1}/stop").json()
            assert stop_res == {"ok": True, "job_id": job1, "stopped": True}
            stopped = _wait_job(rt, job1, {"stopped", "done", "error"})
            assert stopped["status"] == "stopped"
            assert client.post(f"/api/jobs/{job1}/start").json()["started"] is False
            assert client.post("/api/jobs/job_missing/start").status_code == 404


def test_countdown_wait_true_cancel_and_sample_frames_skip(tmp_path: Path, monkeypatch) -> None:
    calls = 0
    seen_run_kwargs: list[tuple[str, dict]] = []
    seen_start_kwargs: list[tuple[str, dict]] = []

    def model(_messages, _info):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart("run_action", {"name": "classify", "params": {}, "wait": True})])
        if calls == 2:
            return ModelResponse(parts=[TextPart("Cancelled as requested.")])
        if calls == 3:
            return ModelResponse(parts=[ToolCallPart("run_action", {"name": "sample_frames", "params": {}})])
        return ModelResponse(parts=[TextPart("Frames done.")])

    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=10.0) as rt:
        def fake_run(name: str, params: dict | None = None, **kwargs):
            seen_run_kwargs.append((name, dict(kwargs)))
            raise ActionStoppedError("Stopped", action=name)

        def fake_start(name: str, params: dict, **kwargs):
            seen_start_kwargs.append((name, dict(kwargs)))
            return {"ok": True, "job_id": "job_sf1", "action": name, "status": "done", "result": {"message": "frames_ok"}}

        monkeypatch.setattr(rt.jobs, "run", fake_run)
        monkeypatch.setattr(rt.jobs, "start", fake_start)
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))

        with TestClient(create_app(rt)) as client:
            res = client.post("/api/ask", json={"prompt": "sync run"}).json()
            turn = _wait_turn(client, res["turn_id"])
            assert turn["status"] == "done"
            tool_res = [e["payload"]["result"] for e in turn["events"] if e["kind"] == "tool_result"][0]
            assert tool_res["ok"] is False and tool_res["cancelled"] is True
            assert seen_run_kwargs[0][0] == "classify"
            assert seen_run_kwargs[0][1]["countdown_seconds"] == 10.0

            # sample_frames skips the 10s countdown even inside an agent turn.
            res_f = client.post("/api/ask", json={"prompt": "sample video frames"}).json()
            turn_f = _wait_turn(client, res_f["turn_id"], timeout=5.0)
            assert turn_f["status"] == "done"
            assert seen_start_kwargs[0][0] == "sample_frames"
            assert "countdown_seconds" not in seen_start_kwargs[0][1]
            assert seen_start_kwargs[0][1]["wait_seconds"] == 30


def test_countdown_log_setup_failure_finishes_as_error_and_leaves_active(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=10.0) as rt:
        logs_path = rt.project_dir / "logs"
        logs_path.write_text("blocker-file", encoding="utf-8")

        res = rt.jobs.start("classify", {"table": "tags", "labels": ["a"]}, countdown_seconds=10.0)
        job_id = res["job_id"]
        assert rt.jobs.get_job(job_id)["status"] == "pending"
        assert rt.jobs.start_job_now(job_id) is True

        failed = _wait_job(rt, job_id, {"error", "done", "stopped"}, timeout=5.0)
        assert failed["status"] == "error", failed
        assert rt.jobs.stop_job(job_id) is False
        assert not [j for j in rt.jobs.list_jobs() if j["status"] in ("pending", "running")]
        assert logs_path.read_text(encoding="utf-8") == "blocker-file"


def test_countdown_pending_params_canonicalize_aliases_and_preserve_auto_enrich_output(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj", action_countdown_seconds=10.0) as rt:
        # 1. classify with output_table + prompt aliases -> canonical table + instruction
        j1 = rt.jobs.start(
            "classify",
            {"source_table": "docs", "output_table": "tags", "prompt": "Sort them", "labels": ["City, State", "Other"]},
            countdown_seconds=10.0,
        )["job_id"]
        p1 = rt.jobs.get_job(j1)["params"]
        assert p1["table"] == "tags"
        assert p1["instruction"] == "Sort them"
        assert p1["labels"] == ["City, State", "Other"]
        assert "output_table" not in p1 and "prompt" not in p1
        rt.jobs.stop_job(j1)

        # 2. enrich with table + column aliases (no explicit output_table) -> canonical source_table + fields, auto output stays omitted
        j2 = rt.jobs.start(
            "enrich",
            {"table": "cities", "column": "region", "prompt": "Find region"},
            countdown_seconds=10.0,
        )["job_id"]
        p2 = rt.jobs.get_job(j2)["params"]
        assert p2["source_table"] == "cities"
        assert p2["fields"] == {"region": "VARCHAR"}
        assert p2["instruction"] == "Find region"
        assert "output_table" not in p2 and "table" not in p2 and "column" not in p2
        rt.jobs.stop_job(j2)

        # 3. enrich with explicit output_table -> preserved
        j3 = rt.jobs.start(
            "enrich",
            {"source_table": "cities", "output_table": "cities_custom", "column": "region"},
            countdown_seconds=10.0,
        )["job_id"]
        p3 = rt.jobs.get_job(j3)["params"]
        assert p3["source_table"] == "cities"
        assert p3["output_table"] == "cities_custom"
        assert p3["fields"] == {"region": "VARCHAR"}
        rt.jobs.stop_job(j3)


def test_describe_action_attaches_field_types_and_aliases(tmp_path: Path) -> None:
    from marquis.actions.helpers import FIELD_TYPES, FIELD_TYPE_ALIASES

    with ShellRuntime(tmp_path / "proj") as rt:
        action_name = "extract_fields" if "extract_fields" in rt.jobs.list_actions() else "extract"
        meta = rt.jobs.describe_action(action_name)
        fields_param = next(p for p in meta["params"] if p["name"] == "fields")
        assert fields_param["field_types"] == list(FIELD_TYPES)
        assert fields_param["field_type_aliases"] == dict(FIELD_TYPE_ALIASES)
