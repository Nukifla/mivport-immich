"""Decides which place each photo belongs to."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import shapely

from .config import Config
from .geo import distance, local
from .places import MAX_REACH_M, Index, Place
from .store import Photo

INSIDE, NEAR, VISIT, UNCLEAR, NONE, NO_GPS, PRIVATE = (
    "inside", "near", "visit", "unclear", "none", "no_gps", "private")
SURE = (INSIDE, NEAR, VISIT)

# The best place must beat the next by this share of its allowed distance.
CLEAR_LEAD = 0.25
# Of two outlines around a photo, the smaller wins if it is under this share of the larger.
MUCH_SMALLER = 0.5
VISIT_GAP = timedelta(hours=12)
VISIT_MOVE_M = 1000


@dataclass
class Candidate:
    place: Place
    distance_m: float  # 0 inside the outline
    score: float  # distance as a share of what is allowed: 0 best, 1 the limit
    area_m2: float | None = None  # set when the photo is inside the outline
    doubled: bool = False  # another candidate is the same place, or a more exact one


@dataclass
class Match:
    photo: Photo
    status: str
    candidates: list[Candidate] = field(default_factory=list)  # best first
    visit: int | None = None

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None


def candidates(lat: float, lon: float, index: Index, cfg: Config) -> list[Candidate]:
    out = []
    here = shapely.Point(0, 0)
    for p in index.within_box(lat, lon, MAX_REACH_M):
        kind = cfg.auto.get(p.kind)
        if kind is None:
            continue
        if p.outline is not None:
            g = local(p.outline, lat, lon)
            d, limit = g.distance(here), cfg.outline_margin_m
            area = g.area if d == 0 and g.area > 0 else None
        else:
            d, limit, area = distance(lat, lon, p.lat, p.lon), kind.radius_m, None
        if d <= limit:
            out.append(Candidate(p, d, d / limit if limit else 0.0, area))
    for c in out:
        c.doubled = any(is_doubled(c, d) for d in out if d is not c)
    # A buoy only counts when nothing bigger matches.
    out.sort(key=lambda c: (c.place.kind == "mooring", c.doubled, c.area_m2 is None, c.area_m2 or 0, c.score, c.place.id))
    return out


def is_doubled(c: Candidate, d: Candidate) -> bool:
    """Whether d makes c needless: c is a harbour around marina d, or both are one place drawn twice in OSM."""
    a, b = c.place, d.place
    if a.outline is None or b.outline is None or abs(c.score - d.score) >= CLEAR_LEAD or not covers(a, b):
        return False
    if b.outline.area < MUCH_SMALLER * a.outline.area:
        return c.area_m2 is None or d.area_m2 is not None  # not when the photo is inside c only
    # Keep the one mivport already has as its own place, else the first id.
    return (a.kind, a.name) == (b.kind, b.name) and covers(b, a) and (
        (a.id.startswith("osm:"), a.id) > (b.id.startswith("osm:"), b.id))


def covers(a: Place, b: Place) -> bool:
    return b.outline.area > 0 and a.outline.intersection(b.outline).area >= 0.9 * b.outline.area


def judge(cands: list[Candidate]) -> str:
    if not cands:
        return NONE
    best = cands[0]
    rivals = [c for c in cands[1:] if c.place.kind != "mooring" and not c.doubled]
    if best.area_m2 is not None:
        same = [c for c in rivals if c.area_m2 is not None and best.area_m2 > MUCH_SMALLER * c.area_m2]
        return UNCLEAR if same else INSIDE
    if best.place.kind == "mooring":
        return NEAR
    return UNCLEAR if any(c.score - best.score < CLEAR_LEAD for c in rivals) else NEAR


def match_all(photos: list[Photo], index: Index, cfg: Config) -> list[Match]:
    out = []
    for p in sorted(photos, key=lambda p: (when(p), p.id)):
        if p.lat is None or p.lon is None:
            out.append(Match(p, NO_GPS))
        elif any(distance(p.lat, p.lon, z.lat, z.lon) <= z.radius_m for z in cfg.zones):
            out.append(Match(p, PRIVATE))
        else:
            c = candidates(p.lat, p.lon, index, cfg)
            out.append(Match(p, judge(c), c))
    for visit in number_visits(out):
        settle(visit)
    return out


def when(p: Photo) -> datetime:
    return datetime.fromisoformat(p.taken_at)


def number_visits(matches: list[Match]) -> list[list[Match]]:
    """Splits matched photos (in time order) at every long pause or move."""
    visits: list[list[Match]] = []
    last: Photo | None = None
    for m in matches:
        if m.status in (NO_GPS, PRIVATE):
            continue
        p = m.photo
        if (last is None or when(p) - when(last) > VISIT_GAP
                or distance(last.lat, last.lon, p.lat, p.lon) > VISIT_MOVE_M):
            visits.append([])
        visits[-1].append(m)
        m.visit = len(visits)
        last = p
    return visits


def settle(visit: list[Match]) -> None:
    """Unclear photos follow the clear ones of the same visit, if it is one of their own options."""
    votes = Counter(m.best.place.id for m in visit if m.status in (INSIDE, NEAR))
    for m in visit:
        if m.status != UNCLEAR:
            continue
        options = [c for c in m.candidates if votes[c.place.id]]
        if options:
            pick = max(options, key=lambda c: votes[c.place.id])
            m.candidates.remove(pick)
            m.candidates.insert(0, pick)
            m.status = VISIT
