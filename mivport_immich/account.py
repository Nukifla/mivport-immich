"""The user's mivport account: log in with a code, and pass calls on for the review page.

The token stays in data/mivport.json (readable only by the user) and never
reaches the browser. Only the calls the page needs are passed on.
"""

import json
import os
import re
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from .places import MivportError

CLIENT = "mivport-immich"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PLACE = rf"(?:{UUID}|osm:[nwr]\d+)"
ALLOWED = {
    "GET": rf"/v1/(?:me|kinds|attrs|places/{PLACE}(?:/history|/reviews|/photos)?"
           r"|places\?bbox=[-\d.]+(?:,[-\d.]+){3}&kind=[a-z0-9_,]+&limit=\d+)",
    "PUT": rf"/v1/places/{PLACE}/review",
    "DELETE": rf"/v1/(?:reviews|photos)/{UUID}",
    "POST": rf"/v1/(?:edits|places/{UUID}/revert|removal-requests(?:/{UUID}/decision)?)",
}
IMAGE = rf"photos/{UUID}/(?:view|thumb)\.jpg"


class Account:
    def __init__(self, url: str, path: Path, transport: httpx.BaseTransport | None = None):
        self.url, self.path = url, path
        # Redirects are not followed, so the token only ever goes to this server.
        self.http = httpx.Client(base_url=url, headers={"User-Agent": CLIENT}, timeout=30, transport=transport)
        self.token: str | None = None
        self.device_code: str | None = None
        try:
            saved = json.loads(path.read_text())
            if saved["url"] == url:  # a token for the dev server is no use on the live one
                self.token = saved["token"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _send(self, method: str, path: str, body=None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            return self.http.request(method, path, headers=headers, json=body)
        except httpx.HTTPError as e:
            raise MivportError(f"cannot reach mivport: {e}") from e

    def call(self, method: str, path: str, body=None) -> tuple[int, dict | list | None]:
        """One allowed API call: (status, answer)."""
        if not re.fullmatch(ALLOWED.get(method, "(?!)"), path):
            raise MivportError(f"{method} {path} is not available here")
        r = self._send(method, path, body)
        if r.status_code == 401 and self.token:
            self._keep(None)
        try:
            return r.status_code, r.json() if r.content else None
        except ValueError as e:
            raise MivportError(f"{path}: HTTP {r.status_code}, not JSON") from e

    def upload(self, place_id: str, view: bytes, thumb: bytes, fields: dict[str, str]) -> tuple[int, dict | None]:
        if not re.fullmatch(PLACE, place_id):
            raise MivportError(f"bad place id {place_id!r}")
        try:
            r = self.http.post(f"/v1/places/{place_id}/photos", headers={"Authorization": f"Bearer {self.token}"}, data=fields,
                               files={"view": ("view.jpg", view, "image/jpeg"), "thumb": ("thumb.jpg", thumb, "image/jpeg")},
                               timeout=120)
            return r.status_code, r.json() if r.content else None
        except httpx.HTTPError as e:
            raise MivportError(f"cannot reach mivport: {e}") from e
        except ValueError:
            return r.status_code, None

    def image(self, name: str) -> bytes:
        if not re.fullmatch(IMAGE, name):
            raise MivportError("no such photo")
        r = self._send("GET", f"/media/{name}")
        if r.status_code != 200:
            raise MivportError(f"photo: HTTP {r.status_code}")
        return r.content

    def login_start(self) -> dict:
        r = self._send("POST", "/v1/auth/device", {"client": CLIENT})
        if r.status_code != 200:
            raise MivportError(r.json().get("error", f"HTTP {r.status_code}"))
        d = r.json()
        self.device_code = d["device_code"]
        page = d["verification_uri"]
        if not urlsplit(page).scheme:
            page = self.url + page
        return {"code": d["user_code"], "page": f"{page}?code={quote(d['user_code'])}", "interval": d["interval"]}

    def login_poll(self) -> bool:
        """True once the user has approved the code."""
        if not self.device_code:
            raise MivportError("start logging in first")
        r = self._send("POST", "/v1/auth/device/token", {"device_code": self.device_code})
        if r.status_code == 428:
            return False
        self.device_code = None
        if r.status_code != 200:
            raise MivportError("The code has expired. Log in again.")
        self._keep(r.json()["token"])
        return True

    def logout(self) -> None:
        if self.token:
            self._send("DELETE", "/v1/auth/token")
        self._keep(None)

    def _keep(self, token: str | None) -> None:
        self.token = token
        if token is None:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"url": self.url, "token": token}, f)
