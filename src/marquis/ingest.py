"""Uploads and table writes."""
from __future__ import annotations

import itertools
import mimetypes
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .query import check_ident, is_reserved_table_name

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_TABULAR_SUFFIXES = (".jsonl.gz", ".csv", ".parquet", ".jsonl")


def has_text_pages(path: Path | str) -> bool:
    """True for files whose pages can carry a text layer: PDFs and images."""
    mime = mimetypes.guess_type(str(path))[0] or ""
    return mime == "application/pdf" or mime.startswith("image/")


def is_tabular_path(path: Path | str) -> bool:
    name = Path(path).name.lower()
    return any(name.endswith(ext) for ext in _TABULAR_SUFFIXES)


def allocate_table_name(filename: str, existing: set[str]) -> str:
    """Derive a safe, non-reserved, non-colliding SQL table name from a tabular filename."""
    lower = filename.lower()
    stem = filename[:-9] if lower.endswith(".jsonl.gz") else Path(filename).stem
    base = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_").lower()
    if not base or base[0].isdigit():
        base = f"t_{base}" if base else "t_table"
    if is_reserved_table_name(base):
        base = f"table_{base}"
    for idx in itertools.count(1):
        cand = base if idx == 1 else f"{base}_{idx}"
        if cand not in existing and not is_reserved_table_name(cand):
            return cand
    raise RuntimeError("failed to allocate table name")


def sanitize_filename(raw: str | None) -> str:
    """Sanitize an uploaded filename while preserving valid Unicode characters."""
    text = (raw or "").replace("\\", "/")
    if not text.strip() or text.rstrip().endswith("/"):
        raise ValueError(f"invalid filename: {raw!r}")
    clean = _CTRL_CHARS_RE.sub("", text.rsplit("/", 1)[-1]).strip().lstrip(".").strip()
    if not clean or clean in {".", ".."} or "/" in clean or "\\" in clean:
        raise ValueError(f"invalid filename: {raw!r}")
    return clean


def unique_filename(filename: str, used: dict[str, int]) -> str:
    filename = sanitize_filename(filename)
    if filename.lower().endswith(".jsonl.gz"):
        stem, suffix = filename[:-9], filename[-9:]
    else:
        stem, suffix = Path(filename).stem, Path(filename).suffix
    for idx in itertools.count(used.get(filename, 1)):
        cand_name = filename if idx == 1 else f"{stem}_{idx}{suffix}"
        if cand_name in used:
            continue
        used[filename] = idx + 1
        used.setdefault(cand_name, 2)
        return cand_name
    raise OSError("failed to allocate staged upload path")


def normalize_key_arg(key: str | Sequence[str] | None) -> str | list[str] | None:
    if key is None:
        return None
    if isinstance(key, str):
        clean = key.strip()
        return clean or None
    if isinstance(key, Sequence) and not isinstance(key, (bytes, bytearray)):
        if not key:
            return None
        cols: list[str] = []
        for item in key:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("key columns must be non-empty strings")
            cols.append(item.strip())
        return cols
    raise ValueError("key must be a column name or list of column names")


class Ingest:
    def upload_files(
        self,
        staged_paths: Iterable[Path | str] | Mapping[str, Path | str],
    ) -> dict[str, Any]:
        """Store staged documents/media in `files` and tabular files as keyless tables. Reading text is a separate job."""
        tabular_items: list[tuple[str, Path]] = []
        doc_mapping: dict[str, Path] = {}
        filenames: list[str] = []

        def paths():
            if isinstance(staged_paths, Mapping):
                for logical, raw_path in staged_paths.items():
                    yield str(logical), Path(raw_path)
            else:
                for item in staged_paths:
                    path = Path(item)
                    if path.is_dir():
                        for child in sorted(path.rglob("*")):
                            yield child.name, child
                    else:
                        yield path.name, path

        used: dict[str, int] = {}
        for logical, path in paths():
            if not path.is_file():
                continue
            fname = unique_filename(logical, used)
            filenames.append(fname)
            if is_tabular_path(fname) or is_tabular_path(path):
                tabular_items.append((fname, path))
            else:
                doc_mapping[fname] = path

        tables_added: list[str] = []
        with self.lock:
            existing_names = set(self.bucket.names())
            for fname, p in tabular_items:
                tname = allocate_table_name(fname, existing_names)
                self.bucket.add_table(tname, p)
                existing_names.add(tname)
                tables_added.append(tname)

        documents = iter(doc_mapping.items())
        while group := dict(itertools.islice(documents, 1000)):
            with self.lock:
                self.bucket.add_files("files", group, copy=True)
                if not self.bucket["files"].bindings:
                    self.bucket.set_bindings("files", {
                        "media": dict(kind="media", ref="unit_ref", type_column="kind"),
                        "text": dict(kind="text", column="file"),
                    })

        with self.lock:
            files_count = int(self.bucket["files"].count()) if "files" in self.bucket.names() else 0

        return {
            "ok": True,
            "uploaded": len(filenames),
            "filenames": filenames,
            "files_count": files_count,
            "tables_added": tables_added,
            "documents": sum(1 for name in doc_mapping if has_text_pages(name)),
            "open_table": tables_added[0] if (tables_added and not doc_mapping) else None,
        }

    def import_table_file(
        self,
        table_name: str,
        path: Path | str,
        *,
        key: str | Sequence[str] | None = None,
        mode: str = "append",
    ) -> dict[str, Any]:
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"import file not found: {path!r}")
        if not is_tabular_path(p):
            raise ValueError(f"unsupported tabular file: {p.name!r}; expected .csv, .parquet, .jsonl, or .jsonl.gz")
        return self._write_table(table_name, p, key, mode)

    def upsert_table(self, table_name, rows, *, key=None, mode="append"):
        if not isinstance(rows, list) or not rows:
            raise ValueError("rows must be a non-empty list of objects")
        return self._write_table(table_name, rows, key, mode)

    def _write_table(self, name, data, key, mode):
        name = check_ident(name, "table name")
        mode = str(mode or "append").strip().lower()
        if mode not in {"append", "replace"}:
            raise ValueError(f"invalid mode: {mode!r}. Expected 'append' or 'replace'")
        key = normalize_key_arg(key)
        importing = isinstance(data, Path)
        with self.lock:
            exists = name in self.bucket.names()
            if importing and not exists:
                raise KeyError(f"unknown table: {name!r}")
            partial = not importing and exists and bool(key or self.bucket[name].key_columns)
            rel = self.bucket.add_table(name, data, key=key, mode=mode, partial=partial)
            result = dict(ok=True, table=name, key_columns=list(rel.key_columns), rows=int(rel.count()))
            if not importing:
                return dict(result, count=len(data))
            summary = getattr(rel, "summary", None)
            for attr in ("added", "changed", "unchanged", "removed"):
                if (value := getattr(summary, attr, None)) is not None:
                    result[attr] = int(value)
            return dict(result, mode=mode)
