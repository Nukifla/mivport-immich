"""Reads photo details from Immich. Never writes.

Uses the search `filter` and `cursor` fields, which exist from v3.2.
"""

from collections.abc import Callable

import httpx

from .store import Photo

MIN_VERSION = (3, 2)
PERMISSIONS = ("asset.read", "asset.view", "asset.download", "user.read")


class ImmichError(Exception):
    pass


class Immich:
    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None):
        self.url, self.key = url, key
        # Redirects are not followed, so the key only ever goes to this server.
        self.http = httpx.Client(base_url=url + "/api", headers={"x-api-key": key, "User-Agent": "mivport-immich"},
                                 timeout=60, transport=transport)

    def _json(self, method: str, path: str, **kw):
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise ImmichError(f"cannot reach Immich: {e}") from e
        if r.status_code == 401:
            raise ImmichError("Immich refused the API key (401)")
        if r.status_code == 403:
            raise ImmichError(f"the API key lacks a permission for {path} (403); it needs asset.read and user.read")
        if r.is_redirect:
            raise ImmichError(f"{self.url} sends visitors on to {r.headers.get('location')}; use that address")
        if r.status_code != 200:
            raise ImmichError(f"{method} {path}: HTTP {r.status_code} {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise ImmichError(f"{path} did not return JSON; is this the address of Immich?") from e

    def check(self) -> None:
        """Can the address and key be used for everything needed here?"""
        self.version()
        has = self._json("GET", "/api-keys/me")["permissions"]
        missing = [p for p in PERMISSIONS if p not in has and "all" not in has]
        if missing:
            raise ImmichError(f"The API key lacks these permissions: {', '.join(missing)}")

    def version(self) -> str:
        v = self._json("GET", "/server/version")
        if (v["major"], v["minor"]) < MIN_VERSION:
            raise ImmichError(f"Immich {v['major']}.{v['minor']} is too old; 3.2 or newer is needed")
        return f"{v['major']}.{v['minor']}.{v['patch']}"

    def thumbnail(self, asset_id: str, size: str) -> tuple[bytes, str]:
        """The picture as Immich shows it (upright, with edits): size is thumbnail or preview."""
        try:
            r = self.http.get(f"/assets/{asset_id}/thumbnail", params={"size": size, "edited": "true"})
        except httpx.HTTPError as e:
            raise ImmichError(f"cannot reach Immich: {e}") from e
        kind = r.headers.get("content-type", "")
        if r.status_code != 200 or not kind.startswith("image/"):
            raise ImmichError(f"no {size} for {asset_id}: HTTP {r.status_code}")
        return r.content, kind

    def original(self, asset_id: str) -> bytes:
        try:
            r = self.http.get(f"/assets/{asset_id}/original", params={"edited": "true"}, timeout=300)
        except httpx.HTTPError as e:
            raise ImmichError(f"cannot reach Immich: {e}") from e
        if r.status_code == 403:
            raise ImmichError("the API key lacks asset.download, needed for this photo")
        if r.status_code != 200:
            raise ImmichError(f"no original: HTTP {r.status_code}")
        return r.content

    def scan(self, progress: Callable[[int], None] = lambda n: None) -> list[Photo]:
        """All of the user's own timeline photos."""
        me = self._json("GET", "/users/me")["id"]
        body = {
            "filter": {"type": {"eq": "IMAGE"}, "visibility": {"eq": "timeline"}, "trashedAt": {"eq": None}},
            "size": 1000, "withExif": True, "withPeople": True,
        }
        found: dict[str, Photo] = {}
        seen = set()
        while True:
            page = self._json("POST", "/search/metadata", json=body)["assets"]
            for a in page["items"]:
                # Checked here too: the photos must be the user's own.
                if (a["ownerId"] == me and a["type"] == "IMAGE" and not a["isTrashed"]
                        and a["visibility"] == "timeline"):
                    found[a["id"]] = to_photo(a)
            progress(len(found))
            cursor = page.get("nextCursor")
            if not cursor:
                return list(found.values())
            if cursor in seen:
                raise ImmichError("Immich returned the same page twice; stopping")
            seen.add(cursor)
            body["cursor"] = cursor


def to_photo(a: dict) -> Photo:
    exif = a.get("exifInfo") or {}
    lat, lon = exif.get("latitude"), exif.get("longitude")
    # 0,0 is what some cameras write without a fix.
    if lat is None or lon is None or (lat == 0 and lon == 0) or abs(lat) > 90 or abs(lon) > 180:
        lat = lon = None
    return Photo(a["id"], a["fileCreatedAt"], a["originalFileName"], lat, lon,
                 len(a.get("people") or []), a.get("width"), a.get("height"))
