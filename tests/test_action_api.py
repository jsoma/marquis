import json
import threading
import time
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from conftest import fake_action
from marquis.agent import AgentDeps, create_agent
from marquis.server import ShellRuntime, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "keys.env"))
    with ShellRuntime(tmp_path / "project") as rt, TestClient(create_app(rt)) as client:
        yield rt, client


def test_discovery_and_background(app):
    rt, client = app
    fake_action(rt, "fifth", '''
"""Useful summary."""
TITLE = 'Fifth'
PARAMS = [{"name": "color", "type": "text"}]
def run(bucket, params):
    import time, pathlib
    for _ in range(100):
        if pathlib.Path("ready").exists():
            return {"table": params["color"], "open_view": "map"}
        time.sleep(.05)
    raise RuntimeError("did not launch in background")
''')
    actions = client.get("/api/actions").json()["actions"]
    assert actions == rt.inspect_workspace()["actions"]
    info = client.get("/api/actions/extract_fields").json()
    assert info["title"] == "Extract fields with citations" and info["params"]
    assert client.post("/api/actions/unknown?background=1", json={}).status_code == 404
    res = client.post("/api/actions/fifth?background=1", json={"params":{"color":"green"}})
    assert res.status_code == 202
    job = res.json()["job_id"]
    assert rt.jobs.get_job(job)["status"] == "running"
    (rt.project_dir / "ready").touch()
    for _ in range(200):
        rec = rt.jobs.get_job(job)
        if rec["status"] != "running":
            break
        time.sleep(.05)
    assert rec["status"] == "done" and rec["table"] == "green" and rec["open_view"] == "map"


def test_secret_echo(app, tmp_path):
    rt, client = app
    payload = {"name":"TEST_KEY", "value":"unique-secret-value"}
    url = "/api/secrets"
    for key in ("PATH", "LD_PRELOAD", "MARQUIS_SECRETS_FILE", "no"):
        assert client.post(url, json={**payload, "name":key}).status_code == 400
    assert client.post(url, json=payload, headers={"Origin":"https://other"}).status_code == 403
    assert client.post(url, data=payload).status_code == 415
    assert client.post(url, json=payload).json() == {"ok":True, "secrets":["TEST_KEY"]}
    assert (tmp_path/"keys.env").stat().st_mode & 0o777 == 0o600
    assert client.get(url).json() == {"secrets":["TEST_KEY"]}
    fake_action(rt, "echo_error", '''
def run(bucket, params):
    import os, sys
    url = "403 https://provider/?key=" + os.environ["TEST_KEY"]
    print(url, file=sys.stderr)
    raise RuntimeError(url)
''')
    res = client.post("/api/actions/echo_error", json={})
    assert res.status_code == 500 and "[redacted]" in res.text
    log = next((rt.project_dir / "logs").glob("*.stderr")).read_text()
    assert "403" in log
    assert payload["value"] not in log + res.text + client.get("/api/state").text + json.dumps(rt.jobs.list_jobs())
    assert client.delete(url+"/TEST_KEY").json() == {"ok":True, "secrets":[]}


def test_hand_edited_keys(app, tmp_path):
    rt, client = app
    (tmp_path / "keys.env").write_text(
        "VALID_KEY=still-works\nexport EXTRA_KEY=additional\nnot_ok=no\nPATH=bad\nBROKEN\n"
    )
    assert client.get("/api/state").json()["secrets"] == ["EXTRA_KEY", "VALID_KEY"]
    assert client.get("/api/secrets").json()["secrets"] == ["EXTRA_KEY", "VALID_KEY"]
    fake_action(rt, "check_keys", """
def run(bucket, params):
    import os
    assert os.environ["VALID_KEY"] == "still-works" and os.environ["PATH"] != "bad"
    return {"error": "provider URL ?key=" + os.environ["EXTRA_KEY"]}
""")
    response = client.post("/api/actions/check_keys", json={})
    assert response.json()["result"]["error"] == "provider URL ?key=[redacted]"


def test_provider_metadata_and_missing_resources(app):
    import laceleaf_tools

    rt, client = app
    fields = {p["name"]: p for p in rt.jobs.describe_action("geocode")["params"]}
    assert {p["value"] for p in fields["provider"]["options"]} == set(laceleaf_tools.GEOCODE_PROVIDERS)
    assert fields["api_key"]["env_by"]["provider"] == laceleaf_tools.GEOCODE_KEYS
    assert set(fields["api_key"]["when"]["provider"]) == set(laceleaf_tools.GEOCODE_KEYS)
    for path in ("/api/tables/missing/rows", "/api/jobs/missing", "/api/turns/missing"):
        response = client.get(path)
        assert response.status_code == 404 and response.json()["ok"] is False
    assert client.get("/api/tables/missing/rows").json()["error"] == "Unknown table: missing"


def test_grandchild_holding_stderr(app):
    rt, _ = app
    fake_action(rt, "descendant", """
def run(bucket, params):
    import subprocess, sys
    subprocess.Popen([sys.executable, "-c", '''
import os, time, pathlib
for _ in range(300):
    if pathlib.Path("returned").exists():
        os.write(2, b"late")
        pathlib.Path("written").touch()
        break
    time.sleep(.05)
'''])
    return {"done": True}
""")
    start = time.monotonic()
    assert rt.run_action("descendant")["result"]["done"]
    assert time.monotonic() - start < 10
    (rt.project_dir / "returned").touch()
    for _ in range(60):
        if (rt.project_dir / "written").exists():
            return
        time.sleep(.05)
    pytest.fail("helper could not write to inherited stderr after job completion")


def test_upload_sanitizes_and_disambiguates(app, tmp_path):
    rt, _ = app
    for folder in ("a", "b"):
        path = tmp_path / "inputs" / folder / ".report.txt"
        path.parent.mkdir(parents=True)
        path.write_text(folder)
    result = rt.ops.upload_files([tmp_path / "inputs"])
    assert result["filenames"] == ["report.txt", "report_2.txt"]
    assert result["files_count"] == 2


def test_extract_rejects_system_table(app):
    from laceleaf.errors import LaceleafError
    from marquis.actions.assets import extract_fields as extract

    rt, _ = app
    with pytest.raises(LaceleafError, match="invalid table"):
        extract.run(rt.bucket, {"table": "Review_Flags", "fields": ["topic"]})


def test_secrets_rejects_missing_host(app):
    import asyncio
    import httpx

    rt, _ = app

    async def request_without_host():
        transport = httpx.ASGITransport(app=create_app(rt))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            req = client.build_request("POST", "/api/secrets", headers={"Origin": "http://test"},
                                       json={"name": "TEST_KEY", "value": "example"})
            del req.headers["host"]
            return await client.send(req)

    response = asyncio.run(request_without_host())
    assert response.status_code == 403 and response.json()["ok"] is False


@pytest.mark.parametrize("field", ["table", "source_table"])
def test_extract_invalid_identifier(app, field):
    _, client = app
    params = {"table": "topics", "fields": ["topic"], field: "bad name"}
    response = client.post("/api/actions/extract_fields", json={"params": params})
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "invalid_argument"


def test_cancelled_upload_removes_staged_file():
    import anyio
    import httpx
    from starlette.requests import Request
    from marquis.uploads import stage_multipart_uploads

    async def upload():
        req = httpx.Request("POST", "http://test/", files={"file": ("test.txt", b"body")})
        body = req.read()

        async def receive():
            return {"type": "http.request", "body": body}

        request = Request({"type": "http", "headers": [(b"content-type", req.headers["content-type"].encode())]}, receive)
        with anyio.CancelScope() as scope:
            async with stage_multipart_uploads(request) as (paths, _):
                directory = paths[0].parent
                assert paths[0].is_file()
                scope.cancel()
                await anyio.sleep(0)
        assert not directory.exists()

    anyio.run(upload)


def test_read_pages_metadata_empty_pages_and_agent_error_hint(app):
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from marquis.agent import AgentDeps, create_agent

    rt, client = app
    meta = client.get("/api/actions/read_pages").json()
    assert meta["title"] == "OCR pages"
    assert "ocr" in meta["summary"].lower()
    by_name = {p["name"]: p for p in meta["params"]}
    assert by_name["files"]["required_when"] == {"pages": "all"}
    assert [o["value"] for o in by_name["pages"]["options"]] == ["", "pending", "all"]
    assert "selected files" in by_name["pages"]["options"][2]["label"].lower()

    # Empty string for pages acts like omitting pages; unknown params are rejected instead of silently widening scope
    resp = client.post("/api/actions/read_pages", json={"params": {"pages": ""}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["result"]["reread"] == 0
    bad_param = client.post("/api/actions/read_pages", json={"params": {"file": "only_one.pdf"}})
    assert bad_param.status_code == 400 and bad_param.json()["code"] == "invalid_argument"

    # Agent run_action failure with ActionNotFoundError / ModuleNotFoundError includes existing_actions + params + hint
    fake_action(rt, "bad_ocr", "from laceleaf.helpers import nonexistent\ndef run(bucket, params):\n    return {}\n")
    tool_returns = []

    def _model(messages, info: AgentInfo):
        tool_returns[:] = [
            part.content
            for m in messages
            for part in getattr(m, "parts", ())
            if isinstance(part, ToolReturnPart) and part.tool_name == "run_action"
        ]
        if len(tool_returns) == 0:
            return ModelResponse(parts=[ToolCallPart("run_action", {"name": "ocr_pages", "params": {}})])
        if len(tool_returns) == 1:
            return ModelResponse(parts=[ToolCallPart("run_action", {"name": "bad_ocr", "params": {}})])
        return ModelResponse(parts=[TextPart("saw hint")])

    agent = create_agent(FunctionModel(_model))
    out = agent.run_sync("run ocr", deps=AgentDeps(runtime=rt))
    assert out.output == "saw hint"
    assert len(tool_returns) == 2
    for payload in tool_returns:
        assert payload["ok"] is False
        assert "hint" in payload
        names = {a["name"]: a for a in payload.get("existing_actions", [])}
        assert "read_pages" in names and "ocr" in (names["read_pages"].get("title") or "").lower()
        assert names["read_pages"]["params"] == ["files", "pages", "engine"]
    assert "bad_ocr" not in {a["name"] for a in tool_returns[1]["existing_actions"]}


def test_agent_background_releases_next_turn_and_reports_file_scope(app):
    rt, client = app
    fake_action(rt, "slow", """
def run(bucket, params):
    import pathlib, time
    for _ in range(300):
        if pathlib.Path("release").exists():
            return {"done": True}
        time.sleep(.05)
    raise RuntimeError("layout turn never ran")
""")
    tool = create_agent("test")._function_toolset.tools["run_action"].function
    ctx = SimpleNamespace(deps=AgentDeps(rt))
    responses = []
    next_turn_ran = threading.Event()

    def handle(turn):
        if turn["prompt"] == "ocr":
            responses.append(tool(ctx, "slow", {"files": ["b.pdf"], "private": "hidden"}))
        else:
            next_turn_ran.set()
        rt.complete_turn(turn["id"], "ok")

    rt.agent_handler = handle
    release = rt.project_dir / "release"
    try:
        for prompt in ("ocr", "layout"):
            client.post("/api/ask", json={"prompt": prompt}).raise_for_status()
        assert next_turn_ran.wait(timeout=8.0)
        assert responses[0]["status"] == "running"
        jid = responses[0]["job_id"]
        job = rt.jobs.get_job(jid)
        assert job["status"] == "running" and job["files"] == ["b.pdf"]
        assert "hidden" not in json.dumps(job)
    finally:
        release.touch()
    for _ in range(100):
        if rt.jobs.get_job(jid)["status"] != "running":
            break
        time.sleep(.05)
    assert rt.jobs.get_job(jid)["status"] == "done"
    result = tool(ctx, "slow", {"files": []}, wait=True)
    assert result["result"]["done"]
    assert rt.jobs.get_job(result["job_id"])["files"] == []


def test_file_scope_error_explains_all(app):
    rt, client = app
    resp = client.post("/api/actions/read_pages", json={"params": {"files": "all"}})
    assert resp.status_code == 400
    assert "Omit 'files' to process all files" in resp.json()["error"]
    job = rt.jobs.list_jobs()[-1]
    assert job["files"] == []


def test_extract_flexible_fields_output_table_alias_and_reserved_hint(app):
    import pytest
    import laceleaf_tools
    from laceleaf.errors import LaceleafError
    from marquis.actions.helpers import parse_fields as _parse_fields

    # Both mapping and named-list forms preserve choices enum and description in Laceleaf's JSON schema.
    mapping_schema = _parse_fields({"category": {"choices": ["letter", "invoice"], "description": "kind"}})
    list_schema = _parse_fields([{"name": "category", "choices": ["letter", "invoice"], "description": "kind"}])
    assert mapping_schema == list_schema == {"category": {"choices": ["letter", "invoice"], "description": "kind"}}
    for schema in (mapping_schema, list_schema):
        tool = laceleaf_tools.extract(schema=schema, engine="litellm", model="gemini/gemini-3.5-flash-lite")
        prop = tool.settings["schema"].model_json_schema()["properties"]["category"]
        assert prop["description"] == "kind"
        enum_branch = next(b for b in prop["anyOf"] if "enum" in b)
        assert enum_branch["enum"] == ["letter", "invoice"]

    # List-of-dicts with type/description and colon-typed strings pass straight through to Laceleaf validation.
    typed_list = _parse_fields([
        {"name": "sender", "type": "string", "description": "Person who sent the letter"},
        {"field": "amount", "type": "number"},
    ])
    assert typed_list == {
        "sender": {"type": "string", "description": "Person who sent the letter"},
        "amount": {"type": "number"},
    }
    laceleaf_tools.extract(schema=typed_list, engine="litellm", model="gemini/gemini-3.5-flash-lite")

    colon_schema = _parse_fields(["sender:string, count:int"])
    assert colon_schema == {"sender": "string", "count": "int"}
    laceleaf_tools.extract(schema=colon_schema, engine="litellm", model="gemini/gemini-3.5-flash-lite")

    # Redundant label matching name is stripped cleanly; distinct label is still rejected by Laceleaf.
    assert _parse_fields([{"name": "sender", "label": "sender", "type": "string"}]) == {"sender": {"type": "string"}}
    with pytest.raises(LaceleafError, match="unknown key"):
        laceleaf_tools.extract(
            schema=_parse_fields([{"name": "sender", "label": "Sender Name", "type": "string"}]),
            engine="litellm",
            model="gemini/gemini-3.5-flash-lite",
        )

    # Typos and unsupported types are rejected by Laceleaf with a choices/description hint.
    from marquis.actions.helpers import build_extract_tool as _build_extract_tool

    with pytest.raises(LaceleafError, match="choices"):
        _build_extract_tool(
            schema=_parse_fields([{"name": "category", "choics": ["letter"]}]),
            engine="litellm",
            model="gemini/gemini-3.5-flash-lite",
        )
    with pytest.raises(LaceleafError, match="choices"):
        _build_extract_tool(
            schema=_parse_fields(["when:date"]),
            engine="litellm",
            model="gemini/gemini-3.5-flash-lite",
        )

    _, client = app
    bad_reserved = client.post("/api/actions/extract_fields", json={"params": {"table": "page_text", "fields": ["sender"]}})
    assert bad_reserved.status_code == 400
    assert "NEW output table" in bad_reserved.json()["error"]

    # output_table alias and source_table="files" route cleanly to document mode (page_text check)
    alias_resp = client.post("/api/actions/extract_fields", json={"params": {"output_table": "letters_out", "fields": [{"name": "sender", "type": "string"}]}})
    assert alias_resp.status_code == 404
    assert "page_text" in alias_resp.json()["error"]
    files_src_extract = client.post("/api/actions/extract_fields", json={"params": {"table": "letters_out", "source_table": "files", "fields": ["sender"]}})
    assert files_src_extract.status_code == 404
    assert "page_text" in files_src_extract.json()["error"]
    files_src_classify = client.post("/api/actions/classify", json={"params": {"table": "cats_out", "source_table": "files", "labels": ["letter"]}})
    assert files_src_classify.status_code == 404
    assert "page_text" in files_src_classify.json()["error"]


def test_agent_argument_corrections_are_not_failed_jobs(app, monkeypatch):
    from laceleaf.errors import LaceleafError

    rt, client = app
    events = []
    monkeypatch.setattr(rt.events, "publish", lambda kind, job: events.append((kind, job)))
    assert all("examples" not in action for action in rt.inspect_workspace()["actions"])
    assert {"pages": "all"} in rt.jobs.describe_action("read_pages")["examples"]
    assert rt.jobs.describe_action("extract_fields")["examples"][1]["fields"]["category"]["choices"]
    with pytest.raises(LaceleafError, match="unsupported parameter"):
        rt.jobs.start("read_pages", {"file": "typo.pdf"}, wait_seconds=10, agent=True)
    with pytest.raises(LaceleafError, match="NEW output table"):
        rt.jobs.run("extract_fields", {"table": "page_text", "fields": ["sender"]}, agent=True)
    assert rt.jobs.list_jobs() == []
    assert [job["status"] for kind, job in events if kind == "job_updated"] == [
        "running", "invalid_argument", "running", "invalid_argument",
    ]
    for value in [False, 1, "true"]:
        with pytest.raises(LaceleafError, match="always runs OCR"):
            rt.jobs.run("read_pages", {"ocr": value}, agent=True)
    assert rt.jobs.list_jobs() == []


def test_agent_late_or_partial_errors_remain_visible(app):
    from laceleaf.errors import LaceleafError

    rt, _ = app
    fake_action(rt, "bad", """
from laceleaf.errors import LaceleafError
from marquis._action_runner import report_progress
def run(bucket, params):
    if params.get("partial"):
        report_progress({"done": 1, "total": 2})
    raise LaceleafError("invalid_argument", "bad data")
""")
    with pytest.raises(LaceleafError, match="bad data"):
        rt.jobs.run("bad", {"partial": True}, agent=True)
    jid = rt.jobs.start("bad", {}, wait_seconds=.001, agent=True)["job_id"]
    for _ in range(150):
        if rt.jobs.get_job(jid)["status"] != "running":
            break
        time.sleep(.05)
    assert [j["status"] for j in rt.jobs.list_jobs()] == ["error", "error"]


def test_classify_starter_action_validation_schema_and_counts(app):
    from laceleaf.errors import LaceleafError
    from marquis.actions.helpers import parse_labels as _parse_labels

    rt, client = app
    meta = rt.jobs.describe_action("classify")
    assert meta["title"] == "Classify documents"
    assert [p["name"] for p in meta["params"][:3]] == ["table", "labels", "include_reason"]
    assert meta["params"][2]["default"] is True
    assert meta["examples"][0]["labels"] == ["letter", "memo", "agreement"]

    assert _parse_labels("letter, memo, agreement") == ["letter", "memo", "agreement"]
    assert _parse_labels(["letter", "memo"]) == ["letter", "memo"]
    for bad in ([], "", ["letter", ""], ["letter", "letter"], [123]):
        with pytest.raises(LaceleafError):
            _parse_labels(bad)

    for bad_params, msg in [
        ({"table": "cats", "labels": ["letter"], "bogus": 1}, "Unknown classify parameters"),
        ({"table": "page_text", "labels": ["letter"]}, "NEW output table"),
        ({"table": "cats", "labels": ["letter"], "label_descriptions": {"other": "nope"}}, "declared labels"),
    ]:
        resp = client.post("/api/actions/classify", json={"params": bad_params})
        assert resp.status_code == 400
        assert msg in resp.json()["error"]

    # End-to-end run against a table using a deterministic test extractor to verify
    # closed-enum JSON schema, standalone `category_reason` column, exact counts, and unclassified count.
    with rt.ops.lock:
        rt.bucket.add_table(
            "docs",
            [
                {"id": "1", "body": "Dear Director, please approve the pier repair."},
                {"id": "2", "body": "Unintelligible blank receipt."},
            ],
            key="id",
        )
    for field in ("body", "BODY"):
        resp = client.post("/api/actions/classify", json={"params": {
            "table": "doc_classes", "source_table": "docs", "field": field, "labels": ["letter", "memo"],
        }})
        assert resp.status_code == 400
        assert "source_columns" in resp.json()["error"] and "category" in resp.json()["error"]
    fake_action(rt,
        "run_classify_with_stub",
        """
import json, laceleaf_tools
from marquis.actions.assets import classify as classify_mod

def _stub(system_prompt, user_content, *, response_format=None, **kw):
    field_enum = response_format["json_schema"]["schema"]["properties"]["found"]["items"]["properties"]["field"]["enum"]
    assert field_enum == ["category", "category_reason"]
    assert "letter" in system_prompt and "memo" in system_prompt and "agreement" in system_prompt
    if "Dear Director" in str(user_content):
        return json.dumps({
            "found": [
                {"field": "category", "value": "letter", "quote": "Dear Director, please approve the pier repair."},
                {"field": "category_reason", "value": "Addressed directly to a recipient requesting action.", "quote": "Dear Director, please approve the pier repair."},
            ]
        })
    return json.dumps({"found": []})

def run(bucket, params):
    laceleaf_tools.register_extractor("test_classify_stub", _stub, version="1")
    try:
        return classify_mod.run(bucket, {**params, "engine": "test_classify_stub"})
    finally:
        laceleaf_tools.unregister_extractor("test_classify_stub")
""",
    )
    res = client.post(
        "/api/actions/run_classify_with_stub",
        json={
            "params": {
                "table": "doc_classes",
                "source_table": "docs",
                "labels": ["letter", "memo", "agreement"],
                "include_reason": True,
            }
        },
    )
    assert res.status_code == 200, res.text
    out = res.json()["result"]
    assert out["table"] == "doc_classes"
    assert out["rows"] == 2
    assert out["counts"] == {"letter": 1, "memo": 0, "agreement": 0}
    assert out["unclassified"] == 1
    assert "1 of 2" in out["message"]
    rows = rt.ops.run_sql('SELECT id, category, category_reason FROM "doc_classes" ORDER BY id')["rows"]
    assert rows[0]["category"] == "letter"
    assert "recipient" in rows[0]["category_reason"]
    assert rows[1]["category"] is None

    # Invalid/case-mismatched labels become NULL (unclassified) and include_reason=False omits `category_reason`.
    with rt.ops.lock:
        rt.bucket.add_table(
            "docs_strict",
            [
                {"id": "1", "body": "exact_letter"},
                {"id": "2", "body": "wrong_case"},
                {"id": "3", "body": "off_list"},
            ],
            key="id",
        )
    fake_action(rt,
        "run_classify_strict_stub",
        """
import json, laceleaf_tools
from marquis.actions.assets import classify as classify_mod

def _stub(system_prompt, user_content, *, response_format=None, **kw):
    field_enum = response_format["json_schema"]["schema"]["properties"]["found"]["items"]["properties"]["field"]["enum"]
    assert field_enum == ["category"]
    text = str(user_content)
    if "exact_letter" in text:
        val, quote = "letter", "exact_letter"
    elif "wrong_case" in text:
        val, quote = "Letter", "wrong_case"
    else:
        val, quote = "contract", "off_list"
    return json.dumps({"found": [{"field": "category", "value": val, "quote": quote}]})

def run(bucket, params):
    laceleaf_tools.register_extractor("test_classify_strict_stub", _stub, version="1")
    try:
        return classify_mod.run(bucket, {**params, "engine": "test_classify_strict_stub"})
    finally:
        laceleaf_tools.unregister_extractor("test_classify_strict_stub")
""",
    )
    res2 = client.post(
        "/api/actions/run_classify_strict_stub",
        json={
            "params": {
                "table": "doc_classes_strict",
                "source_table": "docs_strict",
                "labels": ["letter", "memo", "agreement"],
                "include_reason": False,
            }
        },
    )
    assert res2.status_code == 200, res2.text
    out2 = res2.json()["result"]
    assert out2["rows"] == 3
    assert out2["counts"] == {"letter": 1, "memo": 0, "agreement": 0}
    assert out2["unclassified"] == 2
    strict_rows = rt.ops.run_sql('SELECT * FROM "doc_classes_strict" ORDER BY id')["rows"]
    assert "category_reason" not in strict_rows[0]
    assert [r["category"] for r in strict_rows] == ["letter", None, None]


def test_files_source_table_explicit_source_columns_never_sends_pdf_body(app, tmp_path):
    from fixtures_corpus import _build_pdf, wait_for_text_reading

    rt, client = app
    pdf = tmp_path / "secret_body.pdf"
    pdf.write_bytes(_build_pdf([{"width": 612, "height": 792, "text_ops": [(60, 700, 12, "F1", "BODYMARKER secret text", (0, 0, 0))]}]))
    rt.upload_files([pdf])
    wait_for_text_reading(rt)

    fake_action(rt,
        "probe_files_scope",
        """
import json, laceleaf_tools
from marquis.actions.assets import classify as classify_mod, extract_fields as extract_mod

def run(bucket, params):
    seen = []
    def _stub(system_prompt, user_content, **kw):
        seen.append(str(user_content))
        return json.dumps({"found": []})
    laceleaf_tools.register_extractor("test_files_scope_stub", _stub, version="1")
    try:
        mod = classify_mod if params["kind"] == "classify" else extract_mod
        call_params = dict(params["call"])
        call_params["engine"] = "test_files_scope_stub"
        err = None
        err_code = None
        try:
            mod.run(bucket, call_params)
        except Exception as exc:
            err = str(exc)
            err_code = getattr(exc, "code", None)
        return {"seen": seen, "err": err, "err_code": err_code}
    finally:
        laceleaf_tools.unregister_extractor("test_files_scope_stub")
""",
    )

    # Explicit source_columns=["file"] on source_table="files" must fail pre-dispatch with
    # invalid_argument, zero extractor calls, and no output layer created.
    for kind, call in [
        ("extract_fields", {"table": "f_ext_cols", "source_table": "files", "source_columns": ["file"], "fields": ["tag"]}),
        ("classify", {"table": "f_cls_cols", "source_table": "files", "source_columns": ["file"], "labels": ["letter"]}),
    ]:
        r = client.post("/api/actions/probe_files_scope", json={"params": {"kind": kind, "call": call}})
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        assert res["err_code"] == "invalid_argument", res
        assert "source_columns" in (res["err"] or "") and "page_text" in (res["err"] or ""), res
        assert res["seen"] == [], f"{kind} dispatched extractor despite invalid_argument: {res}"
        assert call["table"] not in rt.ops.list_tables()

    # Omitted source_columns on source_table="files" routes to document mode (page_text) and sees BODYMARKER.
    for kind, call in [
        ("extract_fields", {"table": "f_ext_doc", "source_table": "files", "fields": ["tag"]}),
        ("classify", {"table": "f_cls_doc", "source_table": "files", "labels": ["letter"]}),
    ]:
        r = client.post("/api/actions/probe_files_scope", json={"params": {"kind": kind, "call": call}})
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        assert res["err"] is None
        assert any("BODYMARKER" in s for s in res["seen"]), f"{kind} did not route to document text: {res}"
