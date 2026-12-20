"""Shared operations for one project bucket."""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import laceleaf

from .attachments import Attachments
from .ingest import (
    Ingest,
    allocate_table_name,
    has_text_pages,
    is_tabular_path,
    normalize_key_arg,
    sanitize_filename,
    unique_filename,
)
from .query import (
    Query,
    check_ident,
    is_reserved_table_name,
    json_default,
    json_dumps,
    normalized_address,
    quote_ident,
    review_key,
    review_source,
    table_role,
    to_jsonable,
    whole_rows,
)


class BucketOps(Query, Ingest, Attachments):
    """Thread-safe Laceleaf bucket operations for server routes and agent tools."""

    def __init__(
        self,
        bucket: laceleaf.Bucket,
        lock: threading.RLock | None = None,
        *,
        derived_layers: Callable[[str | None], Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        self.bucket = bucket
        self.lock = lock or threading.RLock()
        self.derived_layers = derived_layers
        self._stats_cache: OrderedDict[tuple[int, str], dict[str, Any]] = OrderedDict()


__all__ = [
    "BucketOps",
    "allocate_table_name",
    "check_ident",
    "has_text_pages",
    "is_reserved_table_name",
    "is_tabular_path",
    "json_default",
    "json_dumps",
    "normalize_key_arg",
    "normalized_address",
    "quote_ident",
    "review_key",
    "review_source",
    "sanitize_filename",
    "table_role",
    "to_jsonable",
    "unique_filename",
    "whole_rows",
]
