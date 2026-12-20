"""Isolated child subprocess runner for built-in actions."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import threading
import time
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import laceleaf
from laceleaf.errors import LaceleafError

from marquis.bucket_ops import json_dumps

_proto_lock = threading.Lock()
_proto_out: Any = None
_last_progress = 0.0
_pending_progress = None


def _write_protocol(proto_out: Any, payload: dict[str, Any]) -> None:
    proto_out.write(json_dumps(payload) + "\n")
    proto_out.flush()


def report_progress(data: Mapping[str, Any]) -> None:
    """Emit a live JSON progress update to the Marquis host if running inside an action subprocess."""
    if not isinstance(data, Mapping):
        raise TypeError("report_progress() expects a mapping")
    global _last_progress, _pending_progress
    payload = {"type": "progress", "data": dict(data)}
    with _proto_lock:
        out = _proto_out
        if out is None:
            return
        now = time.monotonic()
        if not data.get("committed") and now - _last_progress < 0.1:
            _pending_progress = payload
            return
        _pending_progress = None
        _last_progress = now
        _write_protocol(out, payload)


def _send_result(proto_out: Any, payload: dict[str, Any]) -> None:
    global _pending_progress
    with _proto_lock:
        if _pending_progress is not None:
            _write_protocol(proto_out, _pending_progress)
            _pending_progress = None
        _write_protocol(proto_out, {"type": "result", **payload})


def main(argv: list[str] | None = None) -> int:
    global _proto_out
    args = sys.argv[1:] if argv is None else argv

    # Isolate the JSON protocol channel on a duplicated stdout fd so any Python print()
    # or C-level write to fd 1 inside user action code goes to stderr instead.
    sys.stdout.flush()
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    proto_out = os.fdopen(proto_fd, "w", encoding="utf-8")

    with _proto_lock:
        _proto_out = proto_out

    stop_requested = False

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        if stop_requested:
            # Already unwinding/flushing committed units; let Laceleaf finish atomic commit.
            return
        stop_requested = True
        raise KeyboardInterrupt("action stopped")

    prev_sigterm = None
    with contextlib.suppress(ValueError, OSError):
        prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

    from marquis.tracing import (
        attach_trace_from_env,
        configure_tracing,
        flush_tracing,
        is_tracing_enabled,
        resolve_logfire_token,
        trace_span,
    )

    try:
        if not is_tracing_enabled() and resolve_logfire_token() is not None:
            configure_tracing(
                service_name="marquis-action",
                console=False,
                instrument_pydantic_ai=False,
            )
        if len(args) != 2:
            raise ValueError("usage: python -m marquis._action_runner <project_dir> <action_name>")

        project_dir = Path(args[0]).resolve()
        action_name = args[1]
        from marquis.actions import builtin
        run_fn = builtin(action_name).run

        raw_stdin = sys.stdin.read()
        if raw_stdin.strip():
            params = json.loads(raw_stdin)
            if not isinstance(params, dict):
                raise ValueError("action params must be a JSON object")
        else:
            params = {}

        bucket_path = project_dir / "bucket"
        with attach_trace_from_env(), trace_span("marquis.action.subprocess", action=action_name, capture_errors=False):
            with laceleaf.open(bucket_path, create=True, lock_timeout=30.0) as bucket:
                result = run_fn(bucket, params)

        _send_result(proto_out, {"ok": True, "result": result})
        return 0
    except KeyboardInterrupt:
        msg = "Stopped" if stop_requested else "Interrupted"
        with contextlib.suppress(Exception):
            _send_result(
                proto_out,
                {"ok": False, "cancelled": True, "code": "action_stopped", "error": msg},
            )
        return 130
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        if code == 0:
            _send_result(proto_out, {"ok": True, "result": None})
            return 0
        err = f"SystemExit({exc.code!r})"
        print(err, file=sys.stderr)
        _send_result(proto_out, {"ok": False, "error": err})
        return code
    except LaceleafError as exc:
        tb = traceback.format_exc()
        sys.stderr.write(tb)
        sys.stderr.flush()
        with contextlib.suppress(Exception):
            _send_result(
                proto_out,
                {"ok": False, "laceleaf_error": True, "code": exc.code, "error": exc.message},
            )
        return 1
    except BaseException as exc:
        tb = traceback.format_exc()
        sys.stderr.write(tb)
        sys.stderr.flush()
        err_msg = f"{type(exc).__name__}: {exc}"
        with contextlib.suppress(Exception):
            _send_result(proto_out, {"ok": False, "error": err_msg})
        return 1
    finally:
        flush_tracing()
        if prev_sigterm is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGTERM, prev_sigterm)
        with _proto_lock:
            _proto_out = None
            with contextlib.suppress(Exception):
                proto_out.close()


if __name__ == "__main__":
    from marquis._action_runner import main as _runner_main

    raise SystemExit(_runner_main())
