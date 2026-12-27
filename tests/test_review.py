import json
import threading
import tomllib

import httpx
import pytest

from mivport_immich import config
from mivport_immich.account import Account
from mivport_immich.config import DEFAULTS, ConfigError, Kind
from mivport_immich.immich import Immich
from mivport_immich.library import InputError, Library
from mivport_immich.places import GONE, MivportError
from mivport_immich.server import make_server
from mivport_immich.places import Place
from test_all import LAT, LON, M, photo, place

class FakeMivport:
    items = [place("x", 100), place("y", -100), place("cafe1", 20, "cafe"), place("far", 5000)]

    def kinds(self):
        return ["marina", "cafe", "brand_new"]

    def load(self, points, kinds):
        return [p for p in self.items if p.kind in kinds]

    def changes(self):
        return []

    def outline(self, place_id):
        return GONE


    def current(self, place_id):
        return self.now.get(place_id)

    now = {}


def immich(handler=lambda r: httpx.Response(200, content=b"jpg", headers={"content-type": "image/jpeg"})):
    return Immich("https://i.test", "secret", httpx.MockTransport(handler))


@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path, immich(), FakeMivport())
    lib.store.replace_photos([photo("clear", 100), photo("mid", at="2026-08-01T12:00:00Z"), photo("nogps", gps=False)])
    lib.load()
    return lib


def by_id(lib):
    return {p["id"]: p for p in lib.state()["photos"]}


def test_state_and_picking(lib):
    s = by_id(lib)
    assert set(s) == {"clear", "mid"}
    assert s["clear"]["place"] == "x" and s["mid"]["place"] is None and set(s["mid"]["options"]) == {"x", "y"}
    with pytest.raises(InputError, match="place"):
        lib.choose(["clear", "mid"], state="pick")
    assert by_id(lib)["clear"]["state"] == ""  # all or none
    lib.choose(["mid"], place_id="y")
    lib.choose(["mid"], state="pick", caption=" Pier ")
    m = by_id(lib)["mid"]
    assert (m["place"], m["state"], m["caption"], m["options"]) == ("y", "pick", "Pier", [])


def test_pick_survives_settings_and_rescan(lib):
    lib.choose(["clear"], state="pick")
    lib.set_kinds({"marina": Kind("off", 300)})
    s = by_id(lib)
    assert s["clear"]["place"] == "x" and "mid" not in s
    lib.store.replace_photos([photo("clear", 100)])
    lib.rematch()
    assert by_id(lib)["clear"]["state"] == "pick"
    lib.choose(["clear"], state="")
    assert by_id(lib) == {}  # the suggestion went with the pick


def test_private_zone_beats_pick(lib):
    lib.choose(["clear"], state="pick")
    lib.add_zone("clear", 'My "home"', 50)
    assert "clear" not in by_id(lib)
    assert config.load(lib.root).zones[0].name == 'My "home"'
    lib.remove_zone(0)
    assert by_id(lib)["clear"]["state"] == "pick"


def test_hide_place(lib):
    lib.hide("x", True)
    s = by_id(lib)
    assert s["mid"]["place"] == "y" and "clear" in s and s["clear"]["place"] == "y"
    lib.hide("x", False)
    assert by_id(lib)["clear"]["place"] == "x"


def test_outlines(lib):
    lib.places["y"].outline = place("y", half=50).outline
    try:
        assert [g["type"] for g in lib.outlines(["x", "y", "unknown"])] == ["Polygon"]
    finally:
        lib.places["y"].outline = None  # shared with other tests


def test_nearby_lists_manual_kinds(lib):
    assert [p["id"] for p in lib.nearby("mid")] == ["cafe1", "x", "y"]
    lib.set_kinds({"cafe": Kind("off", 100)})
    assert [p["id"] for p in lib.nearby("mid")] == ["x", "y"]


def test_saving_kinds_keeps_the_rest_of_the_file(lib):
    path = lib.root / "data" / "config.toml"
    assert not path.exists()
    before = DEFAULTS.read_text()
    lib.set_kinds({"cafe": Kind("auto", 80), "brand_new": Kind("manual", 60)})
    after = path.read_text()
    kinds = tomllib.loads(after)["kinds"]
    assert kinds["cafe"] == {"mode": "auto", "radius_m": 80} and kinds["brand_new"]["mode"] == "manual"
    assert len(after.splitlines()) == len(before.splitlines()) + 1
    for bad in (Kind("auto", 0), Kind("auto", float("nan")), Kind("x", 5)):
        with pytest.raises(ConfigError):
            lib.set_kinds({"cafe": bad})
    assert path.read_text() == after


U = "c530d254-b06f-4874-ab51-ae9939de11c5"


def fake_api(req):
    auth = req.headers.get("authorization")
    match req.method, req.url.path:
        case "POST", "/v1/auth/device":
            return httpx.Response(200, json={"device_code": "dev", "user_code": "AB-CD", "verification_uri": "/device", "interval": 5})
        case "POST", "/v1/auth/device/token":
            fake_api.polls += 1
            return httpx.Response(428, json={}) if fake_api.polls == 1 else httpx.Response(200, json={"token": "tok"})
        case "DELETE", "/v1/auth/token":
            return httpx.Response(204)
        case "GET", "/v1/me":
            return httpx.Response(200, json={"username": "anna"}) if auth == "Bearer tok" else httpx.Response(401, json={"error": "no"})
        case _, path if path.startswith("/media/"):
            return httpx.Response(200, content=b"jpg")
    return httpx.Response(200, json={"got": json.loads(req.content or "null")})


def test_login_and_calls(tmp_path):
    fake_api.polls = 0
    path = tmp_path / "data" / "mivport.json"

    def account(url="https://mivport.test"):
        return Account(url, path, httpx.MockTransport(fake_api))

    a = account()
    assert a.login_start()["page"] == "https://mivport.test/device?code=AB-CD"
    assert not a.login_poll() and a.login_poll()
    assert path.stat().st_mode & 0o777 == 0o600
    assert account().call("GET", "/v1/me") == (200, {"username": "anna"})
    assert account("https://other.test").token is None
    assert a.call("POST", "/v1/edits", {"x": 1}) == (200, {"got": {"x": 1}})
    for method, p in [("POST", "/v1/me/delete"), ("GET", "/v1/users"), ("GET", f"/v1/places/{U}/../../me"),
                      ("PATCH", "/v1/me"), ("DELETE", f"/v1/places/{U}"), ("GET", "//evil.test/v1/me")]:
        with pytest.raises(MivportError):
            a.call(method, p)
    with pytest.raises(MivportError):
        a.image("../v1/me")
    a.logout()
    assert not path.exists() and a.call("GET", "/v1/me")[0] == 401


def test_refreshed_and_renamed_places(lib):
    lib.choose(["clear"], state="pick")
    old = lib.places["x"]
    try:
        lib.mivport.now = {"x": {"geometry": {"coordinates": [LON, LAT]}, "properties": {"kind": "marina", "name": "New"}}}
        lib.refresh_place("x")
        assert lib.state()["places"]["x"]["label"] == "New"
        # The next export gives the edited OSM place its own id.
        del lib.places["x"]
        lib.places[U] = place(U, 100)
        lib.aliases = {"x": U}
        lib.rematch()
        assert by_id(lib)["clear"]["place"] == U
        lib.mivport.now = {}
        lib.refresh_place(U)
        assert U not in lib.places
    finally:
        old.name, old.lat = "x", LAT + 100 * M  # shared with other tests


def test_recheck_takes_over_recent_edits(lib, monkeypatch):
    lib.choose(["clear"], state="pick")
    monkeypatch.setattr(lib.mivport, "outline", lambda place_id: None)
    rec = {"kind": "marina", "lon": LON, "source": "core", "status": "active"}
    monkeypatch.setattr(lib.mivport, "load", lambda points, kinds: [
        Place("osm:w1", "marina", "Old", LAT + 100 * M, LON, "way", osm_id=1), place("y", -100)])
    lib.load()
    lib.choose(["clear"], state="")
    lib.choose(["clear"], state="pick")
    assert by_id(lib)["clear"]["place"] == "osm:w1"
    feed = [{"search": rec | {"id": U, "name": "New", "lat": LAT + 100 * M, "osm_id": "osm:w1"}},
            {"search": rec | {"id": "y", "lat": LAT, "status": "deleted"}},
            {"search": rec | {"id": "z", "name": "Added", "lat": LAT - 90 * M}}]
    monkeypatch.setattr(lib.mivport, "changes", lambda: feed)
    assert lib.load() == 4  # w1 out, its new self in, y out, z in
    s = lib.state()
    assert set(lib.places) == {U, "z"} and lib.places[U].osm_ref == "osm:w1"
    assert by_id(lib)["clear"]["place"] == U and s["places"][U]["label"] == "New"
    feed.append({"search": rec | {"id": U, "lat": LAT, "status": "deleted"}, "released": rec | {"id": "osm:w1", "name": "Old", "lat": LAT}})
    lib.load()
    assert set(lib.places) == {"osm:w1", "z"}
    assert lib.load() == 0


@pytest.fixture
def web(lib):
    server = make_server(lib, Account("https://mivport.test", lib.root / "data" / "mivport.json", httpx.MockTransport(fake_api)), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    with httpx.Client(base_url=base) as c:
        yield c, {"Origin": base, "Content-Type": "application/json"}
    server.shutdown()
    server.server_close()


def test_web(web):
    c, own = web
    for path in ("/", "/app.js", "/map.js", "/place.js", "/style.css", "/vendor/maplibre-gl-csp-worker.js"):
        assert c.get(path).status_code == 200
    assert len(c.get("/api/state").json()["photos"]) == 2
    assert "secret" not in c.get("/api/state").text
    r = c.get("/photo/preview/clear")
    assert (r.content, r.headers["content-type"]) == (b"jpg", "image/jpeg")
    for path in ("/photo/preview/unknown", "/photo/original/clear", "/config.toml", "/../.env"):
        assert c.get(path).status_code == 404
    ok = c.post("/api/choose", headers=own, content=json.dumps({"ids": ["clear"], "state": "skip"}))
    assert ok.status_code == 200
    bad = c.post("/api/choose", headers=own, content=json.dumps({"ids": ["mid"], "state": "pick"}))
    assert bad.status_code == 400 and "Choose a place" in bad.json()["error"]
    assert c.post("/api/choose", headers=own, content="[]").status_code == 400
    r = c.post("/api/mivport", headers=own, content=json.dumps({"method": "GET", "path": "/v1/me"}))
    assert r.json() == {"status": 401, "data": {"error": "no"}}
    r = c.post("/api/mivport", headers=own, content=json.dumps({"method": "GET", "path": "/v1/users"}))
    assert r.status_code == 502
    assert c.get(f"/media/photos/{U}/thumb.jpg").content == b"jpg"


def test_web_refuses_other_sites(web):
    c, own = web
    body = json.dumps({"ids": ["clear"], "state": "pick"})
    assert c.get("/api/state", headers={"Host": "evil.test"}).status_code == 403
    for h in ({"Origin": "https://evil.test"}, {"Content-Type": "text/plain"}, {"Host": "evil.test"}):
        assert c.post("/api/choose", headers=own | h, content=body).status_code == 403
    assert c.post("/api/choose", headers={"Content-Type": "application/json"}, content=body).status_code == 403
    assert all(p["state"] == "" for p in c.get("/api/state").json()["photos"])


def test_first_start(tmp_path, monkeypatch):
    lib = Library(tmp_path, None, FakeMivport())
    assert lib.state()["setup"] == "connect" and lib.state()["photos"] == []
    with pytest.raises(InputError, match="Connect to Immich"):
        lib.scan()
    monkeypatch.setattr(Immich, "check", lambda self: None)
    with pytest.raises(InputError, match="API key"):
        lib.connect("https://i.test", "")
    lib.connect("https://i.test/", "secret")
    s = lib.state()
    assert (s["setup"], s["immich_url"]) == ("scan", "https://i.test") and "secret" not in json.dumps(s)
    lib.connect("https://i.test", "")  # the saved key stays
    with pytest.raises(InputError, match="API key"):
        lib.connect("https://other.test", "")  # but never goes to another server
    lib.store.replace_photos([photo("clear", 100)])
    lib.load()
    assert lib.state()["setup"] is None
