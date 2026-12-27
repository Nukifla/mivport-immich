"""The review page. Listens on this computer only.

Photos come through here so the Immich key stays out of the browser. Other
websites open in the same browser must not reach it: the Host header is
checked (DNS rebinding), and changes need JSON from our own origin.
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from .account import Account
from .config import ConfigError, Kind
from .immich import ImmichError
from .library import InputError, Library
from .places import MivportError
from .upload import Uploader

STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/map.js": ("map.js", "text/javascript"), "/place.js": ("place.js", "text/javascript"),
          "/upload.js": ("upload.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
          "/vendor/icons.js": ("vendor/icons.js", "text/javascript"),  # copied from mivport-client
          "/vendor/maplibre-gl.css": ("vendor/maplibre-gl.css", "text/css"),
          "/vendor/maplibre-gl-csp.js": ("vendor/maplibre-gl-csp.js", "text/javascript"),
          "/vendor/maplibre-gl-csp-worker.js": ("vendor/maplibre-gl-csp-worker.js", "text/javascript")}
MAP_HOST = "https://tiles.openfreemap.org"
MAX_BODY = 5 << 20


def make_server(lib: Library, account: Account, port: int) -> ThreadingHTTPServer:
    lock = lib.lock
    uploader = Uploader(lib, account)

    def change(path: str, b: dict) -> dict:
        """Do one change. Returns the new state when more than the given photos may have changed."""
        match path:
            case "/api/choose":
                lib.choose(b["ids"], b.get("state"), b.get("place"), b.get("caption"))
                return {}
            case "/api/kinds":
                lib.set_kinds({n: Kind(k["mode"], float(k["radius_m"])) for n, k in b["kinds"].items()})
            case "/api/hide":
                lib.hide(b["place"], bool(b["hide"]))
            case "/api/zones/add":
                lib.add_zone(b["photo"], b["name"], float(b["radius_m"]))
            case "/api/zones/remove":
                lib.remove_zone(int(b["n"]))
            case "/api/refresh":
                lib.refresh_place(b["place"])
            case "/api/scan":
                try:
                    lib.progress = "Connecting to Immich"
                    lib.scan(lambda n: setattr(lib, "progress", f"Reading photo details from Immich: {n}"))
                    lib.progress = "Getting the places from mivport"
                    lib.load(lambda n, total: setattr(lib, "progress", f"Getting the outlines of places: {n} of {total}"))
                finally:
                    lib.progress = ""
            case _:
                raise InputError("no such action")
        return lib.state()

    def remote(path: str, b: dict) -> dict:
        """Talk to mivport, or try an Immich login. Without the lock, so a slow answer holds nothing up."""
        match path:
            case "/api/immich":
                lib.connect(b["url"], b["key"])
            case "/api/mivport":
                status, data = account.call(b["method"], b["path"], b.get("body"))
                if b["method"] == "DELETE" and b["path"].startswith("/v1/photos/") and status in (204, 404):
                    uploader.forget(b["path"].rsplit("/", 1)[1])
                return {"status": status, "data": data}
            case "/api/login/start":
                return account.login_start()
            case "/api/login/poll":
                return {"done": account.login_poll()}
            case "/api/logout":
                uploader.pause()
                account.logout()
            case "/api/recheck":
                with lock:
                    changed = lib.load()
                gone = uploader.recheck()
                with lock:
                    return lib.state() | {"changed": changed, "gone": gone}
            case "/api/upload/start":
                uploader.start(int(b["count"]), bool(b["position"]), bool(b["taken"]), b.get("places"))
            case "/api/upload/resume":
                uploader.resume()
            case "/api/upload/pause":
                uploader.pause()
            case "/api/upload/cancel":
                uploader.cancel()
            case "/api/upload/remove":
                uploader.remove(b.get("photo"), b.get("batch"))
                with lock:
                    return lib.state()
            case _:
                raise InputError("no such action")
        return {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def send(self, status: int, body: bytes, kind: str, cache: str = "no-store", close: bool = False) -> None:
            self.send_response(status)
            for k, v in {
                "Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": cache,
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                           f"img-src 'self' data: blob:; connect-src 'self' {MAP_HOST}; "
                                           "worker-src 'self'; base-uri 'none'; "
                                           "form-action 'none'; frame-ancestors 'none'",
            }.items():
                self.send_header(k, v)
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def json(self, status: int, data: dict | list) -> None:
            self.send(status, json.dumps(data).encode(), "application/json")

        def refuse(self, status: int, text: str) -> None:
            # Closing, as the body may be unread.
            self.send(status, json.dumps({"error": text}).encode(), "application/json", close=True)

        def own_host(self) -> bool:
            port = self.server.server_address[1]
            return self.headers.get("Host") in (f"localhost:{port}", f"127.0.0.1:{port}")

        def do_GET(self):
            if not self.own_host():
                return self.refuse(403, "wrong host")
            url = urlsplit(self.path)
            try:
                if url.path == "/favicon.ico":
                    return self.send(200, b"", "image/x-icon", "max-age=86400")
                if url.path in STATIC:
                    name, kind = STATIC[url.path]
                    return self.send(200, files(__package__).joinpath("web", name).read_bytes(),
                                     kind + "; charset=utf-8")
                if url.path == "/api/state":
                    with lock:
                        state = lib.state()
                    return self.json(200, state)
                if url.path == "/api/progress":
                    return self.json(200, {"text": lib.progress})
                if url.path == "/api/upload":
                    return self.json(200, uploader.status())
                if url.path == "/api/nearby":
                    with lock:
                        near = lib.nearby(parse_qs(url.query).get("photo", [""])[0])
                    return self.json(200, near)
                if url.path == "/api/outlines":
                    with lock:
                        shapes = lib.outlines(parse_qs(url.query).get("place", []))
                    return self.json(200, shapes)
                if url.path.startswith("/media/"):
                    return self.send(200, account.image(url.path.removeprefix("/media/")), "image/jpeg",
                                     "private, max-age=86400")
                parts = url.path.split("/")  # /photo/<size>/<id>
                if len(parts) == 4 and parts[1] == "photo" and parts[2] in ("thumbnail", "preview"):
                    if parts[3] not in lib.by_photo:
                        return self.refuse(404, "no such photo")
                    data, kind = lib.immich.thumbnail(parts[3], parts[2])
                    return self.send(200, data, kind, "private, max-age=86400")
                self.refuse(404, "not found")
            except (InputError, ImmichError, MivportError) as e:
                self.refuse(400 if isinstance(e, InputError) else 502, str(e))

        def do_POST(self):
            origin = self.headers.get("Origin")
            if (not self.own_host() or self.headers.get("Content-Type") != "application/json"
                    or origin != f"http://{self.headers.get('Host')}"):
                return self.refuse(403, "refused")
            try:
                n = int(self.headers.get("Content-Length", ""))
                if not 0 < n <= MAX_BODY:
                    return self.refuse(413, "too large")
                body = json.loads(self.rfile.read(n))
                if self.path.startswith(("/api/mivport", "/api/log", "/api/upload/", "/api/recheck", "/api/immich")):
                    out = remote(self.path, body)
                else:
                    with lock:
                        out = change(self.path, body)
                self.json(200, out)
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                self.refuse(400, f"bad request: {e!r}")
            except (InputError, ConfigError) as e:
                self.refuse(400, str(e))
            except (ImmichError, MivportError) as e:
                self.refuse(502, str(e))

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
