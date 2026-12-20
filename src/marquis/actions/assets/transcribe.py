"""Transcribe audio and video files in the bucket into the transcripts layer."""

import laceleaf_tools
from marquis.actions.helpers import (
    check_summary,
    filter_files,
    progress_callback,
    resolve_engine,
)

CLIP_SECONDS = 300.0


def run(bucket, params):
    engine = str(params["engine"]).strip() if params.get("engine") else resolve_engine("MARQUIS_TRANSCRIBE_MODEL")
    label, files = engine or "faster-whisper", params.get("files")
    if "files" not in bucket.names():
        if files is not None:
            filter_files(None, files)
        return {"table": "transcripts", "rows": 0, "engine": label}
    over = filter_files(bucket["files"].filter("has_audio = true"), files).clips(seconds=CLIP_SECONDS)
    if int(over.count()) == 0:
        return {"table": "transcripts", "rows": 0, "engine": label}
    opts = {k: params[k] for k in ("model", "language") if params.get(k) is not None}
    if engine:
        opts["engine"] = engine
    rel = bucket.run(
        laceleaf_tools.transcribe_audio(**opts), over=over, into="transcripts", reuse=True, strict=False,
        # input_unit_ref names the clip. Resolve the original file through cite.
        bindings={
            "text": dict(kind="text", column="text"),
            "time": dict(kind="time", columns=["t0", "t1"]),
            "cite": dict(kind="cite", column="cite", location="time_range"),
        },
        on_progress=progress_callback("transcribe"),
    )
    failed, error = check_summary(rel)
    result = {"table": "transcripts", "rows": int(rel.for_inputs(over).count()), "engine": label}
    return {**result, "failed": failed, "error": error} if failed else result
