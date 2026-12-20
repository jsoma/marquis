"""Local action credentials. Values are literal single lines, never shell-expanded."""
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote, quote_plus

_lock = threading.Lock()


def _path() -> Path:
    return Path(os.environ.get("MARQUIS_SECRETS_FILE", "~/.config/marquis/secrets.env")).expanduser()


def _validate(name: str) -> None:
    if (not isinstance(name, str) or not re.fullmatch("[A-Z][A-Z0-9_]*", name)
            or name in {"PATH", "HOME", "SHELL", "TMPDIR", "VIRTUAL_ENV", "ENV", "BASH_ENV"}
            or name.startswith(("PYTHON", "LD_", "DYLD_", "MARQUIS_", "OTEL_", "LOGFIRE_"))):
        raise ValueError("Invalid or reserved credential name")


def load() -> dict[str, str]:
    try:
        lines = _path().read_text(encoding="utf8").split("\n")
    except FileNotFoundError:
        return {}
    values = {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        name, _, value = line.removeprefix("export ").partition("=")
        try:
            _validate(name)
        except ValueError:
            continue  # An unusable entry must not block the shell or other credentials.
        if value.strip() and "\x00" not in value:
            values[name] = value
    return values


def save(name: str, value: str) -> None:
    _validate(name)
    if not isinstance(value, str) or not value.strip() or re.search(r"[\r\n\x00]", value):
        raise ValueError("Expected a nonempty single-line credential")
    _update(name, value)


def delete(name: str) -> None:
    _validate(name)
    _update(name, None)


def _update(name: str, value: str | None) -> None:
    with _lock:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        values = load()
        if value is None:
            values.pop(name, None)
        else:
            values[name] = value
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False) as tmp:
            try:
                for key, val in values.items():
                    tmp.write(f"{key}={val}\n")
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def redactor(values):
    tokens = sorted({s for v in values for s in (v, quote(v, safe=""), quote_plus(v))}, key=len, reverse=True)

    def redact(text):
        if isinstance(text, dict):
            return {k: redact(v) for k, v in text.items()}
        if isinstance(text, list):
            return [redact(v) for v in text]
        if not isinstance(text, str):
            return text
        for token in tokens:
            text = text.replace(token, "[redacted]")
        return text

    return redact
