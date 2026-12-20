import time

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from starlette.testclient import TestClient

from conftest import fake_action
from marquis.agent import make_agent_handler
from marquis.server import ShellRuntime, create_app


def test_groups(tmp_path):
    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        res = client.post('/api/upload', files={'file': ('data.csv', b'name\nKim\n')}, data={'group':'News'})
        assert res.is_success, res.text
        item = dict(item_kind='table', item_name=res.json()['open_table'], group_name='News')
        other = dict(item, group_name='Reports')
        assert client.post('/api/groups', json=[other, other]).is_success
        assert len(client.get('/api/state').json()['groups']) == 2
        assert client.request('DELETE', '/api/groups', json=item).is_success
    with ShellRuntime(tmp_path) as rt:
        group, = rt.inspect_workspace()['groups']
        assert group == dict(other, created_at=group['created_at'])


def ask(client, **body):
    res = client.post('/api/ask', json=body)
    assert res.is_success, res.text
    deadline = time.monotonic() + 15.0
    turn = None
    while time.monotonic() < deadline:
        turn = client.get('/api/turns/' + res.json()['turn_id']).json()
        if turn['status'] != 'pending':
            assert turn['status'] == 'done', turn
            return turn
        time.sleep(.02)
    raise AssertionError(turn)


def test_ask_user(tmp_path):
    calls = []
    def model(messages, info):
        calls.append(str(messages))
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart('ask_user', dict(question='Which source?', options=[
                dict(id='pdf', label='PDF'), dict(id='text', label='Text')]))])
        return ModelResponse(parts=[TextPart('Using PDF')])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        first = ask(client, prompt='Extract vendor')
        assert len(calls) == 1
        event, = [e for e in first['events'] if e['kind'] == 'user_question']
        answer = dict(question_id=event['payload']['question_id'], prompt='PDF')
        second = ask(client, **answer)
        assert second['reply'] == 'Using PDF'
        assert 'Extract vendor' in calls[1] and 'Which source?' in calls[1]
        assert client.post('/api/ask', json=answer).status_code == 400
        assert rt.store.get_turn(first['id'])['events'][-1]['payload']['answer'] == 'PDF'


def test_scratch_attachment(tmp_path, monkeypatch):
    seen = []
    def inspect(path):
        seen.append(path)
        return {'text_preview': 'temporary-preview-marker'}

    def model(messages, info):
        if not seen:
            return ModelResponse(parts=[ToolCallPart('inspect_attachment', {'attachment_id': meta['id']})])
        return ModelResponse(parts=[TextPart('Found sample')])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        monkeypatch.setattr(rt.ops, 'inspect_attachment', inspect, raising=False)
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        meta, = client.post('/api/chat-attachments', files={'file': ('sample.txt', b'sample')}).json()['attachments']
        assert client.post('/api/ask', json=dict(prompt='read', attachments=[dict(id='../shell.db')])).status_code == 400
        turn = ask(client, prompt='read', attachments=[meta])
        assert turn['attachments'] == [meta]
        assert seen[0].read_bytes() == b'sample'
        assert rt.get_state()['files_count'] == 0
        assert 'temporary-preview-marker' not in rt.store.latest_messages_json()
    assert not seen[0].exists()


def test_pdf_extract_requires_choice_then_honors_it(tmp_path):
    calls = []
    def model(messages, info):
        calls.append(str(messages))
        if len(calls) <= 2:
            return ModelResponse(parts=[ToolCallPart("run_action", dict(name="extract_fields", wait=True,
                params=dict(files=["checks.pdf"], input_mode="pdf")))])
        return ModelResponse(parts=[TextPart("Done")])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        fake_action(rt, "extract_fields", """
def run(bucket, params):
    return {"table": params["input_mode"]}
""")
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        meta, = client.post("/api/chat-attachments", files={"file": ("note.txt", b"memo")}).json()["attachments"]
        turn = ask(client, prompt="Extract invoice amounts", attachments=[meta])
        assert not rt.jobs.list_jobs()
        question, = [e["payload"] for e in turn["events"] if e["kind"] == "user_question"]
        assert [o["id"] for o in question["options"]] == ["text", "images"]
        ask(client, prompt="Text", question_id=question["question_id"])
        assert "Extract invoice amounts" in calls[1] and meta["id"] in calls[1]
        job, = rt.jobs.list_jobs()
        assert job["table"] == "text", job


@pytest.mark.parametrize("prompt,answer,mode", [
    ("Extract amounts using PDF mode", None, "pdf"),
    ("Extract amounts from extracted text", None, "text"),
    ('Extract with input_mode="images"', None, "images"),
    ("Extract invoices", "Use PDF", "pdf"),
    ("Extract invoices", "Extracted text", "text"),
    ("Extract invoices", "Images", "images"),
    ("Extract invoices", "Rendered pages", "pdf"),
])
def test_pdf_mode_from_user(tmp_path, prompt, answer, mode):
    calls = []
    def model(messages, info):
        calls.append(str(messages))
        if answer and len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("ask_user", dict(question="PDF or text?", options=[
                dict(id="pdf", label="Rendered pages"), dict(id="text", label="Text")]))])
        if len(calls) == 1 + bool(answer):
            return ModelResponse(parts=[ToolCallPart("run_action", dict(name="extract_fields", wait=True,
                params=dict(files=["checks.PDF "], input_mode="text" if mode != "text" else "pdf")))])
        return ModelResponse(parts=[TextPart("Done")])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        fake_action(rt, "extract_fields", """
def run(bucket, params):
    return {"table": params["input_mode"]}
""")
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        turn = ask(client, prompt=prompt, attachments=None)
        if answer:
            assert not any(e["kind"] == "tool_call" for e in turn["events"])
            turn = ask(client, prompt=answer, question_id=turn["id"])
        assert turn["reply"] == "Done"
        job, = rt.jobs.list_jobs()
        assert job["table"] == mode


@pytest.mark.parametrize("name", ["inspect_attachment", "find_similar_to_attachment"])
def test_corrupt_attachment_is_tool_error(tmp_path, monkeypatch, name):
    calls = []
    def broken(*args, **kwargs):
        raise OSError("Unreadable image")
    def model(messages, info):
        calls.append(str(messages))
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart(name, {"attachment_id": meta["id"]})])
        return ModelResponse(parts=[TextPart("Try a different file")])

    with ShellRuntime(tmp_path) as rt, TestClient(create_app(rt)) as client:
        monkeypatch.setattr(rt.ops, name, broken, raising=False)
        rt.agent_handler = make_agent_handler(rt, model=FunctionModel(model))
        meta, = client.post("/api/chat-attachments", files={"file": ("bad.png", b"bad")}).json()["attachments"]
        turn = ask(client, prompt="Inspect this image", attachments=[meta])
        assert "Unreadable image" in calls[1]
        assert turn["reply"] == "Try a different file"
