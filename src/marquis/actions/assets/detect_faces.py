"""Detect and group faces in a table of images with YuNet and SFace."""

import os
import uuid
from pathlib import Path

import laceleaf
import laceleaf_tools as lt

from marquis._action_runner import report_progress
from marquis.actions.helpers import table_name
from marquis.bucket_ops import is_reserved_table_name, quote_ident

TITLE = "Detect faces"
PARAMS = [
    {"name": "table", "label": "Images", "type": "table", "required": True},
    {
        "name": "output_table",
        "label": "Output table",
        "type": "text",
        "default": "faces",
    },
    {
        "name": "match_threshold",
        "label": "Reuse group similarity (0–1)",
        "type": "number",
        "default": 0.5,
    },
    {
        "name": "cluster_threshold",
        "label": "New cluster distance (0–2)",
        "type": "number",
        "default": 0.62,
    },
]


def run(b, params):
    table = table_name(params.get("table"), "image table")
    out_table = table_name(params.get("output_table") or "faces", "output table")
    binding = b[table].bindings.get("image", {})
    image = binding.get("column")
    if (
        binding.get("kind") != "image"
        or image not in b[table].columns
        or "unit_ref" not in b[table].columns
    ):
        raise ValueError("Choose a table with an image binding and unit_ref")
    bindings = {
        "box": dict(
            kind="box",
            columns=["x0", "y0", "x1", "y1"],
            ref="frame_ref",
            to=f"{table}.unit_ref",
        ),
        "group": dict(kind="group", column="cluster_id"),
        "cite": dict(kind="cite", column="cite", location="box"),
    }
    if is_reserved_table_name(out_table.lower()) or (
        out_table in b.names() and b[out_table].bindings != bindings
    ):
        raise ValueError("Choose a new output table or the face table for these images")

    def threshold(name, default):
        value = params.get(name)
        return default if value in (None, "") else float(value)

    match_thr = threshold("match_threshold", 0.5)
    cluster_thr = threshold("cluster_threshold", 0.62)
    if not (0 <= match_thr <= 1 and 0 <= cluster_thr <= 2):
        raise ValueError("Match similarity must be 0–1 and cluster distance 0–2")
    import cv2 as cv
    import numpy as np

    models = Path.home() / ".cache" / "marquis" / "models"
    yunet_path = Path(
        os.getenv("YUNET_MODEL", str(models / "face_detection_yunet_2023mar.onnx"))
    )
    sface_path = Path(os.getenv("SFACE_MODEL", str(models / "sface.onnx")))
    if not yunet_path.is_file() or not sface_path.is_file():
        raise ValueError(
            f"Face ONNX models missing in {models} (set YUNET_MODEL / SFACE_MODEL)."
        )

    cv.setNumThreads(2)
    detector = cv.FaceDetectorYN.create(str(yunet_path), "", (640, 360), 0.78)
    encoder = cv.FaceRecognizerSF.create(str(sface_path), "")
    proc_table = f"_processed_{out_table}"
    seen = (
        {v for (v,) in b[proc_table].project("id").fetchall()}
        if proc_table in b.names()
        else set()
    )
    todo = [
        pair
        for pair in b[table]
        .order("unit_ref")
        .project("unit_ref," + quote_ident(image))
        .fetchall()
        if pair[0] not in seen
    ]
    existing = (
        b[out_table]
        .filter("cluster_id IS NOT NULL")
        .project("cluster_id,vec")
        .fetchall()
        if out_table in b.names()
        else []
    )
    vectors = np.asarray([v for _, v in existing], dtype=float)
    out = []
    for i, (key, doc) in enumerate(todo):
        if i % 5 == 0:
            report_progress(dict(phase="detect_faces", done=i, total=len(todo)))
        im = cv.imread(str(b.file_path(doc)))
        if im is None:
            raise ValueError(f"Cannot read image for {key}")
        h, w = im.shape[:2]
        detector.setInputSize((w, h))
        faces = detector.detect(im)[1]
        if faces is None:
            continue
        for face in faces:
            x, y, fw, fh = face[:4]
            bounds = np.clip([x / w, y / h, (x + fw) / w, (y + fh) / h], 0, 1).tolist()
            v = encoder.feature(encoder.alignCrop(im, face)).flatten().astype(float)
            v /= np.linalg.norm(v)
            gid = None
            if existing:
                scores = vectors @ v
                best = int(scores.argmax())
                if scores[best] >= match_thr:
                    gid = existing[best][0]
            ref = b.cite(doc, bbox=bounds)
            out.append(
                dict(
                    id=ref.ref,
                    frame_ref=key,
                    **dict(zip(("x0", "y0", "x1", "y1"), bounds)),
                    cite=ref,
                    cluster_id=gid,
                    vec=v.tolist(),
                )
            )
    unknown = [item for item in out if item["cluster_id"] is None]
    if len(unknown) >= 2:
        report_progress(
            dict(phase="group", label=f"Grouping {len(unknown)} unmatched faces")
        )
        tmp_in = "_unmatched_" + uuid.uuid4().hex
        tmp_cl = tmp_in + "_clusters"
        try:
            b.add_table(
                tmp_in,
                [
                    dict(id=item["id"], file=item["id"], vec=item["vec"])
                    for item in unknown
                ],
                key="id",
                types={"vec": list[float]},
            )
            cl_rel = b.run(
                lt.cluster(
                    column="vec",
                    method="agglomerative",
                    threshold=cluster_thr,
                    min_size=2,
                    center=False,
                ),
                over=b[tmp_in],
                into=tmp_cl,
            )
            by_det = {
                det_id: cl_id
                for det_id, cl_id in cl_rel.project("file,cluster").fetchall()
            }
            permanent = {
                k: uuid.uuid4().hex
                for k in set(by_det.values())
                if k is not None and k >= 0
            }
            for item in unknown:
                item["cluster_id"] = permanent.get(by_det.get(item["id"]))
        finally:
            for name in (tmp_cl, tmp_in):
                if name in b.names():
                    b.drop(name)
    if out:
        b.add_table(
            out_table,
            out,
            key="id",
            types={"cite": laceleaf.Citation, "cluster_id": str, "vec": list[float]},
            infer_types=False,
            bindings=bindings,
        )
    if todo and out_table in b.names():
        b.add_table(proc_table, [dict(id=k) for k, _ in todo], key="id")
    if out_table not in b.names():
        raise ValueError("No faces detected in the sampled frames.")
    return dict(
        table=out_table,
        rows=b[out_table].count(),
        message=f"Detected {len(out)} new faces",
    )
