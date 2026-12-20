"""Thin Starlette + Uvicorn ASGI server and ShellRuntime for Marquis."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import inspect
import json
import mimetypes
import os
import re
import shutil
import socket
import tempfile
import threading
import uuid
from collections.abc import (
    AsyncIterator,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from pathlib import Path
from typing import Any

import anyio
import laceleaf
import uvicorn
from starlette.applications import Starlette
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Mount, Route
from laceleaf import ui as laceleaf_ui
from laceleaf.errors import LaceleafError

from marquis import secrets
from marquis.bucket_ops import BucketOps, check_ident, is_tabular_path, json_dumps
from marquis.jobs import (
    ActionFailedError,
    ActionNotFoundError,
    ActionStoppedError,
    JobManager,
)
from marquis.store import EventBus, Store
from marquis.tracing import (
    capture_trace_carrier,
    is_content_capture_enabled,
    trace_span,
)
from marquis.uploads import parse_multipart_key, stage_multipart_uploads

_ASSETS = Path(__file__).resolve().parent / "shell" / "assets"
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_MIME = {
    ".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".ts": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8", ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
}
TEXT_READER = "read_text"  # starter action that reads text layers after an upload


def _obj(val: Any, name: str = "payload") -> dict[str, Any]:
    if not isinstance(val, dict):
        raise ValueError(f"{name} must be a JSON object")
    return val


def _json_response(payload: Any, status_code: int = 200) -> Response:
    return Response(json_dumps(payload).encode("utf-8"), status_code=status_code,
                    media_type="application/json; charset=utf-8", headers=_NO_STORE)


def _mime_for(path: Path) -> str:
    return _MIME.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _resolve_static(base: Path, name: str) -> Path | None:
    root = base.resolve()
    target = (root / name).resolve()
    return target if target.is_relative_to(root) and target.is_file() else None


async def _read_json_body(request: Request) -> Any:
    body = await request.body()
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON body: {exc}") from None


def _default_countdown(value: float | None) -> float:
    if value is None:
        raw = os.environ.get("MARQUIS_ACTION_COUNTDOWN_SECONDS", "").strip()
        try:
            value = float(raw) if raw else 3.5
        except ValueError:
            value = 3.5
    return max(0.0, float(value))


class ShellRuntime:
    """Workbench runtime composing Laceleaf `BucketOps`, `Store`, `EventBus`, and `JobManager`."""

    def __init__(
        self,
        project_dir: Path | str,
        *,
        extract_model: str | None = None,
        ocr_model: str | None = None,
        transcribe_model: str | None = None,
        agent_model: str | None = None,
        agent_handler: Callable[[dict[str, Any]], Any] | None = None,
        action_countdown_seconds: float | None = None,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.project_key = hashlib.sha256(str(self.project_dir.resolve()).encode("utf-8")).hexdigest()[:16]
        self.bucket_path = self.project_dir / "bucket"
        self.bucket = laceleaf.open(self.bucket_path, create=True, lock_timeout=30.0)
        self.db_path = self.project_dir / "shell.db"
        self.extract_model, self.ocr_model, self.transcribe_model = extract_model, ocr_model, transcribe_model
        self.agent_model, self.agent_handler = agent_model, agent_handler
        self.action_countdown_seconds = _default_countdown(action_countdown_seconds)

        self.store = Store(self.db_path)
        self.store.interrupt_pending_columns()
        self.events = EventBus()
        self.ops = BucketOps(self.bucket)
        self.ops.derived_layers = self.store.list_derived_columns
        self.jobs = JobManager(
            self.project_dir,
            events=self.events,
            store=self.store,
            ops=self.ops,
            head_revision=self.ops.head_revision,
            env_defaults={
                "MARQUIS_EXTRACT_MODEL": extract_model,
                "MARQUIS_OCR_MODEL": ocr_model,
                "MARQUIS_TRANSCRIBE_MODEL": transcribe_model,
            },
            on_stop=self._on_job_stop,
        )
        self.instance_id = uuid.uuid4().hex[:12]
        self._agent_lock, self._enqueue_lock = asyncio.Lock(), asyncio.Lock()
        self._scratch = tempfile.TemporaryDirectory(prefix="marquis-chat-")
        self._attachments: dict[str, Path] = {}
        self._pending_turns: collections.deque[tuple[dict[str, Any], dict[str, Any], dict[str, str]]] = collections.deque()
        self._turn_worker: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._reader_lock, self._reader_state = threading.Lock(), "idle"  # idle | running | again | closed
        self._reader_thread: threading.Thread | None = None

    def __enter__(self) -> ShellRuntime:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close_watchers(self) -> None:
        self.events.close()
        for task in list(self._bg_tasks):
            if not (loop := task.get_loop()).is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(task.cancel)

    def close(self) -> None:
        with self._reader_lock:
            self._reader_state = "closed"
            reader = self._reader_thread
        self.jobs.stop_all(grace_seconds=1.5)
        if reader is not None:
            reader.join(timeout=5.0)
            self.jobs.stop_all(grace_seconds=1.5)  # a pass that started just before closing
        self.close_watchers()
        self._scratch.cleanup()
        self.store.close()
        with self.ops.lock, contextlib.suppress(Exception):
            self.bucket.close()

    # -- State, Workspace, Turns & Actions --

    def get_state(self) -> dict[str, Any]:
        tables = self.ops.list_tables()
        with self.ops.lock:
            files_count = int(self.ops.bucket["files"].count()) if "files" in self.ops.bucket.names() else 0
        return {
            "instance_id": self.instance_id, "project_key": self.project_key, "tables": tables,
            "groups": self.store.groups(), "files_count": files_count,
            "actions": self.jobs.list_actions(), "secrets": sorted(secrets.load()),
            "jobs": self.jobs.list_jobs(), "turns": self.store.list_turns(),
            "capabilities": {
                "extract_model": self.extract_model, "ocr_model": self.ocr_model,
                "transcribe_model": self.transcribe_model, "agent_model": self.agent_model,
            },
        }

    def inspect_workspace(self, ui_context: Mapping[str, Any] | None = None) -> dict[str, Any]:
        workspace = self.ops.inspect_workspace(
            actions=self.jobs.list_actions_info(),
            jobs=self.jobs.list_jobs(), ui_context=ui_context,
        )
        workspace["groups"] = self.store.groups()
        return workspace

    def save_attachments(self, paths: Iterable[Path]) -> list[dict[str, str]]:
        result = []
        for path in paths:
            key = uuid.uuid4().hex
            target = Path(self._scratch.name) / key / path.name
            target.parent.mkdir()
            shutil.move(path, target)
            self._attachments[key] = target
            result.append({"id": key, "name": target.name})
        return result

    def attachment_path(self, key: str) -> Path:
        if not isinstance(key, str) or key not in self._attachments:
            raise ValueError("Attachment unavailable. Please attach it again.")
        return self._attachments[key]

    def table_stats(self, name: str) -> dict[str, Any]:
        return self.ops.table_stats(name)

    def complete_turn(self, turn_id: str, reply: str = "", messages_json: str | bytes | Any = None, error: str | None = None) -> dict[str, Any]:
        turn = self.store.complete_turn(turn_id, reply, messages_json=messages_json, error=error)
        self.events.publish("turn_updated", turn)
        return turn

    async def submit_ask_async(self, payload: dict[str, Any], *, trace_context: Mapping[str, str] | None = None) -> dict[str, Any]:
        p = _obj(payload, "ask")
        prompt = p.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("ask payload requires a non-empty 'prompt'")
        ui_ctx = dict(p["ui_context"]) if isinstance(p.get("ui_context"), Mapping) else {}
        tab_id = p.get("tab_id", ui_ctx.get("tab_id"))
        if "tab_id" in p or "tab_id" in ui_ctx:
            if not isinstance(tab_id, str) or not tab_id.strip():
                raise ValueError("tab_id must be a non-empty string")
            ui_ctx["tab_id"] = tab_id
        trace_ctx = dict(trace_context) if isinstance(trace_context, Mapping) else capture_trace_carrier()
        attachments = p.get("attachments") or []
        if not isinstance(attachments, list) or not all(isinstance(a, dict) for a in attachments):
            raise ValueError("attachments must be a list of attachment objects")
        question_id = p.get("question_id")
        if question_id is not None and (not isinstance(question_id, str) or not question_id.strip()):
            raise ValueError("question_id must be a non-empty string")
        ui_ctx.pop("attachments", None)
        ui_ctx.pop("answer_to", None)
        if attachments:
            attachments = [{"id": a.get("id"), "name": self.attachment_path(a.get("id")).name} for a in attachments]
            ui_ctx["attachments"] = attachments
        async with self._enqueue_lock:
            turn = await anyio.to_thread.run_sync(lambda: self.store.create_turn(
                prompt, attachments=attachments, question_id=question_id))
            if question_id:
                original = await anyio.to_thread.run_sync(self.store.get_turn, question_id)
                events = original["events"]
                event = next(e for e in reversed(events) if e["kind"] == "user_question")
                ui_ctx["answer_to"] = dict(event["payload"], original_prompt=original["prompt"])
                if original.get("attachments"):
                    ui_ctx["attachments"] = original["attachments"] + attachments
                self.events.publish("turn_event", next(e for e in reversed(events) if e["kind"] == "user_answer"))
            self.events.publish("turn_updated", turn)
            if self.agent_handler is not None:
                self._pending_turns.append((turn, ui_ctx, trace_ctx))
                self._ensure_turn_worker()
        return {"turn_id": turn["id"], "seq": turn["seq"], "status": turn["status"]}

    def _ensure_turn_worker(self) -> None:
        if self._turn_worker is not None and not self._turn_worker.done():
            return
        task = asyncio.get_running_loop().create_task(self._drain_turns())
        self._turn_worker = task
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _drain_turns(self) -> None:
        async with self._agent_lock:
            while self._pending_turns:
                turn, ui_ctx, trace_ctx = self._pending_turns.popleft()
                if (handler := self.agent_handler) is None:
                    continue
                ctx_turn = {
                    **turn, "ui_context": ui_ctx,
                    **({"_trace_context": trace_ctx} if trace_ctx else {}),
                }
                try:
                    if inspect.iscoroutinefunction(handler):
                        await handler(ctx_turn)
                    else:
                        res = await anyio.to_thread.run_sync(handler, ctx_turn)
                        if inspect.isawaitable(res):
                            await res
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await anyio.to_thread.run_sync(self.complete_turn, turn["id"], "", None, str(exc))
            self._turn_worker = None

    # -- Delegated Bucket & Job Operations --

    def run_sql(self, sql: str, params: Any = None) -> dict[str, Any]:
        return self.ops.run_sql(sql, params)

    def search(self, q: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self.ops.search(q, **kwargs)

    def upload_files(self, staged_paths: Iterable[Path | str] | Mapping[str, Path | str]) -> dict[str, Any]:
        res = self.ops.upload_files(staged_paths)
        if res["uploaded"] > 0:
            self.events.publish("data_changed", {"source": "upload", "tables_added": res["tables_added"]})
        res["text_reading"] = self._start_text_reading() if res.get("documents") else None
        return res

    def _start_text_reading(self) -> str:
        """Read new pages' text as a stoppable job. One reader at a time; a drop during a run queues one more pass."""
        with self._reader_lock:
            if self._reader_state == "closed":
                return "closed"
            if self._reader_state != "idle":
                self._reader_state = "again"
                return "queued"
            self._reader_state = "running"
        self._reader_thread = threading.Thread(target=self._run_text_reader, name="marquis-text-reader", daemon=True)
        self._reader_thread.start()
        return "started"

    def _on_job_stop(self, action: str) -> None:
        if action == TEXT_READER:
            with self._reader_lock:
                if self._reader_state == "again":
                    self._reader_state = "running"

    def _run_text_reader(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                self.jobs.run(TEXT_READER, {})
            with self._reader_lock:
                if self._reader_state == "again":
                    self._reader_state = "running"
                    continue
                if self._reader_state != "closed":
                    self._reader_state = "idle"
                return

    def import_table_file(self, table_name: str, path: Path | str, *, key: str | Sequence[str] | None = None,
                          mode: str = "append") -> dict[str, Any]:
        res = self.ops.import_table_file(table_name, path, key=key, mode=mode)
        self.events.publish("data_changed", {"source": "import", "table": res["table"]})
        return res

    def upsert_table(self, table_name: str, rows: list[dict[str, Any]], *, key: str | Sequence[str] | None = None,
                     mode: str = "append") -> dict[str, Any]:
        res = self.ops.upsert_table(table_name, rows, key=key, mode=mode)
        self.events.publish("data_changed", {"source": "table", "table": res["table"]})
        return res

    def edit_group(self, operation, body):
        from .query import quote_ident

        name = body.get("source_table")
        if not isinstance(name, str) or not name.strip() or body.get("group_id") is None:
            raise ValueError("Provide source_table and group_id")
        group = str(body["group_id"])
        with self.jobs.group_writer(name if operation != "labels" else None), self.ops.lock:
            rel = self.bucket[name]
            bindings = rel.bindings
            binding = bindings.get("group")
            if not isinstance(binding, dict) or binding.get("kind") != "group":
                raise ValueError("Group edits require a group binding")
            col = binding.get("column")
            keys = list(rel.key_columns)
            if (col not in rel.columns
                    or not keys or col in keys or self.bucket.names()[name] != "table"):
                raise ValueError("Group edits require a keyed table with a writable group binding")
            predicate = f"CAST({quote_ident(col)} AS VARCHAR) = ?"
            members = rel.filter(predicate, params=[group])
            if not members.limit(1).count():
                raise ValueError("No members in that group")
            label = ""
            if operation == "labels":
                if not isinstance(body.get("label"), str):
                    raise ValueError("Expected a label")
                label = body["label"].strip()
            elif operation in ("merge", "exclude"):
                target = None
                if operation == "merge":
                    into = body.get("into")
                    if into is None or group == str(into):
                        raise ValueError("Choose another existing group")
                    dest = rel.filter(predicate, params=[str(into)]).project(quote_ident(col)).fetchone()
                    if dest is None:
                        raise ValueError("Choose another existing group")
                    target = dest[0]
                else:
                    evidence = bindings.get("cite")
                    cite = evidence.get("column") if isinstance(evidence, dict) else None
                    if cite not in rel.cite_columns or not body.get("cite"):
                        raise ValueError("Select a cited member")
                    value = body["cite"]
                    many = str(rel.types[rel.columns.index(cite)]).endswith("[]")
                    column = quote_ident(cite)
                    if isinstance(value, str) and many:
                        condition = f"list_contains({column}, ?)"
                    elif isinstance(value, str) or (many and isinstance(value, list) and all(isinstance(v, str) for v in value)):
                        condition = f"{column} = ?"
                    else:
                        raise ValueError("Expected a citation reference or list of references")
                    members = members.filter(condition, params=[value])
                    if members.limit(2).count() != 1:
                        raise ValueError("Select one existing member of this group")
                rows = members.project(", ".join(map(quote_ident, keys))).to_records(citations=False)
                self.bucket.add_table(name, [dict(row, **{col: target}) for row in rows],
                                      key=keys, partial=True)
                if operation == "exclude" and self.bucket[name].filter(predicate, params=[group]).limit(1).count():
                    label = None
            else:
                raise ValueError("Unknown group operation")
            if label is not None:
                self.store.set_label(name, group, label)
        self.events.publish("data_changed", {"source": operation, "table": name})
        return {"ok": True}

    def list_actions(self) -> list[str]:
        return self.jobs.list_actions()

    def run_action(self, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.jobs.run(name, params)


def create_app(rt: ShellRuntime) -> Starlette:
    """Build the thin Starlette ASGI application for ``rt``."""

    def serve_index(_request: Request) -> Response:
        idx = _ASSETS / "index.html"
        return Response(idx.read_bytes(), media_type="text/html; charset=utf-8", headers=_NO_STORE) if idx.is_file() else _json_response({"ok": False, "error": "missing index.html"}, 404)

    def serve_shell_asset(request: Request) -> Response:
        name = request.path_params.get("name", "")
        if not name or "\x00" in name or "\\" in name or ".." in Path(name).parts or Path(name).is_absolute():
            raise ValueError(f"invalid asset: {name!r}")
        fp = _resolve_static(_ASSETS, name)
        if fp is None:
            raise KeyError(f"missing asset: /shell/{name}")
        return Response(fp.read_bytes(), media_type=_mime_for(fp), headers=_NO_STORE)

    def serve_view(request: Request) -> Response:
        slug = request.path_params.get("slug", "")
        vf = _resolve_static(_ASSETS.parents[1] / "views" / "assets", slug + ".js")
        if vf is None or not vf.is_file():
            raise KeyError(f"view not found: /views/{slug}.js")
        return Response(vf.read_bytes(), media_type="application/javascript; charset=utf-8", headers=_NO_STORE)

    async def api_state(_request: Request) -> Response:
        return _json_response(await anyio.to_thread.run_sync(rt.get_state))

    async def api_events(request: Request) -> Response:
        sse_headers = {**_NO_STORE, "X-Accel-Buffering": "no"}
        if request.method == "HEAD":
            return Response(b"", status_code=200, media_type="text/event-stream", headers=sse_headers)

        async def _stream() -> AsyncIterator[bytes]:
            with rt.events.subscription() as q:
                if q is None:
                    return
                yield b'retry: 300\nevent: ready\ndata: {"ok":true}\n\n'
                with contextlib.suppress(asyncio.CancelledError):
                    while not await request.is_disconnected():
                        try:
                            item = await asyncio.wait_for(q.get(), timeout=15.0)
                        except TimeoutError:
                            yield b": keepalive\n\n"
                            continue
                        if item is None:
                            break
                        yield f"event: {item[0]}\ndata: {json_dumps(item[1])}\n\n".encode()

        return StreamingResponse(_stream(), media_type="text/event-stream", headers=sse_headers)

    async def api_ask(request: Request) -> Response:
        with trace_span("marquis.http.ask") as span:
            res = await rt.submit_ask_async(await _read_json_body(request))
            span.set_attribute("turn_id", res["turn_id"])
            return _json_response(res)

    async def api_turn(request: Request) -> Response:
        turn_id = request.path_params.get("turn_id", "")
        turn = await anyio.to_thread.run_sync(rt.store.get_turn, turn_id)
        if turn is None:
            raise KeyError(f"turn not found: {turn_id!r}")
        return _json_response(turn)

    async def api_jobs(_request: Request) -> Response:
        return _json_response({"jobs": rt.jobs.list_jobs()})

    async def api_job(request: Request) -> Response:
        job_id = request.path_params.get("job_id", "")
        if (job := rt.jobs.get_job(job_id)) is None:
            raise KeyError(f"job not found: {job_id!r}")
        return _json_response(job)

    async def api_job_control(request: Request) -> Response:
        job_id = request.path_params.get("job_id", "")
        if rt.jobs.get_job(job_id) is None:
            raise KeyError(f"job not found: {job_id!r}")
        is_start = request.url.path.endswith("/start")
        changed = await anyio.to_thread.run_sync(rt.jobs.start_job_now if is_start else rt.jobs.stop_job, job_id)
        return _json_response({"ok": True, "job_id": job_id, ("started" if is_start else "stopped"): changed})

    async def api_secrets(request: Request) -> Response:
        if request.method in ("POST", "DELETE"):
            origin, host = request.headers.get("origin"), request.headers.get("host")
            if not host or (origin is not None and origin != f"{request.url.scheme}://{host}"):
                return _json_response({"ok": False, "error": "Expected same origin"}, 403)
            if request.method == "POST":
                if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                    return _json_response({"ok": False, "error": "Expected application/json"}, 415)
                data = _obj(await _read_json_body(request), "credential")
                await anyio.to_thread.run_sync(secrets.save, data.get("name"), data.get("value"))
            else:
                await anyio.to_thread.run_sync(secrets.delete, request.path_params["name"])
            return _json_response({"ok": True, "secrets": sorted(await anyio.to_thread.run_sync(secrets.load))})
        return _json_response({"secrets": sorted(await anyio.to_thread.run_sync(secrets.load))})

    def api_actions(_request: Request) -> Response:
        return _json_response({"actions": rt.jobs.list_actions_info()})

    async def api_action(request: Request) -> Response:
        name = request.path_params.get("name", "")
        if request.method in ("GET", "HEAD"):
            return _json_response(await anyio.to_thread.run_sync(rt.jobs.describe_action, name))
        with trace_span("marquis.http.action", action=name):
            d = _obj(await _read_json_body(request), "action payload")
            params = ({} if d["params"] is None else _obj(d["params"], "params")) if (set(d.keys()) == {"params"}) else d
            if request.query_params.get("background") == "1":
                turn_id = request.query_params.get("turn_id")
                if turn_id and not await anyio.to_thread.run_sync(rt.store.get_turn, turn_id):
                    raise KeyError("Unknown turn")
                return _json_response(await anyio.to_thread.run_sync(lambda: rt.jobs.start(name, params, turn_id=turn_id)), 202)
            return _json_response(await rt.jobs.run_async(name, params))

    async def api_sql(request: Request) -> Response:
        d = _obj(await _read_json_body(request), "sql")
        return _json_response(await anyio.to_thread.run_sync(rt.run_sql, d.get("sql") or d.get("query") or "", d.get("params")))

    async def api_table_read(request: Request) -> Response:
        name, qp = request.path_params["name"], request.query_params
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "columns":
            return _json_response(await anyio.to_thread.run_sync(
                rt.ops.inspect_columns, name, qp.get("q", ""), int(qp.get("offset", 0)), int(qp.get("limit", 50))))
        if action == "row" and "row" not in qp:
            raise ValueError("row key required")
        export = action == "export.csv"
        data = await anyio.to_thread.run_sync(lambda: rt.ops.table_data(name, qp, export=export))
        if export:
            return StreamingResponse(data, media_type="text/csv",
                                     headers={"Content-Disposition": f'attachment; filename="{check_ident(name)}.csv"'})
        return _json_response(data)

    async def api_table_map_meta(request: Request) -> Response:
        name, qp = request.path_params["name"], request.query_params
        data = await anyio.to_thread.run_sync(lambda: rt.ops.table_map_meta(name, qp))
        return _json_response(data)

    async def api_table_map_points(request: Request) -> Response:
        name, qp = request.path_params["name"], request.query_params
        data = await anyio.to_thread.run_sync(lambda: rt.ops.table_map_points(name, qp))
        return _json_response(data)

    async def api_table_map_tile(request: Request) -> Response:
        name, qp = request.path_params["name"], request.query_params
        z_raw, x_raw, y_mvt = request.path_params["z"], request.path_params["x"], request.path_params["y_mvt"]
        if not y_mvt.endswith(".mvt"):
            raise KeyError(f"not found: {request.url.path}")
        y_raw = y_mvt[:-4]
        if not all(re.fullmatch(r"[0-9]+", part) for part in (z_raw, x_raw, y_raw)):
            raise ValueError("tile coordinates must be non-negative integers")
        tile_bytes, immutable = await anyio.to_thread.run_sync(
            lambda: rt.ops.table_map_tile(name, int(z_raw), int(x_raw), int(y_raw), qp)
        )
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache",
            "X-Content-Type-Options": "nosniff",
        }
        if not tile_bytes:
            return Response(status_code=204, headers=headers)
        return Response(content=tile_bytes, status_code=200, media_type="application/vnd.mapbox-vector-tile", headers=headers)

    async def api_search(request: Request) -> Response:
        qp = request.query_params
        q, kind = qp.get("q") or "", qp.get("kind") or qp.get("relation")
        span_attrs: dict[str, Any] = {"kind": kind or "all", **({"query": q} if is_content_capture_enabled() else {})}
        with trace_span("marquis.http.search", **span_attrs) as span:
            raw_limit = qp.get("limit")
            limit = max(1, int(raw_limit)) if (raw_limit and raw_limit.strip()) else 100
            files = [f for f in qp.getlist("file") if f] or None
            search_params: Any = None
            if (raw_params := qp.get("params")) and raw_params.strip():
                try:
                    search_params = json.loads(raw_params)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid search params JSON: {exc}") from None
            hits = await anyio.to_thread.run_sync(lambda: rt.ops.search_page(
                q, kind=kind, file=files, table=qp.get("table"), col=qp.get("col"),
                val=qp.get("val"), where=qp.get("where"), params=search_params, limit=limit, offset=int(qp.get("offset", 0)),
            ))
            span.set_attribute("hits_count", len(hits["hits"]))
            return _json_response({"query": q, "kind": kind or "all", **hits})

    async def api_groups(request: Request) -> Response:
        if request.method in ("POST", "DELETE"):
            body = await _read_json_body(request)
            items = body if isinstance(body, list) else [body]
            await anyio.to_thread.run_sync(lambda: rt.store.edit_groups(items, remove=request.method == "DELETE"))
            rt.events.publish("data_changed", {"source": "groups"})
        return _json_response({"groups": await anyio.to_thread.run_sync(rt.store.groups)})

    async def api_attachments(request: Request) -> Response:
        async with stage_multipart_uploads(request) as (staged, _):
            return _json_response({"attachments": await anyio.to_thread.run_sync(rt.save_attachments, staged)})

    async def api_upload(request: Request) -> Response:
        with trace_span("marquis.http.upload") as span:
            async with stage_multipart_uploads(request) as (staged, fields):
                span.set_attribute("files_count", len(staged))
                res = await anyio.to_thread.run_sync(rt.upload_files, staged)
                if group := fields.get("group", [""])[0].strip():
                    items = [dict(item_kind="file", item_name=f, group_name=group) for f in res["filenames"] if not is_tabular_path(f)]
                    items.extend(dict(item_kind="table", item_name=t, group_name=group) for t in res["tables_added"])
                    await anyio.to_thread.run_sync(rt.store.edit_groups, items)
                    rt.events.publish("data_changed", {"source": "groups"})
            span.set_attribute("uploaded", int(res.get("uploaded") or 0))
            return _json_response(res)

    async def api_table_import(request: Request) -> Response:
        tname = request.path_params.get("name", "").strip("/")
        async with stage_multipart_uploads(request) as (staged, fields):
            mode_vals = fields.get("mode") or []
            mode = mode_vals[0].strip().lower() if mode_vals and mode_vals[0].strip() else "append"
            key = parse_multipart_key(fields.get("key") or [])
            res = await anyio.to_thread.run_sync(lambda: rt.import_table_file(tname, staged[0], key=key, mode=mode))
        return _json_response(res)

    async def api_table(request: Request) -> Response:
        tname, p = request.path_params.get("name", "").strip("/"), await _read_json_body(request)
        if isinstance(p, list):
            rows, key, mode = p, None, "append"
        else:
            d = _obj(p, "table")
            key, mode = d.get("key"), str(d.get("mode") or "append")
            rows = d["rows"] if "rows" in d else ([d["row"]] if "row" in d else [{k: v for k, v in d.items() if k not in {"key", "mode"}}])
        return _json_response(await anyio.to_thread.run_sync(lambda: rt.upsert_table(tname, rows, key=key, mode=mode)))

    async def api_bookmarks(request: Request) -> Response:
        if request.method == "POST":
            body = _obj(await _read_json_body(request), "bookmark")
            bm = await anyio.to_thread.run_sync(rt.store.save_bookmark, body.get("name"), body.get("spec"), body.get("spec_key"))
            rt.events.publish("data_changed", {"reason": "bookmarks"})
            return _json_response({"bookmark": bm, "bookmarks": await anyio.to_thread.run_sync(rt.store.bookmarks)})
        if request.method == "DELETE":
            await anyio.to_thread.run_sync(rt.store.delete_bookmark, request.path_params["id"])
            rt.events.publish("data_changed", {"reason": "bookmarks"})
        return _json_response({"bookmarks": await anyio.to_thread.run_sync(rt.store.bookmarks)})

    async def api_edit_group(request):
        if request.method != "POST":
            return _json_response({"rows": await anyio.to_thread.run_sync(rt.store.labels)})
        body = _obj(await _read_json_body(request))
        return _json_response(await anyio.to_thread.run_sync(rt.edit_group, request.url.path.rsplit("/", 1)[1], body))

    async def _err_laceleaf(_req: Request, exc: Exception) -> Response:
        assert isinstance(exc, LaceleafError)
        if exc.code == "policy_violation":
            return _json_response({"ok": False, "error": f"{exc.message}. Derived layers aren't directly editable; save edits to a keyed companion table.", "code": exc.code}, 409)
        code = 404 if exc.code in {"not_found", "unknown_name", "unknown_ref"} else (500 if exc.code == "run_failed" else 400)
        return _json_response({"ok": False, "error": exc.message, "code": exc.code}, code)

    async def _err_stopped(_req: Request, exc: Exception) -> Response:
        assert isinstance(exc, ActionStoppedError)
        return _json_response({"ok": False, "cancelled": True, "job_id": exc.job_id, "action": exc.action,
                               "code": "action_stopped", "error": str(exc) or "Stopped"}, 499)

    async def _err_failed(_req: Request, exc: Exception) -> Response:
        assert isinstance(exc, ActionFailedError)
        return _json_response({"ok": False, "job_id": exc.job_id, "action": exc.action, "code": "action_failed", "error": str(exc)}, 500)

    routes = [
        Route("/", serve_index, methods=["GET", "HEAD"]),
        Route("/shell/{name:path}", serve_shell_asset, methods=["GET", "HEAD"]),
        Route("/views/{slug}.js", serve_view, methods=["GET", "HEAD"]),
        Route("/api/state", api_state, methods=["GET", "HEAD"]),
        Route("/api/events", api_events, methods=["GET", "HEAD"]),
        Route("/api/groups", api_groups, methods=["GET", "POST", "DELETE"]),
        Route("/api/chat-attachments", api_attachments, methods=["POST"]),
        Route("/api/ask", api_ask, methods=["POST"]),
        Route("/api/turns/{turn_id}", api_turn, methods=["GET", "HEAD"]),
        Route("/api/jobs", api_jobs, methods=["GET", "HEAD"]),
        Route("/api/jobs/{job_id}", api_job, methods=["GET", "HEAD"]),
        Route("/api/jobs/{job_id}/start", api_job_control, methods=["POST"]),
        Route("/api/jobs/{job_id}/stop", api_job_control, methods=["POST"]),
        Route("/api/secrets", api_secrets, methods=["GET", "POST"]),
        Route("/api/secrets/{name}", api_secrets, methods=["DELETE"]),
        Route("/api/bookmarks", api_bookmarks, methods=["GET", "POST"]),
        Route("/api/bookmarks/{id}", api_bookmarks, methods=["DELETE"]),
        Route("/api/labels", api_edit_group, methods=["GET", "POST"]),
        Route("/api/merge", api_edit_group, methods=["POST"]),
        Route("/api/exclude", api_edit_group, methods=["POST"]),
        Route("/api/actions", api_actions),
        Route("/api/actions/{name:path}", api_action, methods=["GET", "POST"]),
        Route("/api/tables/{name}/columns", api_table_read),
        Route("/api/tables/{name}/row", api_table_read),
        Route("/api/tables/{name}/rows", api_table_read),
        Route("/api/tables/{name}/export.csv", api_table_read),
        Route("/api/tables/{name}/tiles/meta", api_table_map_meta, methods=["GET", "HEAD"]),
        Route("/api/tables/{name}/tiles/points", api_table_map_points, methods=["GET", "HEAD"]),
        Route("/api/tables/{name}/tiles/{z}/{x}/{y_mvt}", api_table_map_tile, methods=["GET", "HEAD"]),
        Route("/api/sql", api_sql, methods=["POST"]),
        Route("/api/search", api_search, methods=["GET", "HEAD"]),
        Route("/api/upload", api_upload, methods=["POST"]),
        Route("/api/tables/{name}/import", api_table_import, methods=["POST"]),
        Route("/api/tables/{name}", api_table, methods=["POST"]),

        Mount("/laceleaf", app=laceleaf_ui.asgi_app(rt.bucket, prefix="")),
    ]
    return Starlette(
        routes=routes,
        exception_handlers={

            ActionNotFoundError: lambda _r, e: _json_response({"ok": False, "error": str(e), "code": "action_not_found"}, 404),
            ActionStoppedError: _err_stopped,
            ActionFailedError: _err_failed,
            KeyError: lambda _r, e: _json_response({"ok": False, "error": str(e.args[0]) if e.args else str(e)}, 404),
            LaceleafError: _err_laceleaf,
            MultiPartException: lambda _r, e: _json_response({"ok": False, "error": str(e)}, 400),
            ValueError: lambda _r, e: _json_response({"ok": False, "error": str(e)}, 400),
            500: lambda _r, _e: _json_response({"ok": False, "error": "internal server error"}, 500),
        },
    )


class _UvicornServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, ready: threading.Event) -> None:
        super().__init__(config)
        self._ready = ready

    def install_signal_handlers(self) -> None:
        pass

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            self._ready.set()


class ShellServer:
    """Managed Uvicorn ASGI server hosting a ``ShellRuntime`` on a daemon thread."""

    def __init__(self, runtime: ShellRuntime, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.runtime, self.app = runtime, create_app(runtime)
        sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        sock.set_inheritable(True)
        addr = sock.getsockname()
        self._sock: socket.socket | None = sock
        self.host, self.port = str(addr[0]), int(addr[1])
        self.url = f"http://{f'[{self.host}]' if ':' in self.host else self.host}:{self.port}/"
        self._server: _UvicornServer | None = None
        self._thread: threading.Thread | None = None
        self._start_error: BaseException | None = None

    def start(self) -> ShellServer:
        if self._thread is not None:
            return self
        if self._sock is None:
            raise RuntimeError("ShellServer cannot be restarted after stop()")
        self.runtime.events.reopen()
        ready = threading.Event()
        server = _UvicornServer(uvicorn.Config(
            self.app, host=self.host, port=self.port, log_level="warning", access_log=False, timeout_graceful_shutdown=2
        ), ready)
        self._server, self._start_error = server, None

        def _run() -> None:
            try:
                assert self._sock is not None
                server.run(sockets=[self._sock])
            except BaseException as exc:
                self._start_error = exc
            finally:
                ready.set()

        self._thread = threading.Thread(target=_run, daemon=True, name=f"marquis-uvicorn-{self.port}")
        self._thread.start()
        ready.wait(timeout=10.0)
        if self._start_error is not None:
            raise self._start_error
        if not server.started:
            raise RuntimeError("ShellServer failed to start within timeout")
        return self

    def stop(self) -> None:
        self.runtime.close_watchers()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None
        self._server = None

    def __enter__(self) -> ShellServer:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()


@contextlib.contextmanager
def serve_shell(project_dir: Path | str, *, host: str = "127.0.0.1", port: int = 0, **kwargs: Any) -> Iterator[ShellServer]:
    with ShellRuntime(project_dir, **kwargs) as runtime, ShellServer(runtime, host=host, port=port) as server:
        yield server


__all__ = [
    "ActionFailedError", "ActionNotFoundError", "ActionStoppedError",
    "ShellRuntime", "ShellServer", "create_app", "serve_shell",
]
