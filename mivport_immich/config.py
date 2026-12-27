"""Settings, all in the data folder: config.toml, private.toml and immich.json.

Until a setting is changed, the config.toml next to this file is used.
"""

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = Path(__file__).with_name("config.toml")
MODES = ("auto", "manual", "off")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Kind:
    mode: str
    radius_m: float


@dataclass(frozen=True)
class Zone:
    name: str
    lat: float
    lon: float
    radius_m: float


@dataclass
class Config:
    mivport_url: str
    outline_margin_m: float
    kinds: dict[str, Kind]
    zones: list[Zone] = field(default_factory=list)

    @property
    def auto(self) -> dict[str, Kind]:
        return {n: k for n, k in self.kinds.items() if k.mode == "auto"}


def config_text(root: Path) -> str:
    own = root / "data" / "config.toml"
    return (own if own.exists() else DEFAULTS).read_text(encoding="utf-8")


def load(root: Path) -> Config:
    try:
        raw = tomllib.loads(config_text(root))
        private = root / "data" / "private.toml"
        zones = tomllib.loads(private.read_text(encoding="utf-8")).get("zone", []) if private.exists() else []
        kinds = {n: Kind(k["mode"], float(k["radius_m"])) for n, k in raw["kinds"].items()}
        for name, k in kinds.items():
            if k.mode not in MODES:
                raise ConfigError(f"{name}: mode must be one of {', '.join(MODES)}")
            if not 0 < k.radius_m <= 5000:
                raise ConfigError(f"{name}: radius_m must be between 0 and 5000")
        return Config(
            raw["mivport_url"].rstrip("/"),
            float(raw["outline_margin_m"]),
            kinds,
            [Zone(z.get("name", "zone"), float(z["lat"]), float(z["lon"]), float(z["radius_m"])) for z in zones],
        )
    except (OSError, KeyError, ValueError, TypeError) as e:
        raise ConfigError(f"bad configuration: {e!r}") from e


def write(path: Path, text: str) -> None:
    """Replace a file in one step, so a crash never leaves half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save_kinds(root: Path, kinds: dict[str, Kind]) -> None:
    """Set these types in config.toml, leaving comments and everything else alone."""
    text = config_text(root)
    for name, k in kinds.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or k.mode not in MODES or not 0 < k.radius_m <= 5000:
            raise ConfigError(f"bad setting for {name!r}: mode {k.mode!r}, distance {k.radius_m} m")
        line = f'{name:<14} = {{ mode = "{k.mode}", radius_m = {k.radius_m:g} }}'
        text, n = re.subn(rf"(?m)^{name}[ \t]*=.*$", line, text)
        if not n:
            text = re.sub(r"(?m)^\[kinds\].*$", lambda m: m[0] + "\n" + line, text, count=1)
    saved = tomllib.loads(text)["kinds"]
    if any(saved.get(n) != {"mode": k.mode, "radius_m": k.radius_m} for n, k in kinds.items()):
        raise ConfigError("could not update data/config.toml; edit it by hand")
    write(root / "data" / "config.toml", text)


def save_zones(root: Path, zones: list[Zone]) -> None:
    text = "# Photos in these zones are never matched. The review page rewrites this file.\n"
    for z in zones:
        text += (f"\n[[zone]]\nname = {json.dumps(z.name, ensure_ascii=False)}\n"
                 f"lat = {z.lat!r}\nlon = {z.lon!r}\nradius_m = {z.radius_m!r}\n")
    tomllib.loads(text)
    write(root / "data" / "private.toml", text)


def immich_url(text: str) -> str:
    """The address as the user gave it, without a trailing / or /api."""
    url = text.strip().rstrip("/").removesuffix("/api")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("The Immich address must start with http:// or https://")
    return url


def immich_login(root: Path) -> tuple[str, str] | None:
    """Address and API key: as saved by the review page, else from the environment or .env."""
    try:
        saved = json.loads((root / "data" / "immich.json").read_text(encoding="utf-8"))
        return saved["url"], saved["key"]
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError) as e:
        raise ConfigError("data/immich.json is damaged; delete it and connect to Immich again") from e
    env = {}
    if (root / ".env").exists():
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                env[k.strip()] = v.strip().strip("\"'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("IMMICH_")})
    url, key = env.get("IMMICH_URL"), env.get("IMMICH_API_KEY")
    return (immich_url(url), key) if url and key else None


def save_immich(root: Path, url: str, key: str) -> None:
    path = root / "data" / "immich.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump({"url": url, "key": key}, f)
    tmp.replace(path)
