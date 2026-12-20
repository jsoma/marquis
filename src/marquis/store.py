"""SQLite turn/checkpoint/bookmark store and in-memory async EventBus."""
from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    spec_key TEXT UNIQUE NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS labels (
    source_table TEXT, group_id TEXT, label TEXT NOT NULL, PRIMARY KEY(source_table, group_id));
CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY, seq INTEGER UNIQUE NOT NULL, prompt TEXT NOT NULL,
    reply TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, error TEXT,
    created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_state (
    id INTEGER PRIMARY KEY CHECK(id=1), last_turn_seq INTEGER NOT NULL, messages_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS turn_events (
    turn_id TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL,
    payload_json TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(turn_id,seq));
CREATE TABLE IF NOT EXISTS derived_columns (
    source_table TEXT NOT NULL, layer_name TEXT NOT NULL, columns_json TEXT NOT NULL,
    mode TEXT NOT NULL, job_id TEXT PRIMARY KEY, status TEXT NOT NULL,
    cache_table TEXT, join_col TEXT, spec_json TEXT);
CREATE TABLE IF NOT EXISTS source_groups (
    item_kind TEXT, item_name TEXT, group_name TEXT, created_at REAL,
    PRIMARY KEY(item_kind, item_name, group_name));
"""

_EventItem = tuple[str, dict[str, Any]] | None
_Subscriber = tuple[asyncio.AbstractEventLoop, asyncio.Queue[_EventItem]]


def _encode_messages_json(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8")
    return val if isinstance(val, str) else json.dumps(val)


def _decode_layer(row):
    layer = dict(row)
    layer["columns"] = json.loads(layer.pop("columns_json"))
    if spec := json.loads(layer.pop("spec_json") or "null"):
        layer["spec"] = spec
    return layer


def overlay_columns(entries, native=()):
    """Resolve one source newest first. Running jobs may add placeholders but never mask saved data."""
    taken = {c.casefold() for c in native}
    visible = [[] for _ in entries]
    order = sorted(reversed(range(len(entries))), key=lambda i: entries[i].get("status") in {"running", "populating"})
    for i in order:
        entry = entries[i]
        cols = entry["columns"]
        spec = entry.get("spec") or {}
        params = spec.get("action_params", {})
        if spec.get("action") == "classify":
            primary = {params.get("field") or "category"}
        elif params.get("fields"):
            primary = set(params["fields"])
        else:
            primary = set(cols)
        # Explicitly requested fields (including a field literally called confidence)
        # are independent. Generated companions follow their own primary field.
        lost = primary.difference(cols) | {c for c in primary if c.casefold() in taken}
        companions = {c + suffix for c in lost for suffix in ("_reason", "_confidence")}
        if len(lost) == len(primary):
            companions.add("confidence")
        for col in cols:
            if col.casefold() in taken or (col in companions and col not in primary):
                continue
            visible[i].append(col)
            taken.add(col.casefold())
    return visible


def _decode_bookmark(row: sqlite3.Row) -> dict[str, Any]:
    bm = dict(row)
    bm["spec"] = json.loads(bm.pop("spec_json"))
    return bm


class Store:
    """SQLite store for visible turns, ordered model checkpoint, and bookmarks."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA_SQL)

    def bookmarks(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM bookmarks ORDER BY created_at ASC, id ASC").fetchall()
        return [_decode_bookmark(r) for r in rows]

    def save_bookmark(self, name: str, spec: dict[str, Any], spec_key: str | None = None) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Provide a bookmark name")
        if not isinstance(spec, dict):
            raise ValueError("Expected a bookmark spec object")
        if spec_key is not None and not isinstance(spec_key, str):
            raise ValueError("spec_key must be a string")
        spec_json = json.dumps(spec, sort_keys=True, separators=(",", ":"), allow_nan=False)
        clean_key = (spec_key or "").strip() or spec_json
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO bookmarks (id, name, spec_json, spec_key, created_at) VALUES (?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:12], name.strip(), spec_json, clean_key, time.time()),
            )
            row = self._db.execute("SELECT * FROM bookmarks WHERE spec_key = ?", (clean_key,)).fetchone()
        return _decode_bookmark(row)

    def delete_bookmark(self, bookmark_id: str) -> None:
        clean_id = bookmark_id.strip() if isinstance(bookmark_id, str) else ""
        with self._lock, self._db:
            if not clean_id or not self._db.execute("DELETE FROM bookmarks WHERE id = ?", (clean_id,)).rowcount:
                raise KeyError("Unknown bookmark")

    def labels(self):
        with self._lock:
            return [dict(row) for row in self._db.execute("SELECT * FROM labels")]

    def set_label(self, table, group, label):
        with self._lock, self._db:
            if label:
                self._db.execute("INSERT OR REPLACE INTO labels VALUES (?,?,?)", (table, group, label))
            else:
                self._db.execute("DELETE FROM labels WHERE source_table=? AND group_id=?", (table, group))

    def groups(self) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(
                "SELECT * FROM source_groups ORDER BY group_name,item_kind,item_name")]

    def edit_groups(self, items: list[dict], *, remove: bool = False) -> None:
        rows = []
        for item in items:
            if not isinstance(item, dict) or item.get("item_kind") not in ("file", "table"):
                raise ValueError("item_kind must be file or table")
            name, group = item.get("item_name"), item.get("group_name")
            if not all(isinstance(x, str) and x.strip() for x in (name, group)):
                raise ValueError("item_name and group_name required")
            rows.append((item["item_kind"], name, group.strip()))
        with self._lock, self._db:
            if remove:
                self._db.executemany("DELETE FROM source_groups WHERE item_kind=? AND item_name=? AND group_name=?", rows)
            else:
                self._db.executemany("INSERT OR IGNORE INTO source_groups VALUES (?,?,?,?)",
                                     ((*row, time.time()) for row in rows))

    def create_turn(self, prompt: str, *, attachments=None, question_id=None) -> dict[str, Any]:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        clean_prompt = prompt.strip()
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self._lock, self._db:
            if question_id:
                # One terminal question per turn. Use the turn id as the question id.
                question = self._db.execute(
                    "SELECT kind FROM turn_events WHERE turn_id=? AND kind IN ('user_question','user_answer') "
                    "ORDER BY seq DESC LIMIT 1", (question_id,),
                ).fetchone()
                if not question or question["kind"] != "user_question":
                    raise ValueError("Unknown or already answered question")
                self._append_event(question_id, "user_answer",
                                   {"question_id": question_id, "answer": clean_prompt})
            row = self._db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM turns").fetchone()
            seq = int(row[0]) if row is not None else 1
            self._db.execute(
                "INSERT INTO turns (id, seq, prompt, reply, status, error, created_at, updated_at) "
                "VALUES (?, ?, ?, '', 'pending', NULL, ?, ?)",
                (turn_id, seq, clean_prompt, now, now),
            )
            if attachments:
                self._append_event(turn_id, "attachments", {"attachments": attachments})
            row = self._db.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
            return self._with_events([row])[0]

    def complete_turn(
        self,
        turn_id: str,
        reply: str = "",
        messages_json: str | bytes | Any = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        clean_id = str(turn_id or "").strip()
        if not clean_id:
            raise ValueError("turn_id must be a non-empty string")
        clean_reply = "" if reply is None else str(reply)
        clean_error = None if error is None else str(error)
        status = "error" if clean_error is not None else "done"
        encoded_msgs = _encode_messages_json(messages_json)
        now = time.time()
        with self._lock, self._db:
            updated = self._db.execute(
                "UPDATE turns SET reply=?, status=?, error=?, updated_at=? WHERE id=? RETURNING *",
                (clean_reply, status, clean_error, now, clean_id),
            ).fetchone()
            if updated is None:
                raise KeyError(f"unknown turn_id: {clean_id!r}")
            if encoded_msgs is not None:
                self._db.execute(
                    "INSERT INTO agent_state (id, last_turn_seq, messages_json) VALUES (1, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "last_turn_seq = excluded.last_turn_seq, "
                    "messages_json = excluded.messages_json "
                    "WHERE excluded.last_turn_seq >= agent_state.last_turn_seq",
                    (updated["seq"], encoded_msgs),
                )
            return self._with_events([updated])[0]

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        clean_id = str(turn_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            row = self._db.execute("SELECT * FROM turns WHERE id = ?", (clean_id,)).fetchone()
            return self._with_events([row])[0] if row is not None else None

    def list_turns(self, limit: int = 200) -> list[dict[str, Any]]:
        lim = max(1, int(limit))
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM (SELECT * FROM turns ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC",
                (lim,),
            ).fetchall()
            return self._with_events(rows)

    def _with_events(self, rows):
        turns = {r["id"]: dict(r, turn_id=r["id"], events=[], previews=[]) for r in rows}
        if turns:
            placeholders = ",".join("?" for _ in turns)
            for event in self._db.execute(
                f"SELECT * FROM turn_events WHERE turn_id IN ({placeholders}) ORDER BY turn_id,seq",
                tuple(turns),
            ):
                item = dict(event)
                item["payload"] = json.loads(item.pop("payload_json"))
                turns[item["turn_id"]]["events"].append(item)
                if item["kind"] == "attachments":
                    turns[item["turn_id"]]["attachments"] = item["payload"]["attachments"]
                elif item["kind"] == "preview":
                    payload = item["payload"]
                    if isinstance(payload, dict) and isinstance(payload.get("pane"), dict):
                        turns[item["turn_id"]]["previews"].append(payload)
        return list(turns.values())

    def append_event(self, turn_id: str, kind: str, payload: dict) -> dict:
        with self._lock, self._db:
            return self._append_event(turn_id, kind, payload)

    def append_preview_if_new(self, turn_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(turn_id, str) or not turn_id.strip():
            return None
        clean_turn_id = turn_id.strip()
        if not isinstance(payload, dict) or not isinstance(payload.get("pane"), dict):
            return None
        target_key = json.dumps(payload["pane"], sort_keys=True, separators=(",", ":"))
        with self._lock, self._db:
            if self._db.execute("SELECT 1 FROM turns WHERE id = ?", (clean_turn_id,)).fetchone() is None:
                return None
            for (raw_payload,) in self._db.execute(
                "SELECT payload_json FROM turn_events WHERE turn_id = ? AND kind = 'preview'",
                (clean_turn_id,),
            ):
                try:
                    existing = json.loads(raw_payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(existing, dict) and isinstance(existing.get("pane"), dict):
                    if json.dumps(existing["pane"], sort_keys=True, separators=(",", ":")) == target_key:
                        return None
            return self._append_event(clean_turn_id, "preview", payload)

    def _append_event(self, turn_id, kind, payload):
        ts = time.time()
        seq = self._db.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM turn_events WHERE turn_id=?", (turn_id,)
        ).fetchone()[0]
        self._db.execute("INSERT INTO turn_events VALUES (?,?,?,?,?)",
                         (turn_id, seq, kind, json.dumps(payload), ts))
        return dict(turn_id=turn_id, seq=seq, kind=kind, payload=payload, ts=ts)

    def interrupt_pending_columns(self) -> None:
        """A new job manager cannot resume jobs from the previous process."""
        with self._lock, self._db:
            self._db.execute("UPDATE derived_columns SET status='stopped' WHERE status='running'")

    def register_columns(self, job_id: str, layer: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO derived_columns VALUES (?,?,?,?,?,'running',?,?,?) ON CONFLICT(job_id) DO UPDATE SET layer_name=excluded.layer_name",
                (layer["source_table"], layer["layer_name"], json.dumps(layer["columns"]),
                 layer["mode"], job_id, layer.get("cache_table"), layer.get("join_col"), json.dumps(layer.get("spec"))),
            )

    def finish_columns(self, job_id: str, status: str, committed: bool) -> None:
        with self._lock, self._db:
            if not committed:
                self._db.execute("DELETE FROM derived_columns WHERE job_id=?", (job_id,))
                return
            self._db.execute("UPDATE derived_columns SET status=? WHERE job_id=?", (status, job_id))
            # An unsuccessful retry with no writes must leave the previous overlay intact.
            self._db.execute(
                "DELETE FROM derived_columns WHERE rowid < (SELECT rowid FROM derived_columns WHERE job_id=?) "
                "AND (source_table,layer_name) IN (SELECT source_table,layer_name FROM derived_columns WHERE job_id=?)",
                (job_id, job_id),
            )

            row = self._db.execute("SELECT source_table FROM derived_columns WHERE job_id=?", (job_id,)).fetchone()
            if not row or not row["source_table"]:
                return
            rows = self._db.execute(
                "SELECT * FROM derived_columns WHERE source_table=? AND status!='running' ORDER BY rowid",
                (row["source_table"],),
            )
            layers = [_decode_layer(r) for r in rows]
            for layer, columns in zip(layers, overlay_columns(layers)):
                if columns == layer["columns"]:
                    continue
                if not columns and not layer.get("spec"):
                    self._db.execute("DELETE FROM derived_columns WHERE job_id=?", (layer["job_id"],))
                else:
                    # Only retire the overlay. Its physical table keeps the complete editable spec.
                    self._db.execute(
                        "UPDATE derived_columns SET source_table=?, columns_json=? WHERE job_id=?",
                        (layer["source_table"] if columns else "", json.dumps(columns), layer["job_id"]),
                    )

    def list_derived_columns(self, source_table: str | None = None) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM derived_columns WHERE rowid IN (SELECT MAX(rowid) FROM derived_columns "
                "GROUP BY source_table,layer_name) AND (? IS NULL OR source_table=?) ORDER BY rowid",
                (source_table, source_table),
            ).fetchall()
        return [_decode_layer(r) for r in rows]

    def latest_messages_json(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT messages_json FROM agent_state WHERE id = 1").fetchone()
        if row is None or not row["messages_json"]:
            return None
        return str(row["messages_json"])

    def close(self) -> None:
        with self._lock, contextlib.suppress(Exception):
            self._db.close()


def _deliver(q: asyncio.Queue[_EventItem], item: _EventItem) -> None:
    # A slow client can reconnect and reconcile from /api/state. Never leave it
    # listening after silently missing an update.
    if q.full():
        while not q.empty():
            q.get_nowait()
        item = None
    q.put_nowait(item)


class EventBus:
    """Thread-safe in-memory async pub/sub bus for SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[_Subscriber] = set()
        self._closed = False

    def publish(self, event: str, data: dict[str, Any]) -> None:
        self._broadcast((event, dict(data)))

    def _broadcast(self, item: _EventItem) -> None:
        with self._lock:
            if self._closed:
                return
            subs = list(self._subs)
            if item is None:
                self._closed = True
                self._subs.clear()
        for loop, q in subs:
            with contextlib.suppress(RuntimeError):  # Subscriber event loop already closed
                loop.call_soon_threadsafe(_deliver, q, item)

    @contextlib.contextmanager
    def subscription(self) -> Iterator[asyncio.Queue[_EventItem] | None]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[_EventItem] = asyncio.Queue(maxsize=256)
        entry: _Subscriber = (loop, q)
        with self._lock:
            if self._closed:
                yield None
                return
            self._subs.add(entry)
        try:
            yield q
        finally:
            with self._lock:
                self._subs.discard(entry)

    async def subscribe(self) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        with self.subscription() as q:
            if q is None:
                return
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item

    def close(self) -> None:
        self._broadcast(None)

    def reopen(self) -> None:
        with self._lock:
            self._closed = False


__all__ = ["EventBus", "Store"]
