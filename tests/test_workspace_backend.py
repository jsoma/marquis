import csv
import time

import pytest
import laceleaf
from PIL import Image
from starlette.testclient import TestClient

from marquis.server import ShellRuntime, create_app


@pytest.fixture
def app(tmp_path):
    with (
        ShellRuntime(tmp_path / "workspace") as rt,
        TestClient(create_app(rt)) as client,
    ):
        yield rt, client


def test_builtin_only_and_tab_context(app):
    rt, client = app
    for folder, filename in (("views", "project.js"), ("actions", "project.py")):
        path = rt.project_dir / folder
        assert not path.exists()
        path.mkdir()
        (path / filename).write_text("raise AssertionError")
    assert client.get("/views/project.js").status_code == 404
    assert client.get("/api/actions/project").status_code == 404
    assert client.post("/api/actions/project", json={}).status_code == 404
    assert "views" not in client.get("/api/state").json()
    turns = []

    def handler(turn):
        turns.append(turn["ui_context"])
        rt.complete_turn(turn["id"])

    rt.agent_handler = handler
    for tab in ("left", "right"):
        client.post(
            "/api/ask",
            json=dict(prompt="show it", tab_id=tab, ui_context={"focus": tab}),
        ).raise_for_status()
    for _ in range(100):
        if len(turns) == 2:
            break
        time.sleep(0.02)
    assert turns == [dict(tab_id=t, focus=t) for t in ("left", "right")]


def test_bookmarks(app):
    _, client = app
    url = "/api/bookmarks"
    assert client.get(url).json() == {"bookmarks": []}

    spec = dict(kind="table", table="widgets", filter={"filter": ["type:abc"]})
    res1 = client.post(url, json=dict(name="Saved", spec=spec))
    assert res1.status_code == 200
    body1 = res1.json()
    bm1 = body1["bookmark"]
    assert bm1["name"] == "Saved"
    assert bm1["spec"] == spec
    assert isinstance(bm1["id"], str) and len(bm1["id"]) == 12
    assert isinstance(bm1["spec_key"], str) and bm1["spec_key"]
    assert isinstance(bm1["created_at"], float)
    assert body1["bookmarks"] == [bm1]
    assert client.get(url).json() == {"bookmarks": [bm1]}

    # Dedup by canonical spec_key when spec_key is omitted
    reordered_spec = dict(filter={"filter": ["type:abc"]}, table="widgets", kind="table")
    res_dup = client.post(url, json=dict(name="Duplicate", spec=reordered_spec))
    assert res_dup.status_code == 200
    assert res_dup.json()["bookmark"] == bm1
    assert res_dup.json()["bookmarks"] == [bm1]

    # Explicit spec_key creates a distinct bookmark and deduplicates repeats
    spec2 = dict(kind="search", q="bridge")
    res2 = client.post(url, json=dict(name="Bridge search", spec=spec2, spec_key="search:bridge"))
    assert res2.status_code == 200
    bm2 = res2.json()["bookmark"]
    assert bm2["spec_key"] == "search:bridge"
    assert res2.json()["bookmarks"] == [bm1, bm2]

    res2_dup = client.post(url, json=dict(name="Other", spec=dict(kind="source"), spec_key="search:bridge"))
    assert res2_dup.status_code == 200
    assert res2_dup.json()["bookmark"] == bm2
    assert res2_dup.json()["bookmarks"] == [bm1, bm2]

    # Bad input returns 400
    for bad in (
        dict(name="", spec=spec),
        dict(name="   ", spec=spec),
        dict(name=123, spec=spec),
        dict(name="Bad", spec=[1]),
        dict(name="Bad"),
        dict(name="Bad", spec=spec, spec_key=123),
    ):
        assert client.post(url, json=bad).status_code == 400

    # Delete by id returns remaining bookmarks; unknown id returns 404
    del1 = client.delete(f"{url}/{bm1['id']}")
    assert del1.status_code == 200
    assert del1.json() == {"bookmarks": [bm2]}
    assert client.delete(f"{url}/{bm1['id']}").status_code == 404
    assert client.delete(f"{url}/does-not-exist").status_code == 404
    assert client.delete(f"{url}/{bm2['id']}").json() == {"bookmarks": []}
    assert client.get(url).json() == {"bookmarks": []}


def test_group_binding_and_cited_member(app, tmp_path):
    rt, client = app
    path = tmp_path / "pic.png"
    Image.new("RGB", (80, 80)).save(path)
    rt.bucket.add_files("files", {"pic.png": path})
    doc = rt.bucket["files"].project("unit_ref").fetchone()[0]
    rows = [
        dict(
            uid=i, tag=tag, evidence=rt.bucket.cite(doc, bbox=[0, 0, 0.2 + i / 10, 0.5])
        )
        for i, tag in enumerate(["a", "a", "b"])
    ]
    rt.bucket.add_table("parts", rows, key="uid", types={"evidence": laceleaf.Citation})
    a = dict(source_table="parts", group_id="a")
    assert client.post("/api/labels", json=dict(a, label="First")).status_code == 400
    bindings = dict(
        group=dict(kind="group", column="tag"),
        cite=dict(kind="cite", column="evidence"),
    )
    rt.bucket.set_bindings("parts", bindings)
    assert client.post("/api/labels", json=dict(a, label="First")).json()["ok"]
    assert client.get("/api/labels").json()["rows"] == [dict(a, label="First")]
    key = rt.bucket["parts"].filter("uid=0").project("unit_ref").fetchone()[0]
    response = client.get(
        "/api/tables/parts/rows",
        params={"cols": ["tag", "evidence"], "filter": "unit_ref:" + key},
    )
    assert response.json()["rows"] == [
        dict(tag="a", evidence=rows[0]["evidence"].ref, unit_ref=key)
    ]
    assert (
        client.post(
            "/api/exclude", json=dict(a, cite=rows[2]["evidence"].ref)
        ).status_code
        == 400
    )
    assert client.post(
        "/api/exclude", json=dict(a, cite=rows[0]["evidence"].ref)
    ).json()["ok"]
    selected = client.get(
        "/api/tables/parts/rows", params=dict(selection=key, cols=["tag", "uid"])
    )
    (row,) = selected.json()["rows"]
    assert row["uid"] == 0 and row["tag"] is None and row["unit_ref"] != key
    assert client.post("/api/merge", json=dict(a, into="b")).json()["ok"]
    assert rt.bucket["parts"].order("uid").project("tag").fetchall() == [
        (None,),
        ("b",),
        ("b",),
    ]
    assert rt.bucket["parts"].bindings == bindings
    assert client.get("/api/labels").json()["rows"] == []


def test_points_project_and_split(app):
    rt, client = app
    points = dict(home=laceleaf.Point(22, 120), office=laceleaf.Point(40, -72))
    rt.bucket.add_table(
        "places",
        [
            dict(id=1, home_lat="keep", **points),
            dict(id=2, home_lat="other", home=None, office=None),
        ],
    )
    meta = client.get("/api/state").json()["tables"]["places"]
    assert set(meta["point_columns"]) == set(points)
    url = "/api/tables/places/export.csv"

    def export(**params):
        res = client.get(url, params=params)
        return list(csv.DictReader(res.content.decode("utf-8-sig").splitlines()))

    assert "home" in export()[0]
    data = export(sort="id", dir="desc", split_points=1)
    assert data[0]["office_lon"] == ""
    assert data[1]["home_lat"] == "keep"
    assert data[1]["marquis_home_lat"] == "22.0"
    assert data[1]["office_lon"] == "-72.0"
    assert export(filter="id:1", split_points=1) == [data[1]]


def test_selected_row_follows_integer_group_merge(app):
    rt, client = app
    rt.bucket.add_table(
        "parts",
        [dict(a="town", b=i, tag=i) for i in range(14)],
        key=["a", "b"],
        bindings=dict(group=dict(kind="group", column="tag")),
    )
    key = rt.bucket["parts"].filter("b=12").project("unit_ref").fetchone()[0]
    url = "/api/tables/parts/rows"
    merge = dict(source_table="parts", group_id="12", into=1)
    with rt.jobs.group_writer("parts"):
        assert client.post("/api/merge", json=merge).status_code == 400
    assert client.post("/api/merge", json=merge).json()["ok"]
    assert client.get(url, params={"filter": "unit_ref:" + key}).json()["rows"] == []
    for sort in ("review_status", "review_note"):
        res = client.get(url, params=dict(selection=key, cols=["b", "tag"], sort=sort))
        assert res.status_code == 200, res.text
        (row,) = res.json()["rows"]
        assert row["b"] == 12 and row["tag"] == 1 and row["unit_ref"] != key
    assert client.get(url, params=dict(selection="parts:999.0")).json()["rows"] == []
    assert (
        client.post(
            "/api/merge", json=dict(source_table="parts", group_id="1")
        ).status_code
        == 400
    )
    assert (
        client.post("/api/labels", json=dict(group_id=1, label="a")).status_code == 400
    )
    assert (
        client.post("/api/ask", json=dict(prompt="hi", tab_id=None)).status_code == 400
    )


def test_exclude_by_list_or_individual_evidence(app, tmp_path):
    rt, client = app
    path = tmp_path / "source.png"
    Image.new("RGB", (16, 16)).save(path)
    rt.bucket.add_files("files", [path])
    doc = rt.bucket["files"].project("unit_ref").fetchone()[0]
    refs = [rt.bucket.cite(doc, bbox=[0, 0, width, 1]) for width in (0.2, 0.4, 0.6)]
    rt.bucket.add_table(
        "members",
        [
            dict(uid=0, tag="team", sources=refs[:2]),
            dict(uid=1, tag="team", sources=refs[1:]),
        ],
        key="uid",
        types={"sources": list[laceleaf.Citation]},
        bindings=dict(
            group=dict(kind="group", column="tag"),
            cite=dict(kind="cite", column="sources"),
        ),
    )
    url = "/api/tables/members/rows"
    row = client.get(url, params=dict(sort="uid", preview=1)).json()["rows"][0]
    assert row["sources"] == [v.ref for v in refs[:2]]
    assert (
        client.get(url, params=dict(row=row["unit_ref"])).json()["rows"][0]["sources"]
        == row["sources"]
    )

    def exclude(cite):
        return client.post(
            "/api/exclude",
            json=dict(source_table="members", group_id="team", cite=cite),
        )

    assert exclude(refs[1].ref).status_code == 400
    assert exclude(refs[0].ref).json()["ok"]
    assert exclude([v.ref for v in refs[1:]]).json()["ok"]
    assert rt.bucket["members"].filter("tag IS NOT NULL").count() == 0
