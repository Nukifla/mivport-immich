"""SQLite: the photos found in Immich, and place outlines already fetched."""

import json
import sqlite3
import time
from dataclasses import astuple, dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class Photo:
    id: str
    taken_at: str  # UTC, ISO 8601
    filename: str
    lat: float | None
    lon: float | None
    people: int  # faces Immich grouped into a person, named or not
    width: int | None
    height: int | None


@dataclass(frozen=True)
class Choice:
    """What the user decided about one photo. Kept when Immich is scanned again."""
    state: str = ""  # "", "pick" or "skip"
    place: dict | None = None  # copy of the place, so it stays when settings change
    place_by_user: bool = False  # False: the suggestion at the time it was picked
    caption: str = ""


COLS = [f.name for f in fields(Photo)]


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)  # callers hold a lock
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS photo (
              id TEXT PRIMARY KEY, taken_at TEXT NOT NULL, filename TEXT NOT NULL,
              lat REAL, lon REAL, people INTEGER NOT NULL, width INTEGER, height INTEGER);
            CREATE TABLE IF NOT EXISTS outline (
              place_id TEXT PRIMARY KEY, geometry TEXT, fetched_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS choice (
              photo_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK (state IN ('', 'pick', 'skip')),
              place TEXT, place_by_user INTEGER NOT NULL, caption TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS upload (
              photo_id TEXT NOT NULL, target TEXT NOT NULL,  -- target: the mivport server
              status TEXT NOT NULL CHECK (status IN ('queued', 'done', 'failed')),
              batch REAL NOT NULL,            -- when its upload was started
              position INTEGER NOT NULL, taken INTEGER NOT NULL,  -- whether to publish these
              sent INTEGER NOT NULL DEFAULT 0,  -- it may have arrived
              ours INTEGER NOT NULL DEFAULT 1,  -- 0: was on mivport before
              mivport_id TEXT, error TEXT,
              PRIMARY KEY (photo_id, target));
            CREATE TABLE IF NOT EXISTS hidden_place (place_id TEXT PRIMARY KEY, label TEXT NOT NULL);
        """)

    def replace_photos(self, photos: list[Photo]) -> None:
        """Swap in a complete scan, so photos gone from Immich go here too."""
        with self.db:
            self.db.execute("DELETE FROM photo")
            self.db.executemany(
                f"INSERT OR REPLACE INTO photo ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",
                [astuple(p) for p in photos])

    def photos(self) -> list[Photo]:
        return [Photo(*r) for r in self.db.execute(f"SELECT {','.join(COLS)} FROM photo ORDER BY taken_at, id")]

    def outlines(self, max_age_days: float = 30) -> dict[str, dict | None]:
        rows = self.db.execute("SELECT place_id, geometry FROM outline WHERE fetched_at > ?",
                               (time.time() - max_age_days * 86400,))
        return {pid: json.loads(g) if g else None for pid, g in rows}

    def save_outline(self, place_id: str, geometry: dict | None) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO outline VALUES (?, ?, ?)",
                            (place_id, json.dumps(geometry) if geometry else None, time.time()))

    def forget_outlines(self, place_ids: set[str]) -> None:
        with self.db:
            self.db.executemany("DELETE FROM outline WHERE place_id = ?", [(i,) for i in place_ids])

    def choices(self) -> dict[str, Choice]:
        rows = self.db.execute("SELECT photo_id, state, place, place_by_user, caption FROM choice")
        return {i: Choice(s, json.loads(p) if p else None, bool(u), c) for i, s, p, u, c in rows}

    def save_choices(self, choices: dict[str, Choice]) -> None:
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO choice VALUES (?, ?, ?, ?, ?)", [
                (i, c.state, json.dumps(c.place) if c.place else None, c.place_by_user, c.caption)
                for i, c in choices.items()])

    def hidden(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT place_id, label FROM hidden_place ORDER BY label"))

    def hide(self, place_id: str, label: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO hidden_place VALUES (?, ?)", (place_id, label))

    def unhide(self, place_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM hidden_place WHERE place_id = ?", (place_id,))
