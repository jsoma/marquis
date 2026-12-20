"""Stage multipart requests before importing their files."""
from __future__ import annotations

import contextlib
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import anyio
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from .bucket_ops import normalize_key_arg, unique_filename

_CHUNK = 65536


def parse_multipart_key(raw_values: Sequence[Any]) -> str | list[str] | None:
    items = [str(v).strip() for v in raw_values if isinstance(v, str) and v.strip()]
    if not items:
        return None
    if len(items) == 1 and items[0][:1] in {"[", '"'}:
        try:
            parsed = json.loads(items[0])
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid key JSON: {exc}") from None
        return normalize_key_arg(parsed)
    return normalize_key_arg(items if len(items) > 1 else items[0])


def _copy_fileobj_to_path(src: Any, dest: Path) -> None:
    with dest.open("wb") as fh:
        shutil.copyfileobj(src, fh, _CHUNK)


@contextlib.asynccontextmanager
async def stage_multipart_uploads(
    request: Request,
) -> AsyncIterator[tuple[list[Path], dict[str, list[str]]]]:
    """Stream unbounded multipart uploads into a temporary directory cleaned up on exit."""
    if "multipart/form-data" not in (request.headers.get("content-type") or "").lower():
        raise ValueError("request requires multipart/form-data")
    tmp_dir = Path(await anyio.to_thread.run_sync(lambda: tempfile.mkdtemp(prefix="marquis-upload-")))
    staged: list[Path] = []
    fields: dict[str, list[str]] = {}
    used_names: dict[str, int] = {}

    async def stream():
        async for chunk in request.stream():
            yield chunk
            # Starlette has flushed and rewound all complete parts before requesting
            # the next chunk. Close each spool here instead of retaining the whole form.
            for key, value in parser.items:
                if isinstance(value, str):
                    fields.setdefault(key, []).append(value)
                    continue
                try:
                    if key in {"files", "file"}:
                        dest = tmp_dir / unique_filename(value.filename, used_names)
                        await anyio.to_thread.run_sync(_copy_fileobj_to_path, value.file, dest)
                        staged.append(dest)
                finally:
                    await value.close()
            parser.items.clear()

    try:
        parser = MultiPartParser(request.headers, stream(), max_files=float("inf"), max_fields=float("inf"))
        try:
            await parser.parse()
        except MultiPartException as exc:
            raise ValueError(exc.message) from exc
        if not staged:
            raise ValueError("no files uploaded")
        yield staged, fields
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(shutil.rmtree, tmp_dir, True)
