import asyncio
import json

from pydantic_ai.messages import ModelResponse, TextPart, ThinkingPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from conftest import fake_action
from marquis import actions
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime
from marquis.store import Store


def _layer(action, params):
    return dict(source_table="countries", layer_name="points", columns=["lat", "lon"],
                mode="geocode", join_col="Country", cache_table="_geocode_demo")


def _normalize(action, params):
    return dict(params or {}), _layer(action, params)


def test_key_prompt_stops_model_and_replays_redacted_events(tmp_path, monkeypatch):
    secret_file = tmp_path / "secrets"
    secret_file.write_text("OTHER_API_KEY=test-credential\n")
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(secret_file))
    monkeypatch.setattr(actions, "normalize_starter", _normalize)
    calls = []

    def model(messages, info):
        calls.append(1)
        if len(calls) > 1:
            return ModelResponse(parts=[TextPart("Switched provider")])
        args = dict(name="geocode", wait=True, params=dict(table="countries", address_column="Country",
                    api_key="invented-value", options={"token": "another-value"}, note="test-credential"))
        return ModelResponse(parts=[ThinkingPart("private-example"),
                                    TextPart("Mapping Country with test-credential"), ToolCallPart("run_action", args)])

    with ShellRuntime(tmp_path) as rt:
        fake_action(rt, "geocode", """
def run(bucket, params):
    return {"missing_secret": {"env_var": "GEOCODIO_API_KEY", "provider": "geocodio", "alternatives": ["photon"]}}
""")
        sent = []
        monkeypatch.setattr(rt.events, "publish", lambda name, data: sent.append((name, data)))
        turn = rt.store.create_turn("map countries")
        asyncio.run(make_agent_handler(rt, model=FunctionModel(model))(turn))
        done = rt.store.get_turn(turn["id"])
        assert done["status"] == "done", done
        assert len(calls) == 1
        assert "geocodio" in done["reply"]
        assert rt.store.list_derived_columns() == []
        job, = rt.jobs.list_jobs()
        assert job["status"] == "needs_input" and job["turn_id"] == turn["id"]
        assert job["title"] == "Geocode Country (geocodio)"
        events = done["events"]
        assert events == [data for name, data in sent if name == "turn_event"]
        assert [e["kind"] for e in events] == ["thinking", "thinking", "tool_call", "secret_request", "tool_result"]
        assert events[1]["payload"]["text"] == "Mapping Country with [redacted]"
        assert events[3]["payload"]["job_id"] == job["id"]
        assert events[2]["payload"]["tool_call_id"] == events[4]["payload"]["tool_call_id"]
        for value in ("private-example", "invented-value", "another-value", "test-credential"):
            assert value not in json.dumps(sent)
    store = Store(tmp_path / "shell.db")
    try:
        assert store.list_turns() == [done]
    finally:
        store.close()


def test_job_metadata_and_overlay_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "normalize_starter", _normalize)
    with ShellRuntime(tmp_path) as rt:
        fake_action(rt, "geocode", """
def run(bucket, params):
    return {"table": "points_2", "open_table": "countries", "matched": 181, "total": 188, "missing": 7, "missing_col": "lat"}
""")
        turn = rt.store.create_turn("map")
        snapshots = []
        def record(name, data):
            if name == "data_changed":
                snapshots.append(rt.ops.derived_layers("countries"))
        monkeypatch.setattr(rt.events, "publish", record)
        result = rt.jobs.start("geocode", {"table": "countries", "address_column": "Country"},
                               wait_seconds=30, agent=True, turn_id=turn["id"])
        job = rt.jobs.get_job(result["job_id"])
        assert job["turn_id"] == turn["id"] and job["target_columns"] == ["lat", "lon"]
        assert job["open_table"] == "countries" and job["table"] == "points_2"
        assert [job[k] for k in ("matched", "missing", "total", "missing_col")] == [181, 7, 188, "lat"]
        assert snapshots[0][0]["status"] == "running"
        layer, = snapshots[-1]
        assert layer["layer_name"] == "points_2" and layer["status"] == "done"
        rt.store.register_columns("retry", layer)
        rt.store.finish_columns("retry", "error", False)
        assert rt.store.list_derived_columns() == [layer]


def test_retry_belongs_to_original_turn(tmp_path, monkeypatch):
    from time import monotonic, sleep
    from starlette.testclient import TestClient
    from marquis.server import create_app

    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "keys"))
    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        fake_action(rt, "demo", """
def run(bucket, params):
    return {"missing_secret": {"provider": "demo", "env_var": "DEMO_API_KEY", "alternatives": []}}
""")
        original = rt.store.create_turn("map")
        rt.complete_turn(original["id"], "Started")
        latest = rt.store.create_turn("something else")
        path = "/api/actions/demo?background=1&turn_id="
        assert client.post(path + "bogus", json={}).status_code == 404
        res = client.post(path + original["id"], json={})
        assert res.status_code == 202
        job_id = res.json()["job_id"]
        deadline = monotonic() + 15
        while rt.jobs.get_job(job_id)["status"] == "running" and monotonic() < deadline:
            sleep(.05)
        assert rt.jobs.get_job(job_id)["turn_id"] == original["id"]
        event, = client.get("/api/turns/" + original["id"]).json()["events"]
        assert event["kind"] == "secret_request" and event["payload"]["job_id"] == job_id
        assert rt.store.get_turn(latest["id"])["events"] == []


def test_partial_geocode_keeps_allocated_output_on_cache_progress(tmp_path, monkeypatch):
    import pytest
    from marquis.jobs import ActionFailedError

    monkeypatch.setattr(actions, "normalize_starter", _normalize)
    with ShellRuntime(tmp_path) as rt:
        fake_action(rt, "geocode", """
from marquis._action_runner import report_progress

def run(bucket, params):
    report_progress({"layer": "points_2"})
    report_progress({"layer": "_geocode_demo", "committed": True, "done": 1})
    raise ValueError("interrupted")
""")
        partial = []
        def observe(name, data):
            if name == "data_changed" and data.get("partial"):
                partial.extend(rt.ops.derived_layers("countries"))
        monkeypatch.setattr(rt.events, "publish", observe)
        with pytest.raises(ActionFailedError, match="interrupted"):
            rt.jobs.run("geocode", {"table": "countries", "address_column": "Country", "provider": None})
        final, = rt.store.list_derived_columns()
        assert partial[0]["layer_name"] == final["layer_name"] == "points_2"
        assert final["status"] == "error" and final["cache_table"] == "_geocode_demo"
        assert rt.jobs.list_jobs()[0]["title"] == "Geocode Country (geocodio)"


def test_restart_ends_pending_columns_without_losing_partial_data(tmp_path):
    with ShellRuntime(tmp_path) as rt:
        rt.store.register_columns("old", _layer("geocode", {}))
    with ShellRuntime(tmp_path) as rt:
        layer, = rt.store.list_derived_columns()
        assert layer["status"] == "stopped"
        assert layer["cache_table"] == "_geocode_demo"
