import csv
import importlib
from dataclasses import replace

import pytest
import laceleaf
import laceleaf_tools

from fixtures_corpus import _build_pdf
from marquis.actions.assets import find, geocode
from marquis.bucket_ops import BucketOps

geo = importlib.import_module("laceleaf_tools.geo.geocode")


@pytest.fixture
def bucket(tmp_path):
    with laceleaf.open(tmp_path / "bucket", create=True) as b:
        yield b


def test_find_document_page_and_table(bucket, tmp_path):
    def extract(*args, **kwargs):
        return {"found": [{"quote": "City council", "before_context": "", "after_context": "meets today.",
                           "page": i, "bbox": []} for i in (1, 2)]}

    laceleaf_tools.register_extractor("test_find_action", extract, version="1")
    pdf = tmp_path / "city.pdf"
    pdf.write_bytes(_build_pdf([{"text_ops": [(10, 710, 12, "F1", "City council meets today.", (0, 0, 0))]}]*2))
    bucket.add_files("files", [pdf])
    laceleaf_tools.read_pages(bucket, ocr=None)
    params = dict(what="council", engine="test_find_action")
    for granularity, counts in [("page", [1, 1]), ("document", [2])]:
        result = find.run(bucket, dict(params, files=["city.pdf"], granularity=granularity))
        assert [len(row["cite"]) for row in bucket[result["table"]].rows()] == counts
    assert find.run(bucket, dict(params, files=[]))["rows"] == 0
    page = bucket["page_text"].order("page").rows()[0]
    bucket.add_table("review_flags", [{"table_name": "page_text", "record_id": page["unit_ref"],
                                       "status": "flagged", "note": ""}])
    assert find.run(bucket, dict(params, review="flagged", files=[]))["rows"] == 0
    flagged = find.run(bucket, dict(params, review="flagged", granularity="page"))
    assert [r["page"] for r in bucket[flagged["table"]].rows()] == [1]
    bucket.add_table("docs", [{"text": "City council meets today."}])
    params.update(table="docs", column="text")
    assert find.run(bucket, params)["rows"] == 1
    assert find.run(bucket, dict(params, review="flagged"))["rows"] == 0
    with pytest.raises(ValueError, match="new output"):
        find.run(bucket, dict(params, output_table="docs"))


@pytest.fixture
def calls(monkeypatch):
    pytest.importorskip("geopy")
    monkeypatch.setattr(geo, "check_remote_url_offline", lambda *args, **kw: None)
    seen = []

    def lookup(provider, address, *args):
        seen.append(address)
        return (40, -70) if address == "main" else None

    monkeypatch.setattr(geo, "_single", lookup)
    return seen


PARAMS = dict(table="permits", address_column="address", provider="photon")


def test_dedup_and_cache_key(bucket, calls):
    bucket.add_table("permits", [{"id": i, "address": (" Main " if i % 2 else "MAIN") if i < 5000 else "Hill"}
                                 for i in range(5001)])
    result = geocode.run(bucket, PARAMS)
    assert sorted(calls) == ["hill", "main"]
    assert result["rows"] == 5001
    assert bucket[result["table"]].filter("point.lat = 40").count() == 5000
    assert geocode.run(bucket, PARAMS)["lookups"] == 0
    for change in (dict(provider="nominatim"), dict(base_url="http://localhost:8000"), dict(options={"language": "fr"})):
        assert geocode.run(bucket, dict(PARAMS, **change))["lookups"] == 2


def test_stop_retry(bucket, calls, monkeypatch):
    from geopy.exc import GeocoderTimedOut

    bucket.add_table("permits", [{"address": str(i)} for i in range(28)])

    def lookup(provider, address, *args):
        calls.append(address)
        if len(calls) == 26:
            raise KeyboardInterrupt
        if len(calls) == 27:
            raise GeocoderTimedOut("temporary")

    monkeypatch.setattr(geo, "_single", lookup)
    configure = laceleaf_tools.geocode
    monkeypatch.setattr(laceleaf_tools, "geocode", lambda **kwargs: replace(configure(**kwargs), rate_limit=None))
    with pytest.raises(KeyboardInterrupt):
        geocode.run(bucket, PARAMS)
    cache = next(name for name in bucket.names() if name.startswith("_geocode_") and not name.endswith("_status"))
    assert bucket[cache].count() == 25
    result = geocode.run(bucket, PARAMS)
    assert result["rows"] == 28 and result["failed"] == 0
    assert bucket[result["table"]].filter("geocode_status = 'error'").count() == 0
    assert geocode.run(bucket, PARAMS)["lookups"] == 0
    assert bucket[cache].count() == 28


def test_review_scope(bucket, calls):
    rel = bucket.add_table("permits", [{"id": i, "address": str(i % 2)} for i in range(700)])
    bucket.add_table("review_flags", [{"table_name": "permits", "record_id": r["unit_ref"],
                                       "status": "flagged", "note": ""} for r in rel.rows()[:612]])
    ops = BucketOps(bucket)
    export = ops.table_data("permits", {"review": "flagged"}, export=True)
    expected = {int(r["id"]) for r in csv.DictReader(b"".join(export).decode("utf-8-sig").splitlines())}
    result = geocode.run(bucket, dict(PARAMS, review="flagged"))
    assert len(expected) == result["rows"] == 612
    assert {r["id"] for r in bucket[result["table"]].rows()} == expected
    calls.clear()
    assert geocode.run(bucket, dict(PARAMS, review="verified"))["rows"] == 0
    assert not calls


def test_photon_loopback_and_result_job(tmp_path, monkeypatch):
    """Exercise the seeded file, geopy transport and background result contract offline."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from marquis.server import ShellRuntime

    pytest.importorskip("geopy")
    monkeypatch.setenv("MARQUIS_SECRETS_FILE", str(tmp_path / "empty.env"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"features":[{"properties":{"name":"City"},"geometry":{"coordinates":[-70,40]}}]}')

    with HTTPServer(("127.0.0.1", 0), Handler) as httpd, ShellRuntime(tmp_path / "project") as rt:
        rt.bucket.add_table("permits", [{"address": "Main"}])
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            response = rt.run_action("geocode", dict(PARAMS, base_url=f"http://127.0.0.1:{httpd.server_port}"))
        finally:
            httpd.shutdown()
            thread.join()
        assert len(seen) == 1 and "q=main" in seen[0]
        job = rt.jobs.get_job(response["job_id"])
        assert job["open_view"] == "map"
        assert rt.bucket[job["table"]].project("point.lat, point.lon").fetchall() == [(40, -70)]


def test_existing_coordinates_and_regeocoding(bucket, calls, monkeypatch):
    permits = bucket.add_table("permits", [
        dict(address="Main", lat=lat, lon=lon, geocode_status="manual", source_ref="x", original_lat="prior")
        for lat, lon in [(40.7, -74.0), (None, None)]
    ])
    first = geocode.run(bucket, PARAMS)["table"]
    rows = bucket[first].rows()
    assert {(r["point"].lat, r["point"].lon, r["geocode_status"]) for r in rows} == {(40, -70, "ok")}
    assert {r["source_ref"] for r in rows} == {r["unit_ref"] for r in permits.rows()}
    assert {(r["lat"], r["lon"]) for r in rows} == {(40.7, -74.0), (None, None)}
    assert all((r["original_lat"], r["original_geocode_status"], r["original_source_ref"])
               == ("prior", "manual", "x") for r in rows)

    monkeypatch.setattr(geo, "_single", lambda *args: (1, 2))
    second = geocode.run(bucket, dict(PARAMS, table=first, provider="nominatim"))["table"]
    updated = bucket[second].rows()
    assert {r["source_ref"] for r in updated} == {r["unit_ref"] for r in rows}
    assert {(r["point"].lat, r["point"].lon, r["original_point"].lat, r["original_point"].lon)
            for r in updated} == {(1, 2, 40, -70)}


def test_provider_round_trip_and_narrow_scope(bucket, monkeypatch):
    calls = []

    def post(provider, addresses, key, options):
        calls.append((provider, sorted(addresses)))
        return [{"response": {"results": []}} for _ in addresses]

    def single(provider, address, *args):
        calls.append((provider, [address]))
        return (1, 2)

    monkeypatch.setenv("GEOCODIO_API_KEY", "test")
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test")
    monkeypatch.setattr(geo, "_post", post)
    monkeypatch.setattr(geo, "_single", single)
    rel = bucket.add_table("permits", [{"address": "A"}, {"address": "B"}])
    bucket.add_table("review_flags", [{"table_name": "permits", "record_id": rel.rows()[0]["unit_ref"],
                                       "status": "flagged", "note": ""}])
    first = dict(PARAMS, provider="geocodio")
    assert geocode.run(bucket, first)["lookups"] == 2
    assert geocode.run(bucket, dict(PARAMS, provider="google", review="flagged"))["lookups"] == 1
    assert geocode.run(bucket, first)["lookups"] == 0
    assert len(calls) == 2 and calls[0] == ("geocodio", ["a", "b"])
    monkeypatch.delenv("GEOCODIO_API_KEY")
    missing = geocode.run(bucket, dict(first, options={"country": "ca"}))
    assert missing["missing_secret"]["env_var"] == "GEOCODIO_API_KEY"
    assert missing["missing_secret"]["provider"] == "geocodio"


def test_scoped_view_without_unit_ref(bucket, calls):
    bucket.add_table("permits", [{"id": 1, "address": "Main"}, {"id": 2, "address": "Hill"}])
    bucket.save_view("addresses", "SELECT id, address FROM permits")
    bucket.add_table("review_flags", [{"table_name": "addresses", "record_id": "1",
                                       "status": "flagged", "note": ""}])
    page = BucketOps(bucket).table_data("addresses", {"review": "flagged"})
    assert page["key_column"] == "id" and page["total_rows"] == 1
    result = geocode.run(bucket, dict(PARAMS, table="addresses", review="flagged"))
    assert calls == ["main"]
    assert [row["source_ref"] for row in bucket[result["table"]].rows()] == [1]


def test_provider_stop_does_not_publish_incomplete_map(bucket, monkeypatch):
    bucket.add_table("permits", [{"address": "Main"}])

    def stop(*args):
        raise laceleaf.Stop("provider unavailable")

    monkeypatch.setattr(geo, "_single", stop)
    with pytest.raises(ValueError, match="provider unavailable"):
        geocode.run(bucket, PARAMS)
    assert "permits_geocoded" not in bucket.names()


def test_geocode_preserves_evidence(bucket, calls, tmp_path):
    from PIL import Image

    path = tmp_path / "photo.png"
    Image.new("RGB", (32, 32)).save(path)
    bucket.add_files("files", [path])
    ref = bucket["files"].project("unit_ref").fetchone()[0]
    cite = bucket.cite(ref, bbox=[0, 0, .5, .5])
    bucket.add_table("permits", [dict(address="Main", cite=cite, refs=[cite])],
                     types={"cite": laceleaf.Citation, "refs": list[laceleaf.Citation]})
    mapped = bucket[geocode.run(bucket, PARAMS)["table"]]
    assert mapped.bindings["cite"] == dict(kind="cite", column="cite")
    assert set(mapped.cite_columns) == {"cite", "refs"}
    assert mapped.rows()[0]["refs"] == [cite]
