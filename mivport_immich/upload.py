"""Uploads picked photos to mivport, one at a time, from a queue in SQLite.

The queue survives a restart but then waits for the user to continue it.
A photo is sent at most once per mivport server: prepared files are kept
until the upload is confirmed, so a retry sends the same bytes, and before
each upload the place is checked for a photo of ours taken at that moment.
"""

import shutil
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .account import Account
from .images import VIEW, ImageError, long_edge, prepare
from .immich import ImmichError
from .library import InputError, Library
from .places import MivportError
from .store import Photo


class Stop(Exception):
    """Pause the queue; the text says why."""


class Uploader:
    retry_s = 10  # after a failure that may pass
    limit_s = 300  # between tries while mivport's hourly limit is reached

    def __init__(self, lib: Library, account: Account):
        self.lib, self.account, self.db, self.target = lib, account, lib.store.db, account.url
        self.folder = lib.root / "data" / "upload"
        self.thread: threading.Thread | None = None
        self.pausing = threading.Event()
        self.message = ""

    # ---- called by the page; each takes the library's lock itself ----

    def start(self, count: int, position: bool, taken: bool, places: list[str] | None = None) -> None:
        """Queue the oldest picked photos; only those of the given places, if any are given."""
        if count < 1:
            raise InputError("Choose how many photos to upload.")
        if not self.account.token:
            raise InputError("Log in to mivport first.")
        with self.lib.lock:
            ready = [p for p, place in self.lib.ready() if places is None or place["id"] in places][:count]
            if not ready:
                raise InputError("There are no picked photos to upload.")
            now = time.time()
            with self.db:
                self.db.executemany(
                    "INSERT OR REPLACE INTO upload (photo_id, target, status, batch, position, taken) VALUES (?, ?, 'queued', ?, ?, ?)",
                    [(p.id, self.target, now, position, taken) for p in ready])
        self.resume()

    def resume(self) -> None:
        with self.lib.lock:
            if self.thread and self.thread.is_alive():
                if self.pausing.is_set():
                    raise InputError("Still finishing the last photo; try again in a moment.")
                return
            self.pausing.clear()
            self.message = ""
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def pause(self) -> None:
        self.pausing.set()

    def cancel(self) -> None:
        """Take what is still waiting out of the queue. The photos stay picked."""
        self.pause()
        with self.lib.lock, self.db:
            self.db.execute("DELETE FROM upload WHERE target = ? AND status = 'queued'", (self.target,))

    def status(self) -> dict:
        with self.lib.lock:
            rows = self.db.execute("SELECT photo_id, status, batch, ours, error FROM upload WHERE target = ?",
                                   (self.target,)).fetchall()
            ready = self.lib.ready()
            files = {i: self.lib.by_photo[i].photo.filename for i, s, *_ in rows if s == "failed" and i in self.lib.by_photo}
        n = Counter(r[1] for r in rows)
        batches = Counter(b for _, s, b, ours, _ in rows if s == "done" and ours)
        return {
            "running": bool(self.thread and self.thread.is_alive() and not self.pausing.is_set()), "message": self.message,
            "queued": n["queued"], "done": n["done"],
            "failed": [{"id": i, "file": files.get(i, i), "error": e} for i, s, _, _, e in rows if s == "failed"],
            "photos": {i: s for i, s, *_ in rows},
            "batches": [{"batch": b, "photos": c} for b, c in sorted(batches.items(), reverse=True)],
            "ready": len(ready),
            "picked": [{"place": place["id"], "label": place["label"], "people": p.people > 0} for p, place in ready],
        }

    def remove(self, photo_id: str | None = None, batch: float | None = None) -> int:
        """Delete uploaded photos from mivport; one, or a whole batch. Returns how many."""
        with self.lib.lock:
            rows = self.db.execute("""SELECT photo_id, mivport_id FROM upload
                WHERE target = ? AND status = 'done' AND ours AND (photo_id = ? OR batch = ?)""",
                                   (self.target, photo_id, batch)).fetchall()
        if not rows:
            raise InputError("This photo was not uploaded from here. Remove it under Photos on mivport.")
        for i, mivport_id in rows:
            if not mivport_id:
                raise InputError("This photo's id on mivport is not known. Remove it under Photos on mivport.")
            code, data = self.account.call("DELETE", f"/v1/photos/{mivport_id}")
            if code not in (204, 404):  # 404: already gone
                raise InputError((data or {}).get("error", f"mivport answered {code}"))
            self.forget(mivport_id)
        return len(rows)

    def forget(self, mivport_id: str) -> None:
        """A photo is gone from mivport: it is to be reviewed again."""
        with self.lib.lock:
            for (i,) in self.db.execute("SELECT photo_id FROM upload WHERE mivport_id = ?", (mivport_id,)).fetchall():
                with self.db:
                    self.db.execute("DELETE FROM upload WHERE photo_id = ? AND mivport_id = ?", (i, mivport_id))
                if i in self.lib.by_photo:
                    self.lib.choose([i], state="")

    def recheck(self) -> int:
        """Look whether uploaded photos are still on mivport. Returns how many are gone."""
        with self.lib.lock:
            choices, by_place = self.lib.store.choices(), {}
            for i, mivport_id in self.db.execute("""SELECT photo_id, mivport_id FROM upload
                    WHERE target = ? AND status = 'done' AND mivport_id IS NOT NULL""", (self.target,)):
                if i in choices and choices[i].place:
                    by_place.setdefault(self.lib._now(choices[i].place)["id"], []).append(mivport_id)
        gone = []
        for place_id, ids in by_place.items():
            code, data = self.account.call("GET", f"/v1/places/{place_id}/photos")
            if code == 200:
                there = {p["id"] for p in data["photos"]}
                gone += [i for i in ids if i not in there]
        for i in gone:
            self.forget(i)
        return len(gone)

    # ---- the queue ----

    def _run(self) -> None:
        try:
            me = self._me()
            while not self.pausing.is_set():
                with self.lib.lock:
                    row = self.db.execute("""SELECT photo_id, position, taken, sent FROM upload
                        WHERE target = ? AND status = 'queued' ORDER BY batch, rowid LIMIT 1""", (self.target,)).fetchone()
                if not row:
                    return
                self._one(me, *row)
        except Stop as e:
            self.message = str(e)
        except Exception as e:  # never die silently
            self.message = f"Stopped by an unexpected error: {e!r}"

    def _me(self) -> str:
        code, data = self._mivport(lambda: self.account.call("GET", "/v1/me"))
        return data["username"]

    def _one(self, me: str, photo_id: str, position: int, taken: int, sent: int) -> None:
        # What is true now counts, not what was when it was queued.
        with self.lib.lock:
            found = self.lib.uploadable(photo_id)
        if not found:
            return self._drop(photo_id)
        photo, place, choice = found
        folder = self.folder / quote(photo_id, safe="")
        try:
            view, thumb = self._files(photo, folder)
        except (ImageError, ImmichError) as e:
            return self._set(photo_id, status="failed", error=str(e))
        there = self._already_there(me, photo, place["id"])
        if there:
            return self._done(photo_id, folder, there, ours=bool(sent))
        fields = {"caption": choice.caption} if choice.caption else {}
        if taken:
            fields["taken_at"] = photo.taken_at
        if position and photo.lat is not None:
            fields |= {"lat": str(photo.lat), "lon": str(photo.lon)}
        if self.pausing.is_set():
            return
        self._set(photo_id, sent=1)
        code, data = self._mivport(lambda: self.account.upload(place["id"], view, thumb, fields))
        if code == 201:
            self._done(photo_id, folder, data["id"], ours=True)
        elif code == 409:  # these very bytes are there: an earlier try did arrive
            self._done(photo_id, folder, None, ours=True)
        else:
            self._set(photo_id, status="failed", error=(data or {}).get("error", f"mivport answered {code}"))

    def _files(self, photo: Photo, folder: Path) -> tuple[bytes, bytes]:
        names = folder / "view.jpg", folder / "thumb.jpg"
        if not names[1].exists():  # written last
            view, thumb = prepare(self._picture(photo))
            folder.mkdir(parents=True, exist_ok=True)
            names[0].write_bytes(view)
            tmp = folder / "thumb.tmp"
            tmp.write_bytes(thumb)
            tmp.replace(names[1])
        return names[0].read_bytes(), names[1].read_bytes()

    def _picture(self, photo: Photo) -> bytes:
        """Immich's preview when it is big enough, else the original."""
        preview = self._immich(lambda: self.lib.immich.thumbnail(photo.id, "preview")[0])
        edge = long_edge(preview)
        if edge >= VIEW or edge >= max(photo.width or 0, photo.height or 0):
            return preview
        original = self._immich(lambda: self.lib.immich.original(photo.id))
        try:
            long_edge(original)
            return original
        except ImageError:  # a raw file, say
            return preview

    def _already_there(self, me: str, photo: Photo, place_id: str) -> str | None:
        """The id of a photo of ours on this place, taken at the same moment, that no other photo here became."""
        code, data = self._mivport(lambda: self.account.call("GET", f"/v1/places/{place_id}/photos"))
        if code != 200:
            return None  # the upload itself will say what is wrong
        with self.lib.lock:
            known = {i for (i,) in self.db.execute("SELECT mivport_id FROM upload WHERE target = ?", (self.target,))}
        when = datetime.fromisoformat(photo.taken_at)
        for p in data["photos"]:
            if (p["user"] == me and p["id"] not in known and p.get("taken_at")
                    and abs((datetime.fromisoformat(p["taken_at"]) - when).total_seconds()) < 1):
                return p["id"]
        return None

    def _mivport(self, call):
        """Call mivport, waiting out its hourly limit and short failures."""
        tries = 0
        while True:
            try:
                code, data = call()
            except MivportError as e:
                code, data = 0, {"error": str(e)}
            if code == 401:
                raise Stop("mivport no longer accepts the login. Log in again, then continue.")
            if code == 429:
                self.message = "mivport takes 60 photos an hour. Waiting for the next ones."
                self._wait(self.limit_s)
                self.message = ""
                continue
            if code and code < 500:
                return code, data
            tries += 1
            if tries == 4:
                raise Stop(f"mivport is not working right now: {(data or {}).get('error', code)}")
            self._wait(self.retry_s * tries)

    def _immich(self, call):
        for tries in (1, 2, 3):
            try:
                return call()
            except ImmichError:
                if tries == 3:
                    raise
                self._wait(self.retry_s)

    def _wait(self, seconds: float) -> None:
        if self.pausing.wait(seconds):
            raise Stop("")

    def _set(self, photo_id: str, **values) -> None:
        with self.lib.lock, self.db:
            self.db.execute(f"UPDATE upload SET {', '.join(f'{k} = ?' for k in values)} WHERE photo_id = ? AND target = ?",
                            (*values.values(), photo_id, self.target))

    def _done(self, photo_id: str, folder: Path, mivport_id: str | None, ours: bool) -> None:
        with self.lib.lock, self.db:  # also when it was taken off the queue while being sent
            self.db.execute("""INSERT INTO upload (photo_id, target, status, batch, position, taken, sent, ours, mivport_id)
                VALUES (?, ?, 'done', ?, 0, 0, 1, ?, ?) ON CONFLICT (photo_id, target)
                DO UPDATE SET status = 'done', ours = excluded.ours, mivport_id = excluded.mivport_id, error = NULL""",
                            (photo_id, self.target, time.time(), ours, mivport_id))
        shutil.rmtree(folder, ignore_errors=True)

    def _drop(self, photo_id: str) -> None:
        with self.lib.lock, self.db:
            self.db.execute("DELETE FROM upload WHERE photo_id = ? AND target = ?", (photo_id, self.target))
