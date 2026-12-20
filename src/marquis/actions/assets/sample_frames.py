"""Sample evenly spaced still frames from video files into the frames layer."""

import math

import laceleaf

import laceleaf_tools
from marquis.actions.helpers import (
    check_summary,
    filter_files,
    progress_callback,
    table_name,
)
from marquis.bucket_ops import is_reserved_table_name
from laceleaf.errors import LaceleafError

TITLE = "Sample video frames"
EXAMPLES = [
    {"every": 5},
    {"files": ["clip.mp4"], "every": 10},
]
PARAMS = [
    {
        "name": "files",
        "type": "files",
        "label": "Videos (list of filenames; blank for all videos)",
    },
    {
        "name": "every",
        "type": "number",
        "label": "Seconds between frames",
        "default": 5,
    },
    {"name": "whole", "type": "boolean", "label": "Whole recording", "default": True},
    {"name": "start", "type": "number", "label": "Start (s)"},
    {"name": "end", "type": "number", "label": "End (s)"},
    {
        "name": "output_table",
        "type": "text",
        "label": "Output layer name",
        "default": "frames",
    },
]


def run(bucket, params):
    unknown = set(params) - {p["name"] for p in PARAMS}
    if unknown:
        raise LaceleafError(
            "invalid_argument",
            f"Unknown frames parameters: {sorted(unknown)}. Use describe_action('sample_frames').",
        )

    raw_every = params.get("every", 5)
    try:
        every = float(raw_every)
        if isinstance(raw_every, bool) or not math.isfinite(every) or every <= 0:
            raise ValueError
    except (TypeError, ValueError):
        raise LaceleafError(
            "invalid_argument",
            f"every must be a positive number of seconds, not {raw_every!r}",
        ) from None

    out_table = (params.get("output_table") or "frames").strip()
    table_name(out_table, "table")
    if is_reserved_table_name(out_table.lower()):
        raise LaceleafError("invalid_argument", f"invalid table name: {out_table!r}")

    if "files" not in bucket.names():
        return {
            "table": out_table,
            "rows": 0,
            "every": every,
            "message": "No files uploaded yet.",
        }

    videos = filter_files(bucket["files"].filter("kind = 'video'"), params.get("files"))
    if int(videos.count()) == 0:
        return {
            "table": out_table,
            "rows": 0,
            "every": every,
            "message": "No matching video files in project.",
        }

    batch = bucket.frames(videos, every=every)
    if not params.get("whole", True):
        start = float(params.get("start") or 0)
        end = params.get("end")
        if not math.isfinite(start) or start < 0:
            raise ValueError("Start must be a nonnegative time")
        batch = batch.filter("t0 >= ?", params=[start])
        if end not in (None, ""):
            end = float(end)
            if not start < end or videos.filter("duration < ?", params=[end]).count():
                raise ValueError(
                    "Check the start and end against the recording duration"
                )
            batch = batch.filter("t0 < ?", params=[end])
    if not batch.limit(1).count():
        raise ValueError("No frames at that interval in the selected range")

    bindings = {
        "image": dict(kind="image", column="image"),
        "time": dict(kind="time", columns=["t0", "t1"], source="file_ref"),
        "cite": dict(kind="cite", column="cite", location="time_range"),
    }
    if out_table in bucket.names() and bucket[out_table].bindings != bindings:
        raise ValueError("Choose a new output table or a frame table")
    layer = batch.run(
        laceleaf_tools.video_frames,
        into="_samples_" + out_table,
        on_progress=progress_callback("sample_frames"),
    )
    failed, error = check_summary(layer)
    selected = layer.for_inputs(batch)
    # A held frame can be sampled several times. Keep its first image and stable links.
    seen = (
        {ref for (ref,) in bucket[out_table].project("cite").fetchall()}
        if out_table in bucket.names()
        else set()
    )
    sources = dict(videos.project("file, unit_ref").fetchall())
    rows = []
    for file, t0, t1, image, refs in selected.project(
        "file,t0,t1,image,cite"
    ).fetchall():
        if refs[0] not in seen:
            seen.add(refs[0])
            rows.append(
                dict(
                    id=image,
                    file=file,
                    file_ref=sources[file],
                    t0=t0,
                    t1=t1,
                    image=image,
                    cite=bucket.read(refs[0]),
                )
            )
    if rows:
        bucket.add_table(
            out_table,
            rows,
            key="id",
            types={"cite": laceleaf.Citation},
            infer_types=False,
            bindings=bindings,
        )
    count = int(bucket[out_table].count()) if out_table in bucket.names() else 0
    result = dict(
        table=out_table,
        rows=count,
        every=every,
        message=f"{count} frames in {out_table}",
    )
    return dict(result, failed=failed, error=error) if failed else result
