"""Cancellable subprocess job manager for built-in actions."""
from __future__ import annotations

import contextlib
import contextvars
import copy
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import anyio
from laceleaf.errors import LaceleafError

from marquis import actions, secrets
from marquis.actions.helpers import FIELD_TYPE_ALIASES, FIELD_TYPES
from marquis.bucket_ops import json_dumps
from marquis.store import EventBus, Store
from marquis.tracing import inject_trace_env, trace_span

_JOB_HISTORY = 20
_SECRET_KEY_RE = re.compile(r"api[_-]?key|password|token|secret|authorization|credential", re.I)


class ActionNotFoundError(FileNotFoundError):
    """Raised when a requested project action does not exist."""


class _ActionError(RuntimeError):
    def __init__(self, message: str, *, job_id: str | None = None, action: str | None = None) -> None:
        super().__init__(message)
        self.job_id, self.action = job_id, action


class ActionFailedError(_ActionError):
    """Raised when a project action subprocess fails."""


class ActionStoppedError(_ActionError):
    """Raised when a running project action is stopped mid-run."""

    def __init__(self, message: str = "Stopped", *, job_id: str | None = None, action: str | None = None) -> None:
        super().__init__(message, job_id=job_id, action=action)


def _copy_job(record: dict[str, Any]) -> dict[str, Any]:
    snap = dict(record)
    if isinstance(snap.get("progress"), dict):
        snap["progress"] = dict(snap["progress"])
    if isinstance(snap.get("params"), dict):
        snap["params"] = copy.deepcopy(snap["params"])
    return snap


def _attach_field_types(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for param in params:
        if param.get("type") == "fields":
            param["field_types"] = list(FIELD_TYPES)
            param["field_type_aliases"] = dict(FIELD_TYPE_ALIASES)
    return params


def _action_meta(name):
    mod = actions.builtin(name)
    return dict(name=name, title=getattr(mod, "TITLE", name.replace("_", " ").title()), summary=(mod.__doc__ or "").strip().split("\n")[0],
                params=_attach_field_types(copy.deepcopy(getattr(mod, "PARAMS", []))), examples=getattr(mod, "EXAMPLES", []))


def secrets_safe_args(value: Any) -> Any:
    """Omit credential fields, including model-supplied placeholders, from turn events."""
    if isinstance(value, dict):
        return {k: secrets_safe_args(v) for k, v in value.items() if not _SECRET_KEY_RE.search(k)}
    if isinstance(value, list):
        return [secrets_safe_args(v) for v in value]
    return value


def _job_details(action: str, params: dict[str, Any], layer: dict[str, Any] | None) -> dict[str, Any]:
    source = layer["source_table"] if layer else params.get("source_table")
    fields = layer["columns"] if layer else params.get("fields")
    columns = [k for k in fields if isinstance(k, str)] if isinstance(fields, (list, dict)) else []
    if action == "geocode":
        source = params.get("table")
        title = f"Geocode {params.get('address_column', '')} ({params.get('provider') or 'geocodio'})"
    else:
        title = "Add column" if action == "enrich" else action.replace("_", " ").capitalize()
        if columns:
            title += " " + ", ".join(columns)
        if source:
            title += f" on {source}"
        elif params.get("table"):
            title += f" → {params['table']}"
    return {"title": title, "source_table": source, "target_columns": columns}


def _drain_stderr(channel, out, lock: threading.Lock, redact: Callable[[Any], Any]) -> None:
    with channel:
        for line in channel:
            with lock:
                if out.closed:
                    break
                out.write(redact(line))
        # A helper may outlive the action. Keep its pipe writable until EOF.
        while channel.read(65536):
            pass


class JobManager:
    """Runs built-in actions in tracked cancellable subprocesses."""

    def __init__(
        self,
        project_dir: Path | str,
        *,
        events: EventBus,
        store: Store | None = None,
        ops: Any = None,
        head_revision: Callable[[], int | None] | None = None,
        env_defaults: Mapping[str, str | None] | None = None,
        on_stop: Callable[[str], None] | None = None,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.events, self.store, self._ops, self._on_stop = events, store, ops, on_stop
        self._head_revision_fn = head_revision
        self._env_defaults = dict(env_defaults or {})
        self._lock = threading.Lock()
        self._finished: deque[str] = deque()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active: dict[str, dict[str, Any]] = {}

        self._group_writers: set[str] = set()

    @contextlib.contextmanager
    def group_writer(self, name):
        """Keep detection and manual membership edits from overwriting each other."""
        if name is None:
            yield
            return
        with self._lock:
            if name in self._group_writers:
                raise ValueError(f"Groups in {name} are being updated. Try again when finished.")
            self._group_writers.add(name)
        try:
            yield
        finally:
            with self._lock:
                self._group_writers.remove(name)

    def _validate_name(self, name):
        if name not in actions.BUILTINS:
            raise ActionNotFoundError(f"action not found: {name!r}")
        return name

    def list_actions(self):
        return sorted(actions.BUILTINS)

    def describe_action(self, name):
        return _action_meta(self._validate_name(name))

    def list_actions_info(self):
        return [{k: v for k, v in _action_meta(name).items() if k not in ("params", "examples")}
                for name in self.list_actions()]

    def _head_revision(self) -> int | None:
        if self._head_revision_fn is None:
            return None
        with contextlib.suppress(Exception):
            return self._head_revision_fn()
        return None

    @staticmethod
    def _terminate_process_group(proc: subprocess.Popen[str], pid: int, *, grace_seconds: float = 2.5) -> None:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(pid, signal.SIGTERM)
            deadline = time.monotonic() + max(0.0, float(grace_seconds))
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
        # Ensure no grandchild in the process group survives after leader exit.
        with contextlib.suppress(OSError):
            os.killpg(pid, 0)
            os.killpg(pid, signal.SIGKILL)

    def _update_layer(self, job_id: str, layer: dict[str, Any], data: dict[str, Any]) -> bool:
        # The child can allocate a suffix when the proposed name already exists; skip internal/cache tables.
        name = data.get("layer") or data.get("table")
        if (not isinstance(name, str) or not name or name.startswith("_")
                or name == layer.get("cache_table") or name == layer["layer_name"]):
            return False
        layer["layer_name"] = name
        self.store.register_columns(job_id, layer)
        return True

    def _finish(self, record: dict[str, Any], status: str, error: str | None, result: Any) -> dict[str, Any]:
        with self._lock:
            record.update(status=status, error=error, finished_at=time.time())
            if status == "done" and isinstance(result, dict):
                for key, typ in (
                    *( (k, str) for k in ("table", "open_view", "open_table", "message", "missing_col") ),
                    *( (k, int) for k in ("rows", "failed", "matched", "missing", "total") ),
                ):
                    if type(result.get(key)) is typ:
                        record[key] = result[key]
            self._finished.append(record["id"])
            if len(self._finished) > _JOB_HISTORY:
                del self._jobs[self._finished.popleft()]
            return _copy_job(record)

    def list_jobs(self, *, max_finished: int = _JOB_HISTORY) -> list[dict[str, Any]]:
        with self._lock:
            active = [_copy_job(j) for j in self._jobs.values() if j["status"] in ("pending", "running")]
            ids = list(self._finished)
            if 0 <= max_finished < len(ids):
                ids = ids[len(ids) - max_finished:]
            return active + [_copy_job(self._jobs[jid]) for jid in ids]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            return _copy_job(rec) if rec is not None else None

    def start_job_now(self, job_id: str) -> bool:
        with self._lock:
            entry = self._active.get(job_id)
            if entry is None or entry["record"]["status"] != "pending" or entry["stopped"]:
                return False
            entry["run_now"] = True
            wake = entry.get("wake")
        if wake is not None:
            wake.set()
        return True

    def _stop_entries(self, entries: list[dict[str, Any]], *, grace_seconds: float, notify: bool = False) -> None:
        for entry in entries:
            if (wake := entry.get("wake")) is not None:
                wake.set()
            if notify and self._on_stop is not None:
                self._on_stop(entry["record"]["action"])
        for entry in entries:
            if entry["proc"] is not None and entry["pid"] is not None:
                self._terminate_process_group(entry["proc"], entry["pid"], grace_seconds=grace_seconds)

    def stop_job(self, job_id: str, *, grace_seconds: float = 2.5) -> bool:
        with self._lock:
            entry = self._active.get(job_id)
            if entry is None:
                return False
            entry["stopped"] = True
            snap = dict(entry)
        self._stop_entries([snap], grace_seconds=grace_seconds, notify=True)
        return True

    def stop_all(self, *, grace_seconds: float = 1.5) -> None:
        with self._lock:
            entries = list(self._active.values())
            for entry in entries:
                entry["stopped"] = True
            snaps = [dict(e) for e in entries]
        self._stop_entries(snaps, grace_seconds=grace_seconds)

    def _build_env(self, env_overrides: Mapping[str, str | None] | None) -> dict[str, str]:
        env = dict(os.environ)
        if raw_pp := env.get("PYTHONPATH"):
            env["PYTHONPATH"] = os.pathsep.join(str(Path(p).resolve()) if p else p for p in raw_pp.split(os.pathsep))
        merged = {**self._env_defaults, **(env_overrides or {})}
        for key, val in merged.items():
            if val is not None and str(val).strip():
                env[key] = str(val).strip()
            else:
                env.pop(key, None)
        return env

    def start(
        self, action: str, params: dict[str, Any], *, wait_seconds: float = 0, agent: bool = False,
        turn_id: str | None = None, countdown_seconds: float = 0.0,
    ) -> dict[str, Any]:
        started, finished = Future(), Future()
        cd = max(0.0, float(countdown_seconds or 0.0))

        def worker() -> None:
            try:
                finished.set_result(self.run(
                    action, params, _started=started, turn_id=turn_id,
                    agent=agent and wait_seconds > 0 and cd <= 0, countdown_seconds=cd,
                ))
            except BaseException as exc:
                (finished if started.done() else started).set_exception(exc)

        thread = threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True)
        thread.start()
        entry = started.result()
        with self._lock:
            job_id, status = entry["record"]["id"], entry["record"]["status"]
        if status == "pending":
            return {"ok": True, "job_id": job_id, "status": "pending"}
        if wait_seconds:
            thread.join(timeout=wait_seconds)
            # Once handed off, errors must remain visible: there is no tool caller to correct them.
            with self._lock:
                entry["agent"] = False
                corrected = entry["record"]["status"] == "invalid_argument"
            if corrected or finished.done():
                return finished.result()
        return {"ok": True, "job_id": job_id}

    def run(
        self, action: str, params: dict[str, Any] | None = None, *,
        env_overrides: Mapping[str, str | None] | None = None, agent: bool = False,
        turn_id: str | None = None, countdown_seconds: float = 0.0, _started: Future | None = None,
    ) -> dict[str, Any]:
        clean = self._validate_name(action)
        if params is not None and not isinstance(params, dict):
            raise ValueError("params must be a JSON object")
        raw_params = {} if params is None else dict(params)
        cd = max(0.0, float(countdown_seconds or 0.0))

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        group_table = str(raw_params.get("output_table") or "faces") if clean == "detect_faces" else None
        with self.group_writer(group_table), trace_span("marquis.action", action=clean, job_id=job_id) as span:
            env = inject_trace_env(self._build_env(env_overrides))
            credentials = secrets.load()
            env.update(credentials)
            redact = secrets.redactor(credentials.values())
            clean_params, layer = actions.normalize_starter(clean, raw_params)
            if self.store is None:
                layer = None
            if layer and "spec" in layer:
                layer["spec"] = redact(layer["spec"])
            details = redact(_job_details(clean, clean_params, layer if layer and layer["source_table"] else None))
            files = clean_params.get("files")
            if files is not None:
                files = redact([f for f in files if isinstance(f, str) and f.strip()]) if isinstance(files, list) else []
            now = time.time()
            record: dict[str, Any] = {
                **details, "turn_id": turn_id, "files": files, "id": job_id, "job_id": job_id,
                "action": clean, "status": "pending" if cd > 0 else "running",
                "phase": None, "done": 0, "total": 0, "label": None, "progress": None,
                "error": None, "started_at": now, "finished_at": None,
            }
            entry: dict[str, Any] | None = None
            if cd > 0:
                record.update(params=redact(secrets_safe_args(clean_params)), countdown_seconds=cd, run_at=now + cd)
                wake = threading.Event()
                entry = {"proc": None, "pid": None, "stopped": False, "run_now": False, "wake": wake, "record": record, "agent": agent}
                with self._lock:
                    self._jobs[job_id], self._active[job_id] = record, entry
                    pending_snap = _copy_job(record)
                self.events.publish("job_updated", pending_snap)
                if _started is not None:
                    _started.set_result(entry)
                wake.wait(timeout=cd)
                with self._lock:
                    cancelled = bool(entry["stopped"])
                    record.pop("params", None)
                    record["run_at"] = None
                    if cancelled:
                        self._active.pop(job_id, None)
                    else:
                        record.update(status="running", started_at=time.time())
                if cancelled:
                    span.set_attribute("status", "stopped")
                    self.events.publish("job_updated", self._finish(record, "stopped", "Cancelled", None))
                    raise ActionStoppedError("Cancelled", job_id=job_id, action=clean)

            head_rev_before = self._head_revision()
            log = self.project_dir / "logs" / f"{job_id}.stderr"
            output, output_lock = None, threading.Lock()
            try:
                log.parent.mkdir(exist_ok=True)
                output = log.open("x", encoding="utf8")
                proc = subprocess.Popen(
                    [sys.executable, "-P", "-m", "marquis._action_runner", str(self.project_dir), clean],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    errors="replace", text=True, bufsize=1, cwd=str(self.project_dir), env=env, start_new_session=True,
                )
            except BaseException as exc:
                if output is not None:
                    output.close()
                    log.unlink(missing_ok=True)
                if entry is not None:
                    with self._lock:
                        self._active.pop(job_id, None)
                    self.events.publish("job_updated", self._finish(record, "error", redact(str(exc)), None))
                raise

            reader = threading.Thread(target=_drain_stderr, args=(proc.stderr, output, output_lock, redact), daemon=True)
            reader.start()
            with self._lock:
                if entry is None:
                    entry = {"proc": proc, "pid": proc.pid, "stopped": False, "record": record, "agent": agent}
                    self._jobs[job_id], self._active[job_id] = record, entry
                else:
                    entry.update(proc=proc, pid=proc.pid)
                already_stopped = bool(entry["stopped"])
                start_snap = _copy_job(record)
            envelope, saw_committed = None, False
            try:
                if already_stopped:
                    self._terminate_process_group(proc, proc.pid, grace_seconds=1.0)
                else:
                    if layer:
                        self.store.register_columns(job_id, layer)
                        self.events.publish("data_changed", {"action": clean, "job_id": job_id})
                    self.events.publish("job_updated", start_snap)
                    if cd <= 0 and _started is not None:
                        _started.set_result(entry)
                    if proc.stdin is not None:
                        with contextlib.suppress(BrokenPipeError, OSError):
                            proc.stdin.write(json_dumps(clean_params))
                            proc.stdin.close()
                    envelope, saw_committed = self._read_stdout(proc.stdout, job_id, clean, layer, record, redact, bool(credentials))
                proc.wait()
            except Exception as exc:
                if layer:
                    self.store.finish_columns(job_id, "error", saw_committed)
                    self.events.publish("data_changed", {"job_id": job_id, "action": clean})
                self.events.publish("job_updated", self._finish(record, "error", redact(str(exc)), None))
                raise
            finally:
                with self._lock:
                    self._active.pop(job_id, None)
                if proc.poll() is None:
                    self._terminate_process_group(proc, proc.pid, grace_seconds=1.0)
                reader.join(timeout=0.2)
                with output_lock:
                    output.close()
                for stream in (proc.stdin, proc.stdout):
                    if stream is not None:
                        with contextlib.suppress(Exception):
                            stream.close()

            return self._finalize(
                proc, log, entry, record, envelope, saw_committed, layer,
                job_id, clean, clean_params, turn_id, agent, head_rev_before, redact, span,
            )

    def _read_stdout(self, stdout, job_id: str, clean: str, layer: dict[str, Any] | None,
                     record: dict[str, Any], redact: Callable[[Any], Any], has_creds: bool) -> tuple[Any, bool]:
        envelope, saw_committed = None, False
        if stdout is None:
            return envelope, saw_committed
        for raw_line in stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            msg_type = msg.get("type")
            if msg_type == "progress" and isinstance(msg.get("data"), dict):
                data = redact(msg["data"])
                if layer and self._update_layer(job_id, layer, data):
                    self.events.publish("data_changed", {"action": clean, "job_id": job_id})
                committed = bool(data.get("committed"))
                saw_committed = saw_committed or committed
                with self._lock:
                    record["progress"] = dict(data)
                    for k in ("phase", "done", "total", "label"):
                        if k in data:
                            record[k] = data[k]
                    prog_snap = _copy_job(record)
                self.events.publish("job_updated", prog_snap)
                if committed:
                    self.events.publish("data_changed", {"action": clean, "job_id": job_id, "partial": True})
            elif msg_type == "result" or "ok" in msg:
                envelope = redact(msg) if has_creds else msg
        return envelope, saw_committed

    def _table_meta(self, table_name: str) -> dict[str, Any] | None:
        if self._ops is None or not table_name:
            return None
        try:
            tables = self._ops.list_tables()
            meta = tables.get(table_name) if isinstance(tables, Mapping) else None
            return dict(meta) if isinstance(meta, Mapping) else None
        except Exception:
            return None

    def _derive_job_preview_specs(
        self, action: str, table: str, meta: Mapping[str, Any], result: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        bindings = meta.get("bindings") if isinstance(meta.get("bindings"), Mapping) else {}
        binding_kinds = {
            b.get("kind") for b in bindings.values() if isinstance(b, Mapping) and isinstance(b.get("kind"), str)
        }
        has_geo = "geo" in binding_kinds
        has_box = "box" in binding_kinds
        has_time = "time" in binding_kinds
        open_view = str(result.get("open_view") or "").strip()

        if action == "geocode":
            specs = [{"kind": "table", "table": table, "as": "table"}]
            if has_geo:
                specs.append({"kind": "table", "table": table, "as": "map"})
            return specs
        if has_geo and open_view == "map":
            return [{"kind": "table", "table": table, "as": "map"}]
        if action == "detect_faces" or has_box:
            return [{"kind": "table", "table": table, "as": "gallery"}]
        if action in ("transcribe", "sample_frames") and has_time:
            return [{"kind": "table", "table": table, "as": "clips"}]
        return [{"kind": "table", "table": table, "as": "table"}]

    def _emit_job_previews(
        self, turn_id: str | None, action: str, job_id: str, result: Any, final_snap: Mapping[str, Any],
    ) -> None:
        if not isinstance(turn_id, str) or not turn_id.strip() or self.store is None or not isinstance(result, Mapping):
            return
        try:
            raw_table = result.get("open_table") or result.get("table") or result.get("output")
            if not isinstance(raw_table, str) or not raw_table.strip():
                return
            table = raw_table.strip()
            meta = self._table_meta(table)
            if meta is None:
                return
            specs = self._derive_job_preview_specs(action, table, meta, result)
            caption = str(final_snap.get("message") or final_snap.get("title") or "").strip()
            for spec in specs:
                payload = {"pane": spec, "caption": caption, "source_tool": f"action:{action}", "job_id": job_id}
                ev = self.store.append_preview_if_new(turn_id, payload)
                if ev is not None:
                    self.events.publish("turn_event", ev)
        except Exception:
            return

    def _finalize(
        self, proc, log: Path, entry: dict[str, Any], record: dict[str, Any], envelope: Any,
        saw_committed: bool, layer: dict[str, Any] | None, job_id: str, clean: str,
        clean_params: dict[str, Any], turn_id: str | None, agent: bool,
        head_rev_before: int | None, redact: Callable[[Any], Any], span: Any,
    ) -> dict[str, Any]:
        stderr_text = ""
        if not proc.returncode or not log.stat().st_size:
            log.unlink(missing_ok=True)
        else:
            with log.open("rb") as fh:
                fh.seek(max(0, log.stat().st_size - 65536))
                stderr_text = fh.read(65536).decode("utf-8", "replace").strip()
        is_dict = isinstance(envelope, dict)
        was_stopped = bool(entry["stopped"] or (is_dict and envelope.get("cancelled") is True))
        laceleaf_code = envelope.get("code") if (is_dict and envelope.get("laceleaf_error")) else None
        result = envelope.get("result") if is_dict else None
        if was_stopped:
            status, error = "stopped", "Stopped"
        elif proc.returncode != 0 or not is_dict or envelope.get("ok") is not True:
            msg = envelope.get("error") if is_dict else None
            status, error = "error", str(msg or stderr_text or f"action {clean!r} exited with code {proc.returncode}")
        elif isinstance(result, dict) and isinstance(result.get("missing_secret"), dict):
            status, error = "needs_input", None
            with self._lock:
                record["missing_secret"] = result["missing_secret"]
            if turn_id and self.store:
                req = dict(result["missing_secret"], action=clean, job_id=job_id,
                           params=redact(secrets_safe_args(clean_params)))
                self.events.publish("turn_event", self.store.append_event(turn_id, "secret_request", req))
        else:
            status, error = "done", None
        if layer:
            if isinstance(result, dict):
                self._update_layer(job_id, layer, result)
            self.store.finish_columns(job_id, status, status == "done" or saw_committed)
        changed = status != "done" and head_rev_before is not None and self._head_revision() != head_rev_before
        if status == "error" and laceleaf_code == "invalid_argument" and agent and record["progress"] is None and not changed:
            with self._lock:
                correction = entry["agent"]
                if correction:
                    record.update(status="invalid_argument", finished_at=time.time())
                    self._jobs.pop(job_id)
            if correction:
                if layer:
                    self.events.publish("data_changed", {"job_id": job_id, "action": clean})
                self.events.publish("job_updated", _copy_job(record))
                span.set_attribute("status", "invalid_argument")
                raise LaceleafError("invalid_argument", error)
        span.set_attribute("status", status)
        final_snap = self._finish(record, status, error, result)
        data_ev: dict[str, Any] = {"action": clean, "job_id": job_id}
        if status == "done":
            if final_snap.get("table"):
                data_ev["table"] = final_snap["table"]
            self.events.publish("data_changed", data_ev)
            self._emit_job_previews(turn_id, clean, job_id, result, final_snap)
        elif layer or saw_committed or changed:
            self.events.publish("data_changed", {**data_ev, status: True})
        self.events.publish("job_updated", final_snap)
        if was_stopped:
            raise ActionStoppedError("Stopped", job_id=job_id, action=clean)
        if error is not None:
            raise LaceleafError(str(laceleaf_code), error) if laceleaf_code else ActionFailedError(error, job_id=job_id, action=clean)
        return {"ok": True, "job_id": job_id, "action": clean, "result": result}

    async def run_async(self, action: str, params: dict[str, Any] | None = None, *,
                        env_overrides: Mapping[str, str | None] | None = None) -> dict[str, Any]:
        return await anyio.to_thread.run_sync(lambda: self.run(action, params, env_overrides=env_overrides))


__all__ = ["ActionFailedError", "ActionNotFoundError", "ActionStoppedError", "JobManager"]
