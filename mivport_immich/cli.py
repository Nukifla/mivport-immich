"""mivport-immich scan | report | review"""

import argparse
import sys
from pathlib import Path

from . import config, report
from .account import Account
from .immich import Immich, ImmichError
from .library import Library
from .places import MivportError
from .server import make_server


def counter(what: str):
    return lambda n, total=None: print(f"\r  {what} {n}" + (f"/{total}" if total else ""), end="", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(prog="mivport-immich", description="Match Immich photos to mivport places.")
    ap.add_argument("command", choices=["scan", "report", "review"],
                    help="scan: read Immich, then report. report: match again. review: open the review page")
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="folder with config.toml and .env")
    ap.add_argument("--port", type=int, default=8765, help="port of the review page (default 8765)")
    args = ap.parse_args()
    try:
        url, key = config.immich_login(args.root)
        lib = Library(args.root, Immich(url, key))
        if args.command == "scan" or not lib.store.photos():
            print("Reading photo details from Immich")
            lib.scan(counter("photos"))
            print()
        print("Loading mivport places")
        lib.load(counter("outlines"))
        print()
        if args.command == "review":
            serve(lib, Account(lib.cfg.mivport_url, args.root / "data" / "mivport.json"), args.port)
            return
        page = report.write(args.root / "data", lib.matches, lib.near_photos(), lib.cfg, url)
        print(report.summary(lib.matches))
        print(f"\nReport: {page}\nAll photos: {page.with_name('matches.csv')}")
    except (config.ConfigError, ImmichError, MivportError) as e:
        sys.exit(f"Error: {e}")


def serve(lib: Library, account: Account, port: int) -> None:
    try:
        server = make_server(lib, account, port)
    except OSError as e:
        sys.exit(f"Error: cannot use port {port} ({e.strerror}); try --port")
    print(f"Review page: http://localhost:{port}  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
