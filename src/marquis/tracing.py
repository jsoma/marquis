"""Opt-in Logfire / OpenTelemetry tracing for Marquis."""
from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_enabled = False
_capture_content = False
_instrumented_pydantic_ai = False


class _NoopSpan:
    """Lightweight no-op span yielded when tracing is disabled."""

    def set_attribute(self, key: str, value: Any) -> None:
        del key, value

    def set_attributes(self, attributes: Mapping[str, Any]) -> None:
        del attributes


_NOOP_SPAN = _NoopSpan()


def _parse_env_file(path: Path | str) -> dict[str, str]:
    p = Path(path).expanduser()
    if not p.is_file():
        return {}
    out: dict[str, str] = {}
    for raw_line in p.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        k = key.strip()
        v = val.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'}:
            v = v[1:-1]
        if k and v:
            out[k] = v
    return out


def _cred_kind(value: str, *, from_api_key: bool = False) -> Literal["token", "api_key"]:
    if from_api_key or value.startswith("pylf_v2_"):
        return "api_key"
    return "token"


def resolve_logfire_credentials(
    token: str | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | str | None = None,
) -> tuple[str | None, Literal["token", "api_key"] | None]:
    """Resolve Logfire credential and kind (``token`` vs ``api_key``).

    Precedence: explicit ``token`` -> ``LOGFIRE_TOKEN`` -> ``LOGFIRE_API_KEY`` ->
    explicit ``env_file`` (or ``MARQUIS_LOGFIRE_ENV``). Never reads ``~/.config/logfire/.env`` implicitly.
    """
    if isinstance(token, str) and token.strip():
        clean = token.strip()
        return clean, _cred_kind(clean)
    source = os.environ if env is None else env
    if env_tok := (source.get("LOGFIRE_TOKEN") or "").strip():
        return env_tok, _cred_kind(env_tok)
    if env_key := (source.get("LOGFIRE_API_KEY") or "").strip():
        return env_key, _cred_kind(env_key, from_api_key=True)
    target_file = env_file if env_file is not None else (source.get("MARQUIS_LOGFIRE_ENV") or "").strip() or None
    if target_file is not None:
        file_env = _parse_env_file(target_file)
        if file_tok := (file_env.get("LOGFIRE_TOKEN") or "").strip():
            return file_tok, _cred_kind(file_tok)
        if file_key := (file_env.get("LOGFIRE_API_KEY") or "").strip():
            return file_key, _cred_kind(file_key, from_api_key=True)
    return None, None


def resolve_logfire_token(
    token: str | None = None,
    env: Mapping[str, str] | None = None,
    env_file: Path | str | None = None,
) -> str | None:
    """Resolve a Logfire write token or API key without silently reading default user files."""
    resolved, _ = resolve_logfire_credentials(token=token, env=env, env_file=env_file)
    return resolved


def resolve_capture_content(
    capture_content: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether prompt/tool content capture is enabled (opt-in, defaults to ``False``)."""
    if capture_content is not None:
        return bool(capture_content)
    source = os.environ if env is None else env
    raw = (source.get("MARQUIS_TRACE_CONTENT") or "").strip().lower()
    return raw in _TRUTHY


def _disable_pydantic_ai_instrumentation() -> None:
    global _instrumented_pydantic_ai
    if not _instrumented_pydantic_ai:
        return
    from pydantic_ai import Agent

    Agent.instrument_all(False)
    _instrumented_pydantic_ai = False


def configure_tracing(
    *,
    service_name: str = "marquis",
    token: str | None = None,
    env_file: Path | str | None = None,
    capture_content: bool | None = None,
    send_to_logfire: bool | Literal["if-token-present"] | None = None,
    console: Any = False,
    additional_span_processors: Sequence[Any] | None = None,
    instrument_pydantic_ai: bool = True,
) -> bool:
    """Configure opt-in Logfire tracing. Returns ``False`` as a strict no-op when unconfigured."""
    global _enabled, _capture_content, _instrumented_pydantic_ai

    resolved, kind = resolve_logfire_credentials(token=token, env_file=env_file)
    has_processors = bool(additional_span_processors)
    no_logfire = (os.environ.get("MARQUIS_NO_LOGFIRE") or "").strip().lower() in _TRUTHY
    if (no_logfire or not resolved) and not has_processors and send_to_logfire is not True:
        _enabled = False
        _capture_content = False
        _disable_pydantic_ai_instrumentation()
        return False

    import logfire

    content_enabled = resolve_capture_content(capture_content)
    effective_send: bool | Literal["if-token-present"] = (
        send_to_logfire if send_to_logfire is not None else bool(resolved)
    )
    kwargs: dict[str, Any] = {
        "service_name": service_name,
        "send_to_logfire": effective_send,
        "console": console,
        "inspect_arguments": False,
        "distributed_tracing": True,
    }
    if additional_span_processors is not None:
        kwargs["additional_span_processors"] = list(additional_span_processors)
    if resolved:
        if kind == "api_key":
            kwargs["api_key"] = resolved
            if os.environ.get("LOGFIRE_TOKEN"):
                kwargs["token"] = resolved
        else:
            kwargs["token"] = resolved

    logfire.configure(**kwargs)
    if instrument_pydantic_ai:
        logfire.instrument_pydantic_ai(
            include_content=content_enabled,
            include_binary_content=content_enabled,
        )
        _instrumented_pydantic_ai = True
    else:
        _disable_pydantic_ai_instrumentation()

    _enabled = True
    _capture_content = content_enabled
    return True


def is_tracing_enabled() -> bool:
    """Return ``True`` when Logfire tracing has been configured and enabled."""
    return _enabled


def is_content_capture_enabled() -> bool:
    """Return ``True`` when tracing is enabled with opt-in prompt/tool content capture."""
    return _enabled and _capture_content


def flush_tracing() -> None:
    """Flush buffered spans when tracing is enabled."""
    if not _enabled:
        return
    import logfire

    with contextlib.suppress(Exception):
        logfire.force_flush()


@contextlib.contextmanager
def trace_span(name: str, *, capture_errors: bool = True, **attrs: Any) -> Iterator[Any]:
    """Open a Logfire span when tracing is enabled, or yield a lightweight no-op span.

    When opt-in content capture is off, exceptions still propagate to the caller and mark
    the span as errored (``error.type`` + error level), but exception messages and
    stacktraces are omitted from exported span events so user/source inputs do not leak.
    """
    if not _enabled:
        yield _NOOP_SPAN
        return
    import logfire

    if _capture_content and capture_errors:
        with logfire.span(name, **attrs) as span:
            yield span
        return

    caught: BaseException | None = None
    with logfire.span(name, **attrs) as span:
        try:
            yield span
        except BaseException as exc:
            span.set_attribute("error.type", type(exc).__name__)
            if hasattr(span, "set_level"):
                span.set_level("error")
            caught = exc
    if caught is not None:
        raise caught


def capture_trace_carrier() -> dict[str, str]:
    """Capture W3C trace context propagation headers for the active span."""
    if not _enabled:
        return {}
    import logfire

    carrier = logfire.get_context()
    return {str(k): str(v) for k, v in carrier.items() if v}


@contextlib.contextmanager
def attach_trace_carrier(carrier: Mapping[str, str] | None) -> Iterator[None]:
    """Attach a propagated W3C trace context carrier to the current execution context."""
    if not _enabled or not carrier:
        yield
        return
    clean = {str(k).lower(): str(v) for k, v in carrier.items() if v}
    if not clean:
        yield
        return
    import logfire

    with logfire.attach_context(clean):
        yield


def inject_trace_env(env: dict[str, str]) -> dict[str, str]:
    """Inject active W3C trace context into subprocess environment variables."""
    carrier = capture_trace_carrier()
    if tp := carrier.get("traceparent"):
        env["MARQUIS_TRACEPARENT"] = tp
        env["TRACEPARENT"] = tp
    if ts := carrier.get("tracestate"):
        env["MARQUIS_TRACESTATE"] = ts
        env["TRACESTATE"] = ts
    return env


@contextlib.contextmanager
def attach_trace_from_env(env: Mapping[str, str] | None = None) -> Iterator[None]:
    """Attach W3C trace context from ``MARQUIS_TRACEPARENT`` / ``TRACEPARENT`` env vars."""
    source = os.environ if env is None else env
    carrier: dict[str, str] = {}
    if tp := (source.get("MARQUIS_TRACEPARENT") or source.get("TRACEPARENT") or "").strip():
        carrier["traceparent"] = tp
    if ts := (source.get("MARQUIS_TRACESTATE") or source.get("TRACESTATE") or "").strip():
        carrier["tracestate"] = ts
    with attach_trace_carrier(carrier):
        yield


__all__ = [
    "attach_trace_carrier",
    "attach_trace_from_env",
    "capture_trace_carrier",
    "configure_tracing",
    "flush_tracing",
    "inject_trace_env",
    "is_content_capture_enabled",
    "is_tracing_enabled",
    "resolve_capture_content",
    "resolve_logfire_credentials",
    "resolve_logfire_token",
    "trace_span",
]
