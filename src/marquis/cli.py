"""CLI entrypoint for the Marquis workbench server."""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from marquis.server import ShellRuntime, ShellServer
from marquis.tracing import configure_tracing, flush_tracing, resolve_logfire_credentials

DEFAULT_LOGFIRE_ENV = Path("~/.config/logfire/.env")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m marquis.cli", description="Run the Marquis workbench server on Laceleaf.")
    p.add_argument("--project", type=Path, default=Path("./marquis-project"), help="Project directory (default: ./marquis-project).")
    p.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1).")
    p.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765).")
    p.add_argument("--model", default=None, help="Built-in agent model spec.")
    p.add_argument("--extract-model", default=None, help="LiteLLM model for structured extraction (defaults to --model).")
    p.add_argument("--ocr-model", default=None, help="LiteLLM vision model for OCR (defaults to --model).")
    p.add_argument("--transcribe-model", default=None, help="Optional LiteLLM model for audio/video transcription (defaults to local faster-whisper).")
    p.add_argument("--load-sample", nargs="?", const="", default=None, help="Optional sample file or directory to upload.")
    p.add_argument(
        "--logfire-env",
        type=Path,
        default=None,
        help="Optional .env file with LOGFIRE_TOKEN or LOGFIRE_API_KEY (defaults to ~/.config/logfire/.env when present).",
    )
    p.add_argument("--no-logfire", action="store_true", default=False, help="Disable Logfire tracing for this server process.")
    p.add_argument(
        "--trace-content",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Include prompts and tool results in CLI Logfire traces (default: enabled during dev unless --no-trace-content).",
    )
    return p


def _load_sample(runtime: ShellRuntime, spec: str) -> None:
    if spec:
        target = Path(spec)
        if target.exists():
            runtime.upload_files([target])
        return
    if "files" in runtime.bucket.names() and runtime.bucket["files"].count() > 0:
        return
    sample_dir = runtime.project_dir / "sample_corpus"
    if sample_dir.is_dir():
        runtime.upload_files([sample_dir])


def _resolve_cli_tracing(args: argparse.Namespace) -> tuple[bool, Path | None, bool]:
    disabled = bool(args.no_logfire) or os.environ.get("MARQUIS_NO_LOGFIRE", "").strip().lower() in _TRUTHY
    if disabled:
        return False, None, False
    env_file = args.logfire_env
    if env_file is None and not (
        os.environ.get("LOGFIRE_TOKEN")
        or os.environ.get("LOGFIRE_API_KEY")
        or os.environ.get("MARQUIS_LOGFIRE_ENV")
    ):
        default_path = DEFAULT_LOGFIRE_ENV.expanduser()
        if default_path.is_file():
            env_file = default_path
    if args.trace_content is not None:
        capture_content = bool(args.trace_content)
    else:
        raw_content = os.environ.get("MARQUIS_TRACE_CONTENT", "").strip().lower()
        capture_content = False if raw_content in _FALSY else True
    return True, env_file, capture_content


def _action_model(model: str | None) -> str | None:
    """Translate a built-in agent model spec to a LiteLLM model name."""
    model = (model or "").strip()
    if not model or model == "test":
        return None
    if ":" not in model:
        return model
    provider, name = model.split(":", 1)
    if not provider or not name.strip():
        return None
    provider = {
        "google": "gemini",
        "google-gla": "gemini",
        "google-vertex": "vertex_ai",
        "openai-chat": "openai",
        "openai-responses": "openai",
    }.get(provider, provider)
    return f"{provider}/{name}"


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    tracing_allowed, effective_env_file, capture_content = _resolve_cli_tracing(args)
    if tracing_allowed:
        if effective_env_file is not None and not (os.environ.get("LOGFIRE_TOKEN") or os.environ.get("LOGFIRE_API_KEY")):
            loaded_token, loaded_kind = resolve_logfire_credentials(env={}, env_file=effective_env_file)
            if loaded_token:
                os.environ["LOGFIRE_API_KEY" if loaded_kind == "api_key" else "LOGFIRE_TOKEN"] = loaded_token
        if os.environ.get("LOGFIRE_TOKEN") or os.environ.get("LOGFIRE_API_KEY") or os.environ.get("MARQUIS_LOGFIRE_ENV") or effective_env_file is not None:
            os.environ["MARQUIS_TRACE_CONTENT"] = "1" if capture_content else "0"
        configure_tracing(
            env_file=effective_env_file,
            capture_content=capture_content,
        )
    else:
        os.environ["MARQUIS_NO_LOGFIRE"] = "1"
    default_model = _action_model(args.model)
    stop = threading.Event()
    prev_int = signal.signal(signal.SIGINT, lambda *_: stop.set())
    prev_term = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        with ShellRuntime(
            args.project,
            extract_model=args.extract_model or os.getenv("MARQUIS_EXTRACT_MODEL") or default_model,
            ocr_model=args.ocr_model or os.getenv("MARQUIS_OCR_MODEL") or default_model,
            transcribe_model=args.transcribe_model,
            agent_model=args.model,
        ) as runtime:
            if args.load_sample is not None:
                _load_sample(runtime, args.load_sample)
            if args.model:
                from marquis import agent

                runtime.agent_handler = agent.make_agent_handler(runtime, model=args.model)
            with ShellServer(runtime, host=args.host, port=args.port) as server:
                mode = f"agent={args.model}" if args.model else "external-agent"
                print(f"Marquis listening at {server.url} [{mode}]", flush=True)
                stop.wait()
    except KeyboardInterrupt:
        pass
    finally:
        flush_tracing()
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
    return 0


if __name__ == "__main__":
    sys.exit(main())
