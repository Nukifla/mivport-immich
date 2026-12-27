"""mivport-immich [review | scan | report]"""

import argparse
import sys
import webbrowser
from pathlib import Path

from . import config, report
from .account import Account
from .immich import Immich, ImmichError
from .library import Library
from .places import MivportError
from .server import make_server


def counter(what: str):
    return lambda n, total=None: print(f"\r  {what} {n}" + (f"/{total}" if total else ""), end="", flush=True)


def home() -> Path:
    """Where the data folder goes: the project when run from a copy of it, else ~/mivport-immich."""
    project = Path(__file__).parent.parent
    return project if (project / "pyproject.toml").exists() else Path.home() / "mivport-immich"


def main() -> None:
    ap = argparse.ArgumentParser(prog="mivport-immich", description="Match Immich photos to mivport places.")
    ap.add_argument("command", nargs="?", default="review", choices=["review", "scan", "report"],
                    help="review (default): open the review page. scan: read Immich, then report. report: match again")
    ap.add_argument("--root", type=Path, default=home(), help="folder that holds the data folder (default %(default)s)")
    ap.add_argument("--port", type=int, default=8765, help="port of the review page (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the page by itself")
    args = ap.parse_args()
    try:
        login = config.immich_login(args.root)
        lib = Library(args.root, Immich(*login) if login else None)
        if args.command == "review":
            if lib.store.photos():  # else the page starts with setting up
                print("Loading mivport places")
                lib.load(counter("outlines"))
                print()
            serve(lib, Account(lib.cfg.mivport_url, args.root / "data" / "mivport.json"), args.port, not args.no_browser)
            return
        if not login:
            sys.exit("Error: connect to Immich first. Run mivport-immich without a command and fill in the page.")
        if args.command == "scan" or not lib.store.photos():
            print("Reading photo details from Immich")
            lib.scan(counter("photos"))
            print()
        print("Loading mivport places")
        lib.load(counter("outlines"))
        print()
        page = report.write(args.root / "data", lib.matches, lib.near_photos(), lib.cfg, login[0])
        print(report.summary(lib.matches))
        print(f"\nReport: {page}\nAll photos: {page.with_name('matches.csv')}")
    except (config.ConfigError, ImmichError, MivportError) as e:
        sys.exit(f"Error: {e}")


def serve(lib: Library, account: Account, port: int, browser: bool) -> None:
    try:
        server = make_server(lib, account, port)
    except OSError as e:
        sys.exit(f"Error: cannot use port {port} ({e.strerror}). Is it running already? Else try --port 8766")
    print(f"Review page: http://localhost:{port}  (Ctrl+C to stop)", flush=True)
    if browser:
        webbrowser.open(f"http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
