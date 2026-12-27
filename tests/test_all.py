import gzip
import hashlib
import json

import httpx
import pytest
from shapely.geometry import box

from mivport_immich import report
from mivport_immich.config import Config, ConfigError, Kind, Zone, immich_login, immich_url, load, save_immich
from mivport_immich.immich import Immich, ImmichError
from mivport_immich.match import INSIDE, NEAR, NO_GPS, NONE, PRIVATE, UNCLEAR, VISIT, match_all
from mivport_immich.places import Index, Mivport, MivportError, Place, add_outlines
from mivport_immich.store import Photo, Store

LAT, LON = 59.0, 18.0
M = 1 / 111_320  # one metre in degrees of latitude


def cfg(**kw):
    kinds = {"marina": Kind("auto", 300), "harbour": Kind("auto", 300), "anchorage": Kind("auto", 500),
             "mooring": Kind("auto", 100), "cafe": Kind("manual", 100)}
    return Config("https://mivport.test", 100, kinds, **kw)


def photo(id="a", north=0.0, at="2026-07-01T12:00:00.000Z", gps=True, people=0):
    return Photo(id, at, id + ".jpg", LAT + north * M if gps else None, LON if gps else None, people, 4000, 3000)


def place(id, north=0.0, kind="marina", half=None):
    lat = LAT + north * M
    outline = box(LON - half * 2 * M, lat - half * M, LON + half * 2 * M, lat + half * M) if half else None
    return Place(id, kind, id, lat, LON, "way" if half else "node", outline)


def run(photos, places, c=None):
    return match_all(photos, Index(places), c or cfg())


def one(places, **kw):
    return run([photo(**kw)], places)[0]


def test_point_radius():
    assert one([place("m", 290)]).status == NEAR
    assert one([place("m", 310)]).status == NONE
    assert one([place("a", 490, "anchorage")]).status == NEAR


def test_outline_beats_point_radius():
    # The centre is 1 km off, but the photo is inside.
    m = one([place("big", 1000, "anchorage", half=1500), place("m", 50)])
    assert (m.status, m.best.place.id) == (INSIDE, "big")
    assert one([place("m", 250, half=100)]).status == NONE  # 150 m outside, although within 300 m of the point
    assert one([place("m", 150, half=100)]).status == NEAR


def test_smaller_outline_wins_unless_similar():
    m = one([place("harbour", 0, "harbour", half=800), place("marina", 0, half=100)])
    assert (m.status, m.best.place.id) == (INSIDE, "marina")
    assert one([place("h", 0, "harbour", half=110), place("m", 0, half=100)]).status == UNCLEAR


def test_marina_in_harbour_wins_just_outside_both():
    harbour, marina = place("h", 450, "harbour", half=400), place("m", 150, half=100)
    m = one([harbour, marina])
    assert (m.status, m.best.place.id) == (NEAR, "m")
    m = one([harbour, marina], north=300)  # inside the harbour, 50 m from the marina
    assert (m.status, m.best.place.id) == (INSIDE, "h")


def test_place_drawn_twice_counts_once():
    a, b = place("osm:w1", half=100), place("0b5e", half=100)
    a.name = b.name = "Same"
    for north in (0, 150):
        m = one([a, b], north=north)
        assert m.status == (NEAR if north else INSIDE) and m.best.place.id == "0b5e"


def test_close_call_is_unclear():
    m = one([place("x", 100), place("y", -120)])
    assert m.status == UNCLEAR and len(m.candidates) == 2
    assert one([place("x", 50), place("y", -250)]).status == NEAR


def test_mooring_only_when_nothing_else():
    assert one([place("buoy", 5, "mooring"), place("m", 200)]).best.place.id == "m"
    assert one([place("b1", 20, "mooring"), place("b2", -25, "mooring")]).best.place.id == "b1"


def test_manual_kinds_are_not_suggested():
    assert one([place("c", 5, "cafe")]).status == NONE


def test_no_gps_and_private():
    c = cfg(zones=[Zone("home", LAT, LON, 200)])
    ms = run([photo("a"), photo("b", gps=False)], [place("m")], c)
    assert {m.photo.id: m.status for m in ms} == {"a": PRIVATE, "b": NO_GPS}
    assert not any(m.candidates for m in ms)


def test_visit_settles_unclear_photo():
    places = [place("x", 100), place("y", -100)]
    clear, unclear = photo("clear", 100), photo("unclear", 0, at="2026-07-01T13:00:00.000Z")
    ms = run([clear, unclear], places)
    assert [m.status for m in ms] == [NEAR, VISIT] and ms[1].best.place.id == "x"
    later = photo("unclear", 0, at="2026-07-03T13:00:00.000Z")
    assert run([clear, later], places)[1].status == UNCLEAR


def asset(id, **kw):
    return {"id": id, "ownerId": "me", "type": "IMAGE", "isTrashed": False, "visibility": "timeline",
            "fileCreatedAt": "2026-07-01T12:00:00.000Z", "originalFileName": id + ".jpg", "width": 1, "height": 1,
            "exifInfo": {"latitude": LAT, "longitude": LON}, "people": []} | kw


def test_immich_scan_pages_and_filters():
    pages = {None: ([asset("1"), asset("partner", ownerId="you")], "c2"),
             "c2": ([asset("2", exifInfo={"latitude": 0, "longitude": 0}), asset("3", visibility="archive")], None)}

    def handler(req):
        assert req.headers["x-api-key"] == "k"
        if req.url.path == "/api/users/me":
            return httpx.Response(200, json={"id": "me"})
        assert (req.method, req.url.path) == ("POST", "/api/search/metadata")
        items, nxt = pages[json.loads(req.content).get("cursor")]
        return httpx.Response(200, json={"assets": {"items": items, "nextCursor": nxt}})

    photos = Immich("https://i.test", "k", httpx.MockTransport(handler)).scan()
    assert [p.id for p in photos] == ["1", "2"]
    assert photos[0].lat == LAT and photos[1].lat is None


def test_immich_bad_key():
    api = Immich("https://i.test", "k", httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(ImmichError, match="refused"):
        api.scan()


def fake_mivport(tmp_path, bad_sum=False):
    ft = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [LON, LAT + 0.005]},
          "properties": {"id": "osm:w1", "kind": "marina", "name": "Test", "osm_type": "way"}}
    gone = {**ft, "properties": {**ft["properties"], "id": "osm:w2"}}
    data = gzip.compress("\n".join(json.dumps(f) for f in (ft, gone)).encode())
    calls = []

    def handler(req):
        path = req.url.path
        calls.append(path)
        if path == "/exports/manifest.json":
            sha = "0" * 64 if bad_sum else hashlib.sha256(data).hexdigest()
            return httpx.Response(200, json={"files": [
                {"path": "all.geojsonl.gz", "sha256": "x"},
                {"path": "grid/18_58.geojsonl.gz", "sha256": sha, "bbox": [18, 58, 20, 60]},
                {"path": "grid/40_10.geojsonl.gz", "sha256": sha, "bbox": [40, 10, 42, 12]}]})
        if path == "/exports/grid/18_58.geojsonl.gz":
            return httpx.Response(200, content=data)
        if path == "/v1/places/osm:w1":
            ring = [[17.99, 58.99], [18.01, 58.99], [18.01, 59.01], [17.99, 59.01], [17.99, 58.99]]
            return httpx.Response(200, json={"feature": {"properties": {
                "osm": {"geometry": {"type": "Polygon", "coordinates": [ring]}}}}})
        return httpx.Response(410 if path == "/v1/places/osm:w2" else 500)

    return Mivport("https://mivport.test", tmp_path / "places", httpx.MockTransport(handler)), calls


def test_places_download_cache_and_outlines(tmp_path):
    api, calls = fake_mivport(tmp_path)
    store, c = Store(tmp_path / "s.sqlite"), cfg()
    for _ in range(2):
        places = add_outlines(api.load([(LAT, LON)], c.auto), [(LAT, LON)], c, api, store)
        assert [p.id for p in places] == ["osm:w1"] and places[0].outline.area > 0
    assert calls.count("/exports/grid/18_58.geojsonl.gz") == 1
    assert calls.count("/v1/places/osm:w1") == 1
    assert not any("40_10" in p for p in calls)


def test_bad_checksum(tmp_path):
    with pytest.raises(MivportError, match="checksum"):
        fake_mivport(tmp_path, bad_sum=True)[0].load([(LAT, LON)], ["marina"])


def test_store_replaces(tmp_path):
    s = Store(tmp_path / "s.sqlite")
    s.replace_photos([photo("a"), photo("b")])
    s.replace_photos([photo("b")])
    assert s.photos() == [photo("b")]


def test_report_escapes(tmp_path):
    p = place("m")
    p.name = "<script>x</script>"
    ms = run([photo("=cmd", people=1), photo("n", gps=False)], [p])
    page = report.write(tmp_path, ms, [p], cfg(), "https://i.test")
    assert "<script>" not in page.read_text() and "&lt;script&gt;" in page.read_text()
    assert "'=cmd.jpg" in (tmp_path / "matches.csv").read_text()


def test_config(tmp_path, monkeypatch):
    assert set(load(tmp_path).auto) == {"marina", "harbour", "anchorage", "mooring"}
    for k in ("IMMICH_URL", "IMMICH_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert immich_login(tmp_path) is None
    (tmp_path / ".env").write_text("# mine\nIMMICH_URL=https://i.test/api/\nIMMICH_API_KEY='k'\n")
    assert immich_login(tmp_path) == ("https://i.test", "k")
    save_immich(tmp_path, "https://new.test", "k2")  # what the page saved wins
    assert immich_login(tmp_path) == ("https://new.test", "k2")
    assert (tmp_path / "data" / "immich.json").stat().st_mode & 0o077 == 0
    for bad in ("immich.local:2283", "", "ftp://x"):
        with pytest.raises(ConfigError, match="http://"):
            immich_url(bad)


def test_immich_check():
    def server(permissions):
        def answer(r):
            if r.url.path == "/api/server/version":
                return httpx.Response(200, json={"major": 3, "minor": 3, "patch": 3})
            return httpx.Response(200, json={"permissions": permissions})
        return Immich("https://i.test", "k", httpx.MockTransport(answer))
    server(["all"]).check()
    server(["asset.read", "asset.view", "asset.download", "user.read"]).check()
    with pytest.raises(ImmichError, match="asset.view, asset.download$"):
        server(["asset.read", "user.read"]).check()
    moved = Immich("http://i.test", "k", httpx.MockTransport(lambda r: httpx.Response(301, headers={"location": "https://i.test/"})))
    with pytest.raises(ImmichError, match="sends visitors on to https://i.test/"):
        moved.check()
