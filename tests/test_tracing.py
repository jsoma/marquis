"""Behavior tests for opt-in Logfire tracing in Marquis."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import logfire
import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from conftest import fake_action
from marquis.agent import create_agent, make_agent_handler, run_agent_turn
from marquis.cli import build_parser
from marquis.server import ShellRuntime, ShellServer
from marquis.tracing import (
    attach_trace_carrier,
    attach_trace_from_env,
    capture_trace_carrier,
    configure_tracing,
    flush_tracing,
    inject_trace_env,
    is_content_capture_enabled,
    is_tracing_enabled,
    resolve_capture_content,
    resolve_logfire_credentials,
    resolve_logfire_token,
    trace_span,
)


@pytest.fixture(autouse=True)
def _clean_tracing_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Ensure every test starts and ends with clean, unconfigured tracing state."""
    env_keys = (
        "LOGFIRE_TOKEN",
        "LOGFIRE_API_KEY",
        "MARQUIS_LOGFIRE_ENV",
        "MARQUIS_NO_LOGFIRE",
        "MARQUIS_TRACE_CONTENT",
        "MARQUIS_TRACEPARENT",
        "MARQUIS_TRACESTATE",
        "TRACEPARENT",
        "TRACESTATE",
    )
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)
    configure_tracing()
    yield
    for key in env_keys:
        os.environ.pop(key, None)
    configure_tracing()


def _configure_memory_exporter(*, capture_content: bool = False, instrument_pydantic_ai: bool = True) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    ok = configure_tracing(
        service_name="marquis-test",
        capture_content=capture_content,
        send_to_logfire=False,
        console=False,
        additional_span_processors=[SimpleSpanProcessor(exporter)],
        instrument_pydantic_ai=instrument_pydantic_ai,
    )
    assert ok is True
    return exporter


def _install_child_sitecustomize(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: str) -> Path:
    stub_dir = tmp_path / "_trace_sitecustomize"
    stub_dir.mkdir(parents=True, exist_ok=True)
    path = stub_dir / "sitecustomize.py"
    path.write_text(code, encoding="utf-8")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}{os.pathsep}{existing}" if existing else str(stub_dir))
    return path


# ---------------------------------------------------------------------------
# 1. Strict no-op & credential/content resolution
# ---------------------------------------------------------------------------


def test_unconfigured_tracing_is_strict_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Even if ~/.config/logfire/.env exists, tracing must NEVER silently load it.
    fake_home = tmp_path / "home"
    default_env = fake_home / ".config" / "logfire" / ".env"
    default_env.parent.mkdir(parents=True)
    default_env.write_text("LOGFIRE_API_KEY=pylf_v2_us_should_never_be_read\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))

    assert resolve_logfire_token() is None
    assert configure_tracing() is False
    assert is_tracing_enabled() is False
    assert is_content_capture_enabled() is False
    assert capture_trace_carrier() == {}

    with trace_span("marquis.noop", sample="x") as span:
        span.set_attribute("count", 1)
        span.set_attributes({"a": 2})
        env = inject_trace_env({"EXISTING": "1"})
        assert env == {"EXISTING": "1"}

    with attach_trace_carrier({"traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"}):
        assert is_tracing_enabled() is False
    with attach_trace_from_env({"MARQUIS_TRACEPARENT": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"}):
        assert is_tracing_enabled() is False
    flush_tracing()


def test_token_resolution_precedence_and_credential_kind(tmp_path: Path) -> None:
    env_file = tmp_path / "logfire.env"
    env_file.write_text(
        '# comment\nexport LOGFIRE_API_KEY="pylf_v2_us_from_file"\n',
        encoding="utf-8",
    )
    env_file_both = tmp_path / "logfire_both.env"
    env_file_both.write_text(
        "LOGFIRE_TOKEN='pylf_v1_us_file_tok'\nLOGFIRE_API_KEY=pylf_v2_us_file_key\n",
        encoding="utf-8",
    )

    # 1. Explicit token beats everything
    assert resolve_logfire_token(
        token="pylf_v1_us_explicit",
        env={"LOGFIRE_TOKEN": "pylf_v1_us_env_tok", "LOGFIRE_API_KEY": "pylf_v2_us_env_key"},
        env_file=env_file,
    ) == "pylf_v1_us_explicit"

    # 2. LOGFIRE_TOKEN beats LOGFIRE_API_KEY and env_file
    assert resolve_logfire_token(
        env={"LOGFIRE_TOKEN": "pylf_v1_us_env_tok", "LOGFIRE_API_KEY": "pylf_v2_us_env_key"},
        env_file=env_file,
    ) == "pylf_v1_us_env_tok"

    # 3. LOGFIRE_API_KEY beats env_file
    tok, kind = resolve_logfire_credentials(
        env={"LOGFIRE_API_KEY": "pylf_v2_us_env_key"},
        env_file=env_file_both,
    )
    assert tok == "pylf_v2_us_env_key"
    assert kind == "api_key"

    # 4. Explicit env_file and MARQUIS_LOGFIRE_ENV work when env vars absent
    tok_f, kind_f = resolve_logfire_credentials(env={}, env_file=env_file)
    assert tok_f == "pylf_v2_us_from_file"
    assert kind_f == "api_key"

    assert resolve_logfire_token(env={"MARQUIS_LOGFIRE_ENV": str(env_file_both)}) == "pylf_v1_us_file_tok"

    # 5. Missing env file cleanly returns None
    assert resolve_logfire_token(env={}, env_file=tmp_path / "missing.env") is None


def test_configure_passes_api_key_vs_token_accurately(tmp_path: Path) -> None:
    exporter = InMemorySpanExporter()
    api_env = tmp_path / "api.env"
    api_env.write_text("LOGFIRE_API_KEY=pylf_v2_us_fake_api_key\n", encoding="utf-8")

    assert configure_tracing(
        service_name="marquis-api-key-test",
        env_file=api_env,
        send_to_logfire=False,
        console=False,
        additional_span_processors=[SimpleSpanProcessor(exporter)],
        instrument_pydantic_ai=False,
    )
    assert logfire.DEFAULT_LOGFIRE_INSTANCE.config.api_key == "pylf_v2_us_fake_api_key"
    assert logfire.DEFAULT_LOGFIRE_INSTANCE.config.token is None

    assert configure_tracing(
        service_name="marquis-token-test",
        token="pylf_v1_us_fake_write_token",
        send_to_logfire=False,
        console=False,
        additional_span_processors=[SimpleSpanProcessor(exporter)],
        instrument_pydantic_ai=False,
    )
    assert logfire.DEFAULT_LOGFIRE_INSTANCE.config.token == "pylf_v1_us_fake_write_token"


def test_capture_content_and_cli_flags() -> None:
    assert resolve_capture_content(env={}) is False
    assert resolve_capture_content(env={"MARQUIS_TRACE_CONTENT": "0"}) is False
    assert resolve_capture_content(env={"MARQUIS_TRACE_CONTENT": "false"}) is False
    for val in ("1", "true", "TRUE", "yes", "On"):
        assert resolve_capture_content(env={"MARQUIS_TRACE_CONTENT": val}) is True
    assert resolve_capture_content(capture_content=False, env={"MARQUIS_TRACE_CONTENT": "1"}) is False
    assert resolve_capture_content(capture_content=True, env={}) is True

    args = build_parser().parse_args(["--logfire-env", "/tmp/lf.env", "--trace-content"])
    assert args.logfire_env == Path("/tmp/lf.env")
    assert args.trace_content is True


def test_cli_main_exports_logfire_env_and_flushes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import marquis.cli as cli_mod

    env_file = tmp_path / "cli.env"
    env_file.write_text("LOGFIRE_TOKEN=pylf_v1_us_cli_tok\n", encoding="utf-8")

    calls: dict[str, Any] = {"configured": [], "flushed": 0}

    def _fake_configure(**kwargs: Any) -> bool:
        calls["configured"].append(kwargs)
        return True

    def _fake_flush() -> None:
        calls["flushed"] += 1

    class _DummyServer:
        url = "http://127.0.0.1:0/"

        def __init__(self, runtime: Any, *, host: str, port: int) -> None:
            del runtime, host, port

        def __enter__(self) -> _DummyServer:
            raise KeyboardInterrupt

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(cli_mod, "configure_tracing", _fake_configure)
    monkeypatch.setattr(cli_mod, "flush_tracing", _fake_flush)
    monkeypatch.setattr(cli_mod, "ShellServer", _DummyServer)

    rc = cli_mod.main(
        [
            "--project",
            str(tmp_path / "cli_proj"),
            "--port",
            "0",
            "--logfire-env",
            str(env_file),
            "--trace-content",
        ]
    )
    assert rc == 0
    assert os.environ.get("LOGFIRE_TOKEN") == "pylf_v1_us_cli_tok"
    assert os.environ.get("MARQUIS_TRACE_CONTENT") == "1"
    assert len(calls["configured"]) == 1
    assert calls["configured"][0]["env_file"] == env_file
    assert calls["configured"][0]["capture_content"] is True
    assert calls["flushed"] == 1


def test_cli_defaults_logfire_on_and_supports_opt_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import marquis.cli as cli_mod

    default_env = tmp_path / "default_logfire.env"
    default_env.write_text("LOGFIRE_API_KEY=pylf_v2_us_default_dev_key\n", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "DEFAULT_LOGFIRE_ENV", default_env)

    calls: list[dict[str, Any]] = []

    def _fake_configure(**kwargs: Any) -> bool:
        calls.append(kwargs)
        return True

    class _DummyServer:
        url = "http://127.0.0.1:0/"

        def __init__(self, runtime: Any, *, host: str, port: int) -> None:
            del runtime, host, port

        def __enter__(self) -> _DummyServer:
            raise KeyboardInterrupt

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(cli_mod, "configure_tracing", _fake_configure)
    monkeypatch.setattr(cli_mod, "flush_tracing", lambda: None)
    monkeypatch.setattr(cli_mod, "ShellServer", _DummyServer)

    # 1. Default CLI launch auto-loads DEFAULT_LOGFIRE_ENV and enables content capture.
    assert cli_mod.main(["--project", str(tmp_path / "p1"), "--port", "0"]) == 0
    assert os.environ.get("LOGFIRE_API_KEY") == "pylf_v2_us_default_dev_key"
    assert os.environ.get("MARQUIS_TRACE_CONTENT") == "1"
    assert len(calls) == 1
    assert calls[0]["env_file"] == default_env
    assert calls[0]["capture_content"] is True

    # 2. --no-trace-content keeps Logfire active but disables content capture.
    monkeypatch.delenv("LOGFIRE_API_KEY", raising=False)
    monkeypatch.delenv("MARQUIS_TRACE_CONTENT", raising=False)
    calls.clear()
    assert cli_mod.main(["--project", str(tmp_path / "p2"), "--port", "0", "--no-trace-content"]) == 0
    assert os.environ.get("MARQUIS_TRACE_CONTENT") == "0"
    assert len(calls) == 1
    assert calls[0]["capture_content"] is False

    # 3. --no-logfire skips configure_tracing completely and sets MARQUIS_NO_LOGFIRE=1 for subprocesses.
    monkeypatch.delenv("LOGFIRE_API_KEY", raising=False)
    monkeypatch.delenv("MARQUIS_TRACE_CONTENT", raising=False)
    monkeypatch.delenv("MARQUIS_NO_LOGFIRE", raising=False)
    calls.clear()
    assert cli_mod.main(["--project", str(tmp_path / "p3"), "--port", "0", "--no-logfire"]) == 0
    assert calls == []
    assert "LOGFIRE_API_KEY" not in os.environ
    assert os.environ.get("MARQUIS_NO_LOGFIRE") == "1"
    monkeypatch.setenv("LOGFIRE_TOKEN", "pylf_v1_us_blocked")
    assert configure_tracing(instrument_pydantic_ai=False) is False


# ---------------------------------------------------------------------------
# 2. Real create_agent + run_agent_turn + ClearToolResults over 5 turns
# ---------------------------------------------------------------------------


def _seed_30_row_table(rt: ShellRuntime) -> None:
    # 30 rows with rich text columns so turn 1's 25-row SQL preview + turn 2 history
    # naturally exceed ClearToolResults(max_tokens=16_000, keep_turns=3) before the retention window expires.
    rows = [
        {
            "id": i,
            "code": f"ROW_{i:02d}_MARKER",
            "body_a": f"ROW_{i:02d}_A " + ("alpha-record " * 20),
            "body_b": f"ROW_{i:02d}_B " + ("beta-record " * 20),
            "body_c": f"ROW_{i:02d}_C " + ("gamma-record " * 20),
            "body_d": f"ROW_{i:02d}_D " + ("delta-record " * 20),
        }
        for i in range(1, 31)
    ]
    rt.bucket.add_table("ledger_records", rows, key="id")


async def _run_five_turns_with_sql(rt: ShellRuntime) -> Any:
    state = {"calls": 0}

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        state["calls"] += 1
        n = state["calls"]
        if n == 1:
            return ModelResponse(
                parts=[ToolCallPart("run_sql", {"sql": "SELECT id, code, body_a, body_b, body_c, body_d FROM ledger_records ORDER BY id"})]
            )
        if n == 2:
            return ModelResponse(parts=[TextPart("Turn 1 complete after reading ledger.")])
        if n == 3:
            # Second tool call on turn 2 adds enough tokens across turns 1 + 2 to trip max_tokens=16_000 on turn 3.
            return ModelResponse(
                parts=[ToolCallPart("run_sql", {"sql": "SELECT id, code, body_a, body_b, body_c, body_d FROM ledger_records ORDER BY id DESC"})]
            )
        # Keep pressure above the threshold even while the recent turns are protected.
        return ModelResponse(
            parts=[TextPart(f"Turn {n - 2} complete.")],
            usage=RequestUsage(input_tokens=20_000, output_tokens=50),
        )

    agent = create_agent(FunctionModel(_model_fn))
    prompts = ("Inspect the 30 ledger rows", "Run reverse check", "Summarize findings", "Check totals", "Finish")
    for i, prompt in enumerate(prompts, 1):
        result = await run_agent_turn(rt, prompt, agent=agent, ui_context={"panes": [{"kind":"table"}], "focus": 0}, reset_history=i == 1)
        rt.store.complete_turn(rt.store.create_turn(f"t{i}")["id"], result.output, messages_json=result.messages_json)
        if i == 4:
            assert "[tool result cleared]" not in result.messages_json
    return result


def test_five_turn_clear_tool_results_capture_content_true(tmp_path: Path) -> None:
    exporter = _configure_memory_exporter(capture_content=True, instrument_pydantic_ai=True)
    assert is_content_capture_enabled() is True

    with ShellRuntime(tmp_path / "proj_content_on") as rt:
        _seed_30_row_table(rt)
        r5 = asyncio.run(_run_five_turns_with_sql(rt))

    # Turn 5 saved history must show turn 1's tool result cleared by ClearToolResults.
    tool_returns = [
        part
        for msg in r5.all_messages
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, ToolReturnPart) and part.tool_name == "run_sql"
    ]
    assert len(tool_returns) == 2
    assert tool_returns[0].content == "[tool result cleared]"
    assert tool_returns[1].content["rows"][0]["id"] == 30
    assert "[tool result cleared]" in r5.messages_json

    spans = exporter.get_finished_spans()
    turn_spans = [s for s in spans if s.name == "marquis.turn"]
    assert len(turn_spans) == 5
    first_turn_attrs = dict(turn_spans[0].attributes or {})
    assert first_turn_attrs["panes_count"] == 1
    assert first_turn_attrs["focus"] == 0
    assert first_turn_attrs["prompt"] == "Inspect the 30 ledger rows"
    assert first_turn_attrs["tool_calls_count"] == 1
    assert first_turn_attrs["requests"] == 2

    # Turn 1's exported execute_tool run_sql span STILL preserves the 25-row preview
    # (rows 1..25) and excludes row 26!
    sql_spans = [
        s
        for s in spans
        if (s.attributes or {}).get("gen_ai.operation.name") == "execute_tool"
        and (s.attributes or {}).get("gen_ai.tool.name") == "run_sql"
    ]
    assert len(sql_spans) == 2
    turn1_result_raw = (sql_spans[0].attributes or {}).get("gen_ai.tool.call.result")
    assert isinstance(turn1_result_raw, str)
    turn1_result = json.loads(turn1_result_raw)
    assert turn1_result["ok"] is True
    assert turn1_result["row_count"] == 25
    assert turn1_result["total_rows"] == 30
    assert turn1_result["next_offset"] == 25
    codes = [row["code"] for row in turn1_result["rows"]]
    assert "ROW_01_MARKER" in codes
    assert "ROW_25_MARKER" in codes
    assert "ROW_26_MARKER" not in codes
    assert "ROW_26_MARKER" not in turn1_result_raw


def test_five_turn_clear_tool_results_capture_content_false_default(tmp_path: Path) -> None:
    exporter = _configure_memory_exporter(capture_content=False, instrument_pydantic_ai=True)
    assert is_tracing_enabled() is True
    assert is_content_capture_enabled() is False

    with ShellRuntime(tmp_path / "proj_content_off") as rt:
        _seed_30_row_table(rt)
        asyncio.run(_run_five_turns_with_sql(rt))

    spans = exporter.get_finished_spans()
    turn_spans = [s for s in spans if s.name == "marquis.turn"]
    assert len(turn_spans) == 5
    for sp in turn_spans:
        attrs = dict(sp.attributes or {})
        assert "prompt" not in attrs
        assert attrs["focus"] == 0

    sql_spans = [
        s
        for s in spans
        if (s.attributes or {}).get("gen_ai.operation.name") == "execute_tool"
        and (s.attributes or {}).get("gen_ai.tool.name") == "run_sql"
    ]
    assert len(sql_spans) == 2
    for sp in sql_spans:
        attrs = dict(sp.attributes or {})
        assert "gen_ai.tool.call.result" not in attrs
        assert "gen_ai.tool.call.arguments" not in attrs

    # Source text must not appear anywhere in any exported span attribute.
    for sp in spans:
        serialized = json.dumps(dict(sp.attributes or {}), default=str)
        assert "ROW_01_MARKER" not in serialized
        assert "alpha-record" not in serialized
        assert "Inspect the 30 ledger rows" not in serialized


# ---------------------------------------------------------------------------
# 3. Cross-process JobManager.run -> _action_runner.py trace propagation
# ---------------------------------------------------------------------------


def test_cross_process_action_trace_propagation_and_clean_stdout_protocol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = _configure_memory_exporter(capture_content=False, instrument_pydantic_ai=False)
    child_spans_file = tmp_path / "child_spans.json"
    monkeypatch.setenv("MARQUIS_TEST_CHILD_SPANS_OUT", str(child_spans_file))

    _install_child_sitecustomize(
        monkeypatch,
        tmp_path,
        """
import atexit, json, os
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from marquis.tracing import configure_tracing

out_path = os.environ.get("MARQUIS_TEST_CHILD_SPANS_OUT")
if out_path:
    _exp = InMemorySpanExporter()
    configure_tracing(
        service_name="marquis-action-test",
        send_to_logfire=False,
        console=False,
        additional_span_processors=[SimpleSpanProcessor(_exp)],
        instrument_pydantic_ai=False,
    )
    def _dump():
        data = [
            {
                "name": s.name,
                "trace_id": format(s.context.trace_id, "032x"),
                "span_id": format(s.context.span_id, "016x"),
                "parent_span_id": format(s.parent.span_id, "016x") if s.parent else None,
                "attributes": dict(s.attributes or {}),
            }
            for s in _exp.get_finished_spans()
        ]
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    atexit.register(_dump)
""",
    )

    with ShellRuntime(tmp_path / "proj_action") as rt:
        fake_action(rt,
            "trace_probe",
            (
                '"""Return propagated trace env vars while writing noisy stdout."""\n'
                "import os\n"
                "def run(bucket, params):\n"
                '    print("noisy stdout that must not corrupt JSON protocol")\n'
                "    return {\n"
                '        "marquis_traceparent": os.environ.get("MARQUIS_TRACEPARENT"),\n'
                '        "traceparent": os.environ.get("TRACEPARENT"),\n'
                '        "echo": params.get("x"),\n'
                "    }\n"
            ),
        )
        res = rt.run_action("trace_probe", {"x": 42})

    assert res["ok"] is True
    assert res["result"]["echo"] == 42
    tp = res["result"]["marquis_traceparent"]
    assert isinstance(tp, str) and tp.startswith("00-")
    assert res["result"]["traceparent"] == tp

    parent_spans = [s for s in exporter.get_finished_spans() if s.name == "marquis.action"]
    assert len(parent_spans) == 1
    parent = parent_spans[0]
    expected_trace_id = format(parent.context.trace_id, "032x")
    expected_span_id = format(parent.context.span_id, "016x")
    parts = tp.split("-")
    assert len(parts) == 4
    assert parts[1] == expected_trace_id
    assert parts[2] == expected_span_id

    # Child subprocess span also linked cleanly to parent trace_id and parent_span_id.
    child_spans = json.loads(child_spans_file.read_text(encoding="utf-8"))
    sub_spans = [s for s in child_spans if s["name"] == "marquis.action.subprocess"]
    assert len(sub_spans) == 1
    assert sub_spans[0]["trace_id"] == expected_trace_id
    assert sub_spans[0]["parent_span_id"] == expected_span_id
    assert sub_spans[0]["attributes"]["action"] == "trace_probe"


# ---------------------------------------------------------------------------
# 4. HTTP routes & POST /api/ask -> background turn trace continuity
# ---------------------------------------------------------------------------


def test_http_ask_trace_continuity_and_no_sqlite_persistence(tmp_path: Path) -> None:
    exporter = _configure_memory_exporter(capture_content=False, instrument_pydantic_ai=True)

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        return ModelResponse(parts=[TextPart("Traced answer")])

    proj = tmp_path / "proj_http"
    with ShellRuntime(proj) as rt:
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(_model_fn))
        fake_action(rt,
            "ping",
            '"""Ping."""\ndef run(bucket, params):\n    return {"pong": True}\n',
        )

        with ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
            # 1. POST /api/ask -> background turn
            r_ask = client.post("/api/ask", json={"prompt": "Hello traced workbench", "ui_context": {"active_view": "home"}})
            assert r_ask.status_code == 200
            tid = r_ask.json()["turn_id"]

            deadline = time.monotonic() + 10.0
            turn_payload: dict[str, Any] = {}
            while time.monotonic() < deadline:
                turn_payload = client.get(f"/api/turns/{tid}").json()
                if turn_payload["status"] != "pending":
                    break
                time.sleep(0.02)
            assert turn_payload["status"] == "done"
            assert turn_payload["reply"] == "Traced answer"
            assert "_trace_context" not in turn_payload

            # 2. Other traced endpoints + SSE excluded
            r_up = client.post("/api/upload", files={"files": ("note.txt", b"municipal records", "text/plain")})
            assert r_up.status_code == 200
            r_search = client.get("/api/search", params={"q": "municipal"})
            assert r_search.status_code == 200
            r_act = client.post("/api/actions/ping", json={})
            assert r_act.status_code == 200
            r_sse = client.head("/api/events")
            assert r_sse.status_code == 200

    # Verify _trace_context is NOT persisted anywhere in shell.db.
    with sqlite3.connect(proj / "shell.db") as con:
        turn_cols = [r[1] for r in con.execute("PRAGMA table_info(turns)").fetchall()]
        assert "_trace_context" not in turn_cols
        assert "trace_context" not in turn_cols
        rows = con.execute("SELECT * FROM turns").fetchall()
        assert "_trace_context" not in json.dumps(rows)

    spans = exporter.get_finished_spans()
    ask_spans = [s for s in spans if s.name == "marquis.http.ask"]
    turn_spans = [s for s in spans if s.name == "marquis.turn"]
    assert len(ask_spans) == 1
    assert len(turn_spans) == 1
    assert turn_spans[0].context.trace_id == ask_spans[0].context.trace_id
    assert turn_spans[0].parent is not None
    assert turn_spans[0].parent.span_id == ask_spans[0].context.span_id

    # Upload, search, action HTTP spans present; no SSE span.
    span_names = [s.name for s in spans]
    assert "marquis.http.upload" in span_names
    assert "marquis.http.search" in span_names
    assert "marquis.http.action" in span_names
    assert not any("events" in name for name in span_names)
    # Search query string not leaked when capture_content=False.
    search_span = next(s for s in spans if s.name == "marquis.http.search")
    assert "query" not in (search_span.attributes or {})


def test_failed_action_omits_exception_details_when_content_capture_off(tmp_path: Path) -> None:
    """Repro #16177: failed action preserves local error but leaks no input in exported spans/events when capture_content=False."""
    marker = "probe_invoice_name_987"
    exporter = _configure_memory_exporter(capture_content=False, instrument_pydantic_ai=False)

    proj = tmp_path / "proj_fail_action"
    with ShellRuntime(proj) as rt:
        fake_action(rt,
            "convert",
            '"""Convert value."""\ndef run(bucket, params):\n    return {"n": int(params["value"])}\n',
        )
        with ShellServer(rt) as srv, httpx.Client(base_url=srv.url, timeout=15.0) as client:
            res = client.post("/api/actions/convert", json={"value": marker})
            assert res.status_code == 500
            body = res.json()
            assert body["ok"] is False
            # Local error remains useful to the user.
            assert marker in body["error"]

    spans = exporter.get_finished_spans()
    http_spans = [s for s in spans if s.name == "marquis.http.action"]
    act_spans = [s for s in spans if s.name == "marquis.action"]
    assert len(http_spans) == 1
    assert len(act_spans) == 1

    # Both spans mark the error type without attaching exception events or leaking the input marker.
    for sp in (http_spans[0], act_spans[0]):
        assert (sp.attributes or {}).get("error.type") == "ActionFailedError"
        assert sp.events == ()
        assert marker not in json.dumps(dict(sp.attributes or {}), default=str)
        assert marker not in str(sp.status.description or "")

    # Also verify trace_span directly (covers _action_runner.py child span wrapper too):
    exporter.clear()
    with pytest.raises(ValueError, match=marker):
        with trace_span("marquis.action.subprocess", action="convert"):
            raise ValueError(f"invalid literal for int(): {marker!r}")

    sub_spans = [s for s in exporter.get_finished_spans() if s.name == "marquis.action.subprocess"]
    assert len(sub_spans) == 1
    assert (sub_spans[0].attributes or {}).get("error.type") == "ValueError"
    assert sub_spans[0].events == ()
    assert marker not in json.dumps(dict(sub_spans[0].attributes or {}), default=str)
    assert marker not in str(sub_spans[0].status.description or "")

    # Contrast: when capture_content=True (opt-in), exception events ARE recorded as usual.
    exporter_on = _configure_memory_exporter(capture_content=True, instrument_pydantic_ai=False)
    with pytest.raises(ValueError, match=marker):
        with trace_span("marquis.action.subprocess", action="convert"):
            raise ValueError(f"invalid literal for int(): {marker!r}")

    on_spans = [s for s in exporter_on.get_finished_spans() if s.name == "marquis.action.subprocess"]
    assert len(on_spans) == 1
    assert any(ev.name == "exception" and marker in json.dumps(dict(ev.attributes or {}), default=str) for ev in on_spans[0].events)


def test_action_credential_omitted_even_with_content_capture(tmp_path, monkeypatch):
    from marquis import secrets
    from marquis.jobs import ActionFailedError

    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "secrets.env"))
    secrets.save("EXAMPLE_KEY", "private-value-123")
    exporter = _configure_memory_exporter(capture_content=True, instrument_pydantic_ai=False)
    with ShellRuntime(tmp_path / "project") as rt:
        fake_action(rt, "oops", """
def run(bucket, params):
    import os
    raise RuntimeError('403 ?key=' + os.environ['EXAMPLE_KEY'])
""")
        with pytest.raises(ActionFailedError, match="redacted"):
            rt.run_action("oops")
    with pytest.raises(RuntimeError):
        with trace_span("marquis.action.subprocess", capture_errors=False):
            raise RuntimeError("403 ?key=private-value-123")
    spans = exporter.get_finished_spans()
    assert {"marquis.action", "marquis.action.subprocess"} <= {s.name for s in spans}
    assert all("private-value-123" not in s.to_json() for s in spans)
