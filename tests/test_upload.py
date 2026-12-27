import io
import json
import re
import shutil
import time

import httpx
import pytest
from PIL import Image

from mivport_immich.account import Account
from mivport_immich.images import ImageError, prepare, scaled
from mivport_immich.library import InputError, Library
from mivport_immich.upload import Uploader
from test_all import LAT, LON, M, photo, place
from test_review import ROOT, FakeMivport, immich

X, Y = "c530d254-b06f-4874-ab51-ae9939de11c5", "osm:w5"


def jpeg(w=2000, h=1500, fmt="JPEG", mode="RGB", **kw):
    out = io.BytesIO()
    Image.linear_gradient("L").resize((w, h)).convert(mode).save(out, fmt, **kw)
    return out.getvalue()


@pytest.mark.parametrize("w,h", [(4000, 3000), (3000, 4001), (1600, 900), (500, 333), (5000, 11)])
def test_sizes(w, h):
    view, thumb = prepare(jpeg(w, h))
    v, t = Image.open(io.BytesIO(view)).size, Image.open(io.BytesIO(thumb)).size
    assert v == scaled(w, h, 1600) and t == scaled(*v, 320)


def test_upright_without_metadata():
    exif = Image.Exif()
    exif[0x0112], exif[0x010F] = 6, "SecretCam"
    view, thumb = prepare(jpeg(2000, 1000, exif=exif))
    assert Image.open(io.BytesIO(view)).size == (800, 1600)
    assert b"SecretCam" not in view + thumb and b"Exif" not in view + thumb


@pytest.mark.parametrize("fmt,mode", [("PNG", "RGBA"), ("WEBP", "RGB"), ("HEIF", "RGB"), ("PNG", "L"), ("JPEG", "CMYK")])
def test_formats(fmt, mode):
    assert Image.open(io.BytesIO(prepare(jpeg(700, 500, fmt, mode))[0])).mode == "RGB"


def test_not_a_picture():
    with pytest.raises(ImageError):
        prepare(b"nope")


class Server:
    """A small mivport: keeps photos, refuses the same bytes twice, and can misbehave."""

    def __init__(self):
        self.photos, self.script, self.posts = {}, [], 0

    def __call__(self, r):
        path = r.url.path
        if path == "/v1/me":
            return httpx.Response(200, json={"username": "me"})
        if r.method == "DELETE":
            return httpx.Response(204 if self.photos.pop(path.split("/")[-1], None) else 404)
        pid = re.fullmatch(r"/v1/places/(.+)/photos", path)[1]
        if r.method == "GET":
            return httpx.Response(200, json={"photos": [p for p in self.photos.values() if p["place"] == pid]})
        self.posts += 1
        act = self.script.pop(0) if self.script else None
        if isinstance(act, int):
            return httpx.Response(act, json={"error": f"error {act}"})
        body = r.content
        fields = {k: v.decode() for k, v in re.findall(rb'name="(\w+)"\r\n\r\n(.*?)\r\n', body.replace(b'"; filename', b"")) for k in [k.decode()]}
        view = re.search(rb'filename="view.jpg".*?\r\n\r\n(.*?)\r\n--', body, re.S)[1]
        if any(p["view"] == str(hash(view)) and p["place"] == pid for p in self.photos.values()):
            return httpx.Response(409, json={"error": "already"})
        i = f"00000000-0000-0000-0000-{len(self.photos) + self.posts:012}"
        self.photos[i] = {"id": i, "place": pid, "user": "me", "view": str(hash(view)), **fields}
        if act == "lost":
            raise httpx.ReadError("connection lost")
        return httpx.Response(201, json={"id": i})


@pytest.fixture
def up(tmp_path):
    shutil.copy(ROOT / "config.toml", tmp_path)
    (tmp_path / "data").mkdir()
    fake = FakeMivport()
    fake.items = [place(X, 100), place(Y, -100)]

    def pictures(r):  # a picture of its own per photo
        n = sum(map(ord, r.url.path))
        return httpx.Response(200, content=jpeg(1700, 1000 + n % 97), headers={"content-type": "image/jpeg"})

    lib = Library(tmp_path, immich(pictures), fake)
    lib.store.replace_photos([photo(f"p{n}", 100, at=f"2026-07-0{n}T12:00:00.500Z", people=n == 2) for n in range(1, 5)])
    lib.load()
    server = Server()
    (tmp_path / "data" / "mivport.json").write_text(json.dumps({"url": lib.cfg.mivport_url, "token": "tok"}))
    u = Uploader(lib, Account(lib.cfg.mivport_url, tmp_path / "data" / "mivport.json", httpx.MockTransport(server)))
    u.retry_s = u.limit_s = 0.01
    u.server = server
    lib.choose(["p1", "p2", "p3"], state="pick", caption="Pier")
    return u


def go(u, count=10, **kw):
    u.start(count, **({"position": True, "taken": True} | kw))
    u.thread.join(10)
    assert not u.thread.is_alive()
    return u.status()


def test_upload_and_remove(up):
    assert up.status()["ready"] == 3 and [p["people"] for p in up.status()["picked"]] == [False, True, False]
    s = go(up, 2)
    assert (s["done"], s["ready"], s["failed"], s["message"]) == (2, 1, [], "")
    sent = list(up.server.photos.values())
    assert [p["taken_at"][:10] for p in sent] == ["2026-07-01", "2026-07-02"]
    assert sent[0]["caption"] == "Pier" and sent[0]["place"] == X and float(sent[0]["lat"]) == pytest.approx(LAT + 100 * M)
    assert not list((up.folder).iterdir())
    with pytest.raises(InputError, match="on mivport"):
        up.lib.choose(["p1"], state="skip")
    assert up.remove(batch=s["batches"][0]["batch"]) == 2
    assert not up.server.photos and up.status()["done"] == 0
    assert up.lib.store.choices()["p1"].state == ""


def test_without_position_and_time(up):
    go(up, 1, position=False, taken=False)
    (p,) = up.server.photos.values()
    assert not {"lat", "lon", "taken_at"} & set(p)


def test_lost_answer_is_not_sent_twice(up):
    up.server.script = ["lost"]
    assert go(up)["done"] == 3 and len(up.server.photos) == 3
    up.lib.choose(["p4"], state="pick")
    up.server.script = ["lost"]
    assert go(up, taken=False)["done"] == 4 and len(up.server.photos) == 4


def test_limit_server_trouble_and_refusals(up):
    up.server.script = [429, 429, 502, 400]
    s = go(up)
    assert s["done"] == 2 and s["failed"][0]["error"] == "error 400" and s["ready"] == 1
    assert go(up)["done"] == 3


def test_expired_login_and_long_outage_pause(up):
    up.server.script = [401]
    s = go(up)
    assert s["queued"] == 3 and "Log in" in s["message"] and up.account.url
    up.account.token = "tok"
    up.server.script = [500] * 4
    up.resume()
    up.thread.join(10)
    assert "not working" in up.status()["message"] and up.status()["queued"] == 3
    up.resume()
    up.thread.join(10)
    assert up.status()["done"] == 3 and len(up.server.photos) == 3


def test_photo_uploaded_earlier_by_hand(up):
    up.server.photos["h"] = {"id": "h", "place": X, "user": "me", "view": "", "taken_at": "2026-07-01T12:00:00Z"}
    up.server.photos["o"] = {"id": "o", "place": X, "user": "other", "view": "", "taken_at": "2026-07-02T12:00:00Z"}
    assert go(up)["done"] == 3 and len(up.server.photos) == 4
    with pytest.raises(InputError, match="not uploaded from here"):
        up.remove(photo_id="p1")


def test_changes_after_queueing_count(up):
    up.server.script = [429] * 10_000
    up.start(3, True, True)
    while not up.server.posts:
        time.sleep(0.01)
    up.lib.choose(["p2"], state="skip")
    up.lib.choose(["p3"], place_id=Y)
    up.server.script = []
    up.thread.join(10)
    assert sorted(p["place"] for p in up.server.photos.values()) == [X, Y]


def test_only_chosen_places(up):
    up.lib.choose(["p2"], place_id=Y)
    assert [p["place"] for p in up.status()["picked"]] == [X, Y, X]
    with pytest.raises(InputError, match="no picked"):
        up.start(5, True, True, [])
    s = go(up, places=[Y])
    assert (s["done"], s["ready"]) == (1, 2) and [p["place"] for p in up.server.photos.values()] == [Y]


def test_private_zone_keeps_photos_back(up):
    up.lib.add_zone("p1", "home", 50)
    with pytest.raises(InputError, match="no picked"):
        up.start(5, True, True)


def test_queue_waits_after_a_restart(up):
    up.server.script = [429] * 10_000
    up.start(3, True, True)
    up.pause()
    up.thread.join(10)
    again = Uploader(up.lib, up.account)
    assert not again.status()["running"] and again.status()["queued"] == 3
    again.cancel()
    assert again.status()["queued"] == 0 and again.status()["ready"] == 3


def test_recheck_finds_photos_removed_on_mivport(up):
    go(up)
    up.server.photos.pop(next(iter(up.server.photos)))
    assert up.recheck() == 1 and up.recheck() == 0
    assert up.status()["done"] == 2 and up.lib.store.choices()["p1"].state == ""
