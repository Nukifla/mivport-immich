"""Photos, places, settings and choices together: what the report and the review page work on."""

import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import shapely
from shapely.geometry import mapping

from . import config
from .config import Kind, Zone
from .geo import distance, local
from .immich import Immich
from .match import PRIVATE, SURE, UNCLEAR, Match, match_all
from .places import MAX_REACH_M, Index, Mivport, Place, add_outlines, apply_changes
from .store import Choice, Photo, Store

NEARBY_M = 1500


class InputError(Exception):
    """A request that cannot be done; the text is for the user."""


class Library:
    def __init__(self, root: Path, immich: Immich | None, mivport: Mivport | None = None):
        self.root = root
        self.lock = threading.RLock()  # held by whoever uses this from more than one thread
        self.immich = immich
        self.progress = ""  # what a scan is doing, for the page
        self.cfg = config.load(root)
        self.mivport = mivport or Mivport(self.cfg.mivport_url, root / "data" / "places")
        self.store = Store(root / "data" / "state.sqlite")
        self.places: dict[str, Place] = {}
        self.aliases: dict[str, str] = {}
        self.matches: list[Match] = []
        self.by_photo: dict[str, Match] = {}
        self.kind_order: list[str] = []

    def connect(self, url: str, key: str) -> None:
        """Use this Immich from now on, if it works. Without a key, the saved one stays."""
        url = config.immich_url(url)
        if not key and self.immich and url == self.immich.url:
            key = self.immich.key
        if not key:
            raise InputError("Enter the API key.")
        immich = Immich(url, key)
        immich.check()
        config.save_immich(self.root, url, key)
        with self.lock:
            self.immich = immich

    def scan(self, progress: Callable[[int], None] = lambda n: None) -> None:
        if self.immich is None:
            raise InputError("Connect to Immich first, in Settings.")
        self.immich.version()
        self.store.replace_photos(self.immich.scan(progress))

    def load(self, progress: Callable[[int, int], None] = lambda n, total: None) -> int:
        """Get the places around the photos, then match. Returns how many places differ from before."""
        points = self.points()
        self.kind_order = self.mivport.kinds()
        self._add_new_kinds()
        # Every type, so switching one on needs no new download.
        places = {p.id: p for p in self.mivport.load(points, self.kind_order)}
        self.store.forget_outlines(apply_changes(places, self.mivport.changes()))
        places = [p for p in places.values() if p.kind in self.cfg.kinds]
        before = {i: brief(p) for i, p in self.places.items()}
        self.places = {p.id: p for p in add_outlines(places, points, self.cfg, self.mivport, self.store, progress)}
        # An OSM place someone has edited gets an id of its own; what we saved under the old one still counts.
        self.aliases = {p.osm_ref: p.id for p in self.places.values() if p.osm_ref and p.osm_ref != p.id}
        self.rematch()
        after = {i: brief(p) for i, p in self.places.items()}
        return sum(before.get(i) != after.get(i) for i in before.keys() | after.keys())

    def refresh_place(self, place_id: str) -> None:
        """Take over a change just made on mivport; the export only has it later."""
        feature = self.mivport.current(place_id)
        if feature is None:
            self.places.pop(place_id, None)
        elif place_id in self.places:
            p, props = self.places[place_id], feature["properties"]
            p.kind, p.name = props["kind"], props.get("name")
            p.lon, p.lat = feature["geometry"]["coordinates"]
        self.rematch()

    def _now(self, place: dict | None) -> dict | None:
        """A saved place as it is now, when it is still known."""
        if place is None:
            return None
        p = self.places.get(self.aliases.get(place["id"], place["id"]))
        return brief(p) if p else place

    def points(self) -> list[tuple[float, float]]:
        return list({(p.lat, p.lon) for p in self.store.photos() if p.lat is not None and p.lon is not None})

    def _add_new_kinds(self) -> None:
        for k in self.kind_order:
            self.cfg.kinds.setdefault(k, Kind("off", 50))

    def rematch(self) -> None:
        hidden = {self.aliases.get(i, i) for i in self.store.hidden()}
        on = [p for p in self.places.values() if self.cfg.kinds[p.kind].mode != "off"]
        self.pickable = Index(on)
        auto = Index([p for p in on if self.cfg.kinds[p.kind].mode == "auto" and p.id not in hidden])
        self.matches = match_all(self.store.photos(), auto, self.cfg)
        self.by_photo = {m.photo.id: m for m in self.matches}

    def near_photos(self) -> list[Place]:
        """Places within about 5 km of a photo."""
        index, near = Index(list(self.places.values())), {}
        for lat, lon in {(round(a, 2), round(b, 2)) for a, b in self.points()}:
            near.update((p.id, p) for p in index.within_box(lat, lon, MAX_REACH_M))
        return list(near.values())

    # ---- uploading ----

    def uploaded(self) -> set[str]:
        return {i for (i,) in self.store.db.execute(
            "SELECT photo_id FROM upload WHERE target = ? AND status = 'done'", (self.cfg.mivport_url,))}

    def uploadable(self, photo_id: str, choice: Choice | None = None) -> tuple[Photo, dict, Choice] | None:
        """The photo with its place and choice, if it is picked and not in a private zone."""
        m = self.by_photo.get(photo_id)
        c = choice or self.store.choices().get(photo_id)
        if m is None or m.status == PRIVATE or c is None or c.state != "pick" or not c.place:
            return None
        return m.photo, self._now(c.place), c

    def ready(self) -> list[tuple[Photo, dict]]:
        """Picked photos, with their places, that are neither uploaded nor waiting, oldest first."""
        busy = {i for (i,) in self.store.db.execute(
            "SELECT photo_id FROM upload WHERE target = ? AND status != 'failed'", (self.cfg.mivport_url,))}
        found = [self.uploadable(i, c) for i, c in self.store.choices().items() if i not in busy]
        return sorted((f[:2] for f in found if f), key=lambda f: (f[0].taken_at, f[0].id))

    # ---- the review page ----

    def state(self) -> dict:
        choices, places, photos = self.store.choices(), {}, []

        def use(p: dict) -> str:
            places[p["id"]] = p
            return p["id"]

        for m in self.matches:
            c = choices.get(m.photo.id, Choice())
            if m.status == PRIVATE or (m.status not in (*SURE, UNCLEAR) and not c.place):
                continue
            sure = m.best.place if m.status in SURE else None
            photos.append({
                "id": m.photo.id, "taken_at": m.photo.taken_at, "file": m.photo.filename, "people": m.photo.people,
                "lat": m.photo.lat, "lon": m.photo.lon,
                "width": m.photo.width, "height": m.photo.height, "visit": m.visit, "state": c.state, "caption": c.caption,
                "place": use(self._now(c.place)) if c.place else use(brief(sure)) if sure else None,
                "options": [use(brief(o.place)) for o in m.candidates[:4]] if m.status == UNCLEAR and not c.place else [],
            })
        n = Counter(m.best.place.kind for m in self.matches if m.status in SURE)
        return {
            "photos": photos, "places": places, "immich_url": self.immich.url if self.immich else "",
            "setup": "connect" if self.immich is None else None if self.kind_order else "scan",  # what is still to be done
            "kinds": [{"name": k, "mode": self.cfg.kinds[k].mode, "radius_m": self.cfg.kinds[k].radius_m,
                       "photos": n[k]} for k in self.kind_order],
            "zones": [{"name": z.name, "radius_m": z.radius_m} for z in self.cfg.zones],
            "mivport_url": self.cfg.mivport_url,
            "hidden": [{"id": i, "label": label} for i, label in self.store.hidden().items()],
        }

    def nearby(self, photo_id: str) -> list[dict]:
        """Places to choose from for one photo, nearest first."""
        p = self._match(photo_id).photo
        if p.lat is None or p.lon is None:
            return []
        out, here = [], shapely.Point(0, 0)
        for q in self.pickable.within_box(p.lat, p.lon, MAX_REACH_M):
            d = (local(q.outline, p.lat, p.lon).distance(here) if q.outline is not None
                 else distance(p.lat, p.lon, q.lat, q.lon))
            if d <= NEARBY_M:
                out.append(brief(q) | {"distance_m": round(d)})
        return sorted(out, key=lambda q: (q["distance_m"], q["id"]))[:200]

    def outlines(self, place_ids: list[str]) -> list[dict]:
        """GeoJSON shapes of those places that have one."""
        found = [self.places[i].outline for i in place_ids if i in self.places]
        return [mapping(g) for g in found if g is not None]

    def choose(self, ids: list[str], state: str | None = None, place_id: str | None = None,
               caption: str | None = None) -> None:
        """Change what is given for these photos, all or none."""
        if state not in (None, "", "pick", "skip"):
            raise InputError("unknown state")
        if caption is not None and len(caption.strip()) > 500:
            raise InputError("A caption can have at most 500 characters.")
        if place_id is not None and place_id not in self.places:
            raise InputError("That place is not known.")
        if self.uploaded() & set(ids):
            raise InputError("A photo that is on mivport cannot be changed here. Remove it from mivport first.")
        old, new = self.store.choices(), {}
        for i in ids:
            m, c = self._match(i), old.get(i, Choice())
            if place_id is not None:
                c = replace(c, place=brief(self.places[place_id]), place_by_user=True)
            if caption is not None:
                c = replace(c, caption=caption.strip())
            if state is not None:
                c = replace(c, state=state)
                if state == "pick" and not c.place:
                    if m.status not in SURE:
                        raise InputError("Choose a place for this photo first.")
                    c = replace(c, place=brief(m.best.place))
                elif state != "pick" and not c.place_by_user:
                    c = replace(c, place=None)
            new[i] = c
        self.store.save_choices(new)

    def set_kinds(self, kinds: dict[str, Kind]) -> None:
        unknown = set(kinds) - set(self.kind_order)
        if unknown:
            raise InputError(f"Unknown type: {', '.join(sorted(unknown))}")
        config.save_kinds(self.root, kinds)
        self.cfg.kinds.update(kinds)
        self.rematch()

    def hide(self, place_id: str, hide: bool) -> None:
        if hide:
            if place_id not in self.places:
                raise InputError("That place is not known.")
            self.store.hide(place_id, brief(self.places[place_id])["label"])
        else:
            self.store.unhide(place_id)
        self.rematch()

    def add_zone(self, photo_id: str, name: str, radius_m: float) -> None:
        p = self._match(photo_id).photo
        if p.lat is None or p.lon is None:
            raise InputError("This photo has no position.")
        if not 0 < radius_m <= 50_000:
            raise InputError("The distance must be between 1 and 50000 m.")
        self._set_zones([*self.cfg.zones, Zone(name.strip()[:80] or "Private", p.lat, p.lon, radius_m)])

    def remove_zone(self, n: int) -> None:
        if not 0 <= n < len(self.cfg.zones):
            raise InputError("That zone is already gone.")
        self._set_zones(self.cfg.zones[:n] + self.cfg.zones[n + 1:])

    def _set_zones(self, zones: list[Zone]) -> None:
        config.save_zones(self.root, zones)
        self.cfg.zones = zones
        self.rematch()

    def _match(self, photo_id: str) -> Match:
        if photo_id not in self.by_photo:
            raise InputError("That photo is no longer in the scan. Reload the page.")
        return self.by_photo[photo_id]


def brief(p: Place) -> dict:
    return {"id": p.id, "kind": p.kind, "label": p.label, "lat": p.lat, "lon": p.lon}
