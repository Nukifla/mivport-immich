"""mivport places near the photos.

Points come from the offline export, one file per map square, so the server
never sees a photo position. The export has no outlines: those are fetched
per place, only for places some photo could be inside, and cached.
"""

import gzip
import hashlib
import json
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx
import shapely
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from .config import Config
from .geo import deg_box
from .store import Store

# How far an outline may stretch from the place's point. Types not listed
# are matched by their point alone.
REACH_M = {"marina": 2000, "harbour": 3000, "anchorage": 5000}
MAX_REACH_M = 5000
GONE = {"gone": True}


class MivportError(Exception):
    pass


@dataclass
class Place:
    id: str
    kind: str
    name: str | None
    lat: float
    lon: float
    osm_type: str | None = None
    outline: BaseGeometry | None = None
    osm_id: int | None = None

    @property
    def osm_ref(self) -> str | None:
        """The id mivport uses for the OSM element itself, e.g. osm:w123."""
        return f"osm:{self.osm_type[0]}{self.osm_id}" if self.osm_type and self.osm_id else None

    @property
    def label(self) -> str:
        return self.name or f"unnamed {self.kind.replace('_', ' ')}"


class Index:
    """Finds places by position."""

    def __init__(self, places: list[Place]):
        self.places = places
        self.tree = shapely.STRtree(shapely.points([(p.lon, p.lat) for p in places]) if places else [])

    def within_box(self, lat: float, lon: float, metres: float) -> list[Place]:
        return [self.places[i] for i in self.tree.query(shapely.box(*deg_box(lat, lon, metres)))]


class Mivport:
    def __init__(self, url: str, cache: Path, transport: httpx.BaseTransport | None = None):
        self.cache = cache
        self.http = httpx.Client(base_url=url, headers={"User-Agent": "mivport-immich"}, timeout=60,
                                 follow_redirects=True, transport=transport)

    def _get(self, path: str) -> httpx.Response:
        try:
            return self.http.get(path)
        except httpx.HTTPError as e:
            raise MivportError(f"cannot reach mivport: {e}") from e

    def _ok(self, path: str) -> httpx.Response:
        r = self._get(path)
        if r.status_code != 200:
            raise MivportError(f"GET {path}: HTTP {r.status_code}")
        return r

    def kinds(self) -> list[str]:
        return [k["name"] for k in self._ok("/v1/kinds").json()["kinds"]]

    def load(self, points: Iterable[tuple[float, float]], kinds: Iterable[str]) -> list[Place]:
        """Places of these kinds in every map square within reach of a point (lat, lon)."""
        boxes = [deg_box(lat, lon, MAX_REACH_M) for lat, lon in points]
        if not boxes:
            return []
        near = shapely.STRtree(shapely.box(*zip(*boxes)))
        kinds, places = set(kinds), {}
        manifest = self._ok("/exports/manifest.json").json()
        self.core_seq = manifest.get("core_seq", 0)
        for f in manifest["files"]:
            if "bbox" in f and len(near.query(shapely.box(*f["bbox"]))):
                for line in self._square(f).splitlines():
                    ft = json.loads(line)
                    p = ft["properties"]
                    if p["kind"] in kinds:
                        lon, lat = ft["geometry"]["coordinates"]
                        places[p["id"]] = Place(p["id"], p["kind"], p.get("name"), lat, lon, p.get("osm_type"), osm_id=p.get("osm_id"))
        return list(places.values())

    def changes(self) -> Iterable[dict]:
        """Every edit made since the export that load() read, oldest first."""
        since = self.core_seq
        while True:
            page = self._ok(f"/v1/changes?since={since}&limit=5000").json()
            yield from page["revisions"]
            if not page["more"] or page["next_since"] <= since:
                return
            since = page["next_since"]

    def _square(self, f: dict) -> bytes:
        name = f["path"].removeprefix("grid/")
        if not re.fullmatch(r"-?\d+_-?\d+\.geojsonl\.gz", name):
            raise MivportError(f"unexpected file name in the manifest: {name!r}")
        path = self.cache / name
        data = path.read_bytes() if path.exists() else b""
        if hashlib.sha256(data).hexdigest() != f["sha256"]:
            data = self._ok(f"/exports/{f['path']}").content
            if hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise MivportError(f"{name}: checksum mismatch; the export may be updating, try again")
            self.cache.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return gzip.decompress(data)

    def current(self, place_id: str) -> dict | None:
        """The place as it is now (GeoJSON feature), or None when deleted."""
        r = self._get(f"/v1/places/{place_id}")
        if r.status_code in (404, 410):
            return None
        if r.status_code != 200:
            raise MivportError(f"place {place_id}: HTTP {r.status_code}")
        return r.json()["feature"]

    def outline(self, place_id: str) -> dict | None:
        feature = self.current(place_id)
        return GONE if feature is None else feature["properties"].get("osm", {}).get("geometry")


OSM_TYPES = {"n": "node", "w": "way", "r": "relation"}


def from_record(r: dict) -> Place:
    """A place from the change feed's search record."""
    place = Place(r["id"], r["kind"], r.get("name"), r["lat"], r["lon"])
    ref = r["id"] if r["id"].startswith("osm:") else r.get("osm_id")
    if ref:
        place.osm_type, place.osm_id = OSM_TYPES[ref[4]], int(ref[5:])
    return place


def apply_changes(places: dict[str, Place], changes: Iterable[dict]) -> set[str]:
    """Bring the export's places up to date. Returns the ids that changed."""
    touched = set()
    for c in changes:
        now, released = c.get("search"), c.get("released")
        if released:
            places[released["id"]] = from_record(released)
            touched.add(released["id"])
        if now:
            places.pop(now.get("osm_id"), None)  # the OSM place this one stands for
            places.pop(now["id"], None)
            if now["status"] == "active" and now.get("lat") is not None:
                places[now["id"]] = from_record(now)
            touched.add(now["id"])
    return touched


def needs_outline(places: list[Place], points: Iterable[tuple[float, float]], cfg: Config) -> list[Place]:
    """Places drawn as an area or line in OSM that a photo may be inside."""
    drawn = [p for p in places if p.kind in REACH_M and p.osm_type in ("way", "relation")]
    index, hit = Index(drawn), {}
    # Rounded to about 100 m: many photos share a spot.
    for lat, lon in {(round(a, 3), round(b, 3)) for a, b in points}:
        for p in index.within_box(lat, lon, MAX_REACH_M):
            west, south, east, north = deg_box(lat, lon, REACH_M[p.kind] + cfg.outline_margin_m + 100)
            if west <= p.lon <= east and south <= p.lat <= north:
                hit[p.id] = p
    return list(hit.values())


def add_outlines(places: list[Place], points: list[tuple[float, float]], cfg: Config, api: Mivport, store: Store,
                 progress: Callable[[int, int], None] = lambda n, total: None) -> list[Place]:
    """Fills in outlines. Returns the places without those deleted since the export."""
    cached = store.outlines()
    missing = [p for p in needs_outline(places, points, cfg) if p.id not in cached]
    with ThreadPoolExecutor(4) as pool:
        try:
            for n, (p, g) in enumerate(zip(missing, pool.map(lambda p: api.outline(p.id), missing)), 1):
                store.save_outline(p.id, g)
                cached[p.id] = g
                progress(n, len(missing))
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    out = []
    for p in places:
        g = cached.get(p.id)
        if g == GONE:
            continue
        if g and g["type"] != "Point":
            geom = shape(g)
            p.outline = geom if geom.is_valid else shapely.make_valid(geom)
        out.append(p)
    return out
