"""Marquis: malleable journalism workbench on Laceleaf."""
from __future__ import annotations

from marquis._action_runner import report_progress
from marquis.bucket_ops import BucketOps
from marquis.jobs import (
    ActionFailedError,
    ActionNotFoundError,
    ActionStoppedError,
    JobManager,
)
from marquis.server import ShellRuntime, ShellServer, create_app, serve_shell
from marquis.store import EventBus, Store

__version__ = "0.0.1a0"

__all__ = [
    "ActionFailedError",
    "ActionNotFoundError",
    "ActionStoppedError",
    "BucketOps",
    "EventBus",
    "JobManager",
    "ShellRuntime",
    "ShellServer",
    "Store",
    "__version__",
    "create_app",
    "report_progress",
    "serve_shell",
]
