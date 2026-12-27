"""The scan-and-match report: a page to read and a CSV with every photo."""

import csv
import html
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .config import Config
from .geo import distance
from .match import INSIDE, NEAR, NO_GPS, NONE, PRIVATE, SURE, UNCLEAR, VISIT, Match
from .places import Index, Place

LABELS = {
    INSIDE: "Inside a place's outline",
    NEAR: "Near one clear place",
    VISIT: "Settled by other photos of the visit",
    UNCLEAR: "Unclear: you choose between places",
    NONE: "No place nearby",
    NO_GPS: "No position",
    PRIVATE: "In a private zone",
}


def by_place(matches: list[Match]) -> list[tuple[Place, list[Match]]]:
    groups = defaultdict(list)
    for m in matches:
        if m.status in SURE:
            groups[m.best.place.id].append(m)
    return sorted(((g[0].best.place, g) for g in groups.values()), key=lambda x: -len(x[1]))


def neighbour_stats(places: list[Place]) -> list[tuple[str, int, int, int]]:
    """(kind, places, with an outline, with another harbour-like place within 300 m)."""
    main = [p for p in places if p.kind in ("marina", "harbour", "anchorage")]
    index, rows = Index(main), defaultdict(lambda: [0, 0, 0])
    for p in main:
        r = rows[p.kind]
        r[0] += 1
        r[1] += p.outline is not None
        r[2] += any(q is not p and distance(p.lat, p.lon, q.lat, q.lon) <= 300
                    for q in index.within_box(p.lat, p.lon, 300))
    return [(k, *v) for k, v in sorted(rows.items())]


def point_distances(matches: list[Match], kind: str) -> list[float]:
    """Distances of photos whose best place is of this kind and matched by its point."""
    return [m.best.distance_m for m in matches
            if m.best and m.best.place.kind == kind and m.best.place.outline is None]


def summary(matches: list[Match]) -> str:
    n = Counter(m.status for m in matches)
    lines = [f"{len(matches)} photos"]
    lines += [f"  {n[s]:>7}  {LABELS[s]}" for s in LABELS if n[s]]
    sure = [m for m in matches if m.status in SURE]
    lines.append(f"  {sum(m.photo.people > 0 for m in sure):>7}  of the matched photos have people in them")
    kinds = Counter(m.best.place.kind for m in sure)
    lines.append("Matched by type: " + (", ".join(f"{k} {c}" for k, c in kinds.most_common()) or "none"))
    return "\n".join(lines)


def write(folder: Path, matches: list[Match], near_places: list[Place], cfg: Config, immich_url: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    write_csv(folder / "matches.csv", matches, immich_url)
    page = folder / "report.html"
    page.write_text(render(matches, near_places, cfg, immich_url), encoding="utf-8")
    return page


def cell(s: str | None) -> str:
    """Text a spreadsheet will not run as a formula."""
    s = s or ""
    return "'" + s if s[:1] in "=+-@\t\r" and s else s


def write_csv(path: Path, matches: list[Match], immich_url: str) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["taken_at", "file", "status", "visit", "place_id", "place", "kind", "distance_m",
                    "other_options", "people", "lat", "lon", "immich"])
        for m in matches:
            b = m.best
            w.writerow([m.photo.taken_at, cell(m.photo.filename), m.status, m.visit or "",
                        b.place.id if b else "", cell(b.place.label) if b else "", b.place.kind if b else "",
                        round(b.distance_m) if b else "",
                        cell("; ".join(f"{c.place.label} ({c.place.kind}, {c.distance_m:.0f} m)"
                                       for c in m.candidates[1:4])),
                        m.photo.people, m.photo.lat, m.photo.lon, f"{immich_url}/photos/{m.photo.id}"])


def table(head: list[str], rows: list[list[str]]) -> str:
    """Rows hold ready HTML; escape text with esc() first."""
    if not rows:
        return "<p>None.</p>"
    return ("<table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")


esc = html.escape


def place_link(p: Place) -> str:
    return (f'<a href="https://www.openstreetmap.org/?mlat={p.lat}&amp;mlon={p.lon}#map=16/{p.lat}/{p.lon}"'
            f' rel="noreferrer">{esc(p.label)}</a>')


def render(matches: list[Match], near_places: list[Place], cfg: Config, immich_url: str) -> str:
    n = Counter(m.status for m in matches)

    def photo_links(ms: list[Match]) -> str:
        step = max(1, len(ms) // 3)
        return " ".join(f'<a href="{esc(immich_url)}/photos/{quote(m.photo.id)}" rel="noreferrer">{i}</a>'
                        for i, m in enumerate(ms[::step][:3], 1))

    places = [[place_link(p), esc(p.kind), str(len(g)), str(len({m.visit for m in g})),
               str(len({m.photo.taken_at[:10] for m in g})), str(sum(m.photo.people > 0 for m in g)),
               f"{sorted(m.best.distance_m for m in g)[len(g) // 2]:.0f} m", photo_links(g)]
              for p, g in by_place(matches)]

    pairs = defaultdict(list)
    for m in matches:
        if m.status == UNCLEAR:
            pairs[tuple(sorted(c.place.id for c in m.candidates[:2]))].append(m)
    unclear = [[" or ".join(f"{place_link(c.place)} ({esc(c.place.kind)}, {c.distance_m:.0f} m)"
                            for c in g[0].candidates[:3]), str(len(g)), photo_links(g)]
               for g in sorted(pairs.values(), key=len, reverse=True)]

    steps = (50, 100, 200, 300, 400, 500)
    dist = []
    for kind, k in cfg.auto.items():
        ds = point_distances(matches, kind)
        dist.append([esc(kind), f"{k.radius_m:.0f} m"]
                    + [str(sum(d <= s for d in ds)) if s <= k.radius_m else "" for s in steps])

    stats = [[esc(k), str(t), f"{o / t:.0%}", f"{c / t:.0%}"] for k, t, o, c in neighbour_stats(near_places)]

    return f"""<!DOCTYPE html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Immich photos and mivport places</title>
<style>
:root {{ color-scheme: light dark }}
body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 70rem; margin: 2rem auto; padding: 0 1rem }}
table {{ border-collapse: collapse; display: block; overflow-x: auto }}
th, td {{ text-align: left; padding: .3rem .8rem .3rem 0; border-bottom: 1px solid #8886; vertical-align: top }}
h2 {{ margin-top: 2.5rem }}
</style>
<h1>Immich photos and mivport places</h1>
<p>Made {datetime.now():%Y-%m-%d %H:%M}. Nothing has been uploaded. Every photo is listed in matches.csv.</p>
{table(["Result", "Photos"], [[esc(LABELS[s]), str(n[s])] for s in LABELS])}
<h2>Matched places</h2>
<p>A place with photos on very many days may be your home port, or your home. For a home, add a private zone.</p>
{table(["Place", "Type", "Photos", "Visits", "Days", "With people", "Typical distance", "Examples"], places)}
<h2>Unclear</h2>
{table(["Options", "Photos", "Examples"], unclear)}
<h2>Would a smaller distance do?</h2>
<p>Photos matched to a place without an outline, counted by how close they are.</p>
{table(["Type", "Limit now"] + [f"within {s} m" for s in steps], dist)}
<h2>Places around your photos</h2>
<p>Places within 5 km of a photo.</p>
{table(["Type", "Places", "With an outline", "Another within 300 m"], stats)}
<p>Places © OpenStreetMap contributors (ODbL); © mivport contributors (ODbL)</p>
</html>
"""
