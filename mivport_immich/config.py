"""Settings: config.toml, data/private.toml, and secrets from .env."""

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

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


def load(root: Path) -> Config:
    try:
        raw = tomllib.loads((root / "config.toml").read_text())
        private = root / "data" / "private.toml"
        zones = tomllib.loads(private.read_text()).get("zone", []) if private.exists() else []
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
    path = root / "config.toml"
    text = path.read_text(encoding="utf-8")
    for name, k in kinds.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or k.mode not in MODES or not 0 < k.radius_m <= 5000:
            raise ConfigError(f"bad setting for {name!r}: mode {k.mode!r}, distance {k.radius_m} m")
        line = f'{name:<14} = {{ mode = "{k.mode}", radius_m = {k.radius_m:g} }}'
        text, n = re.subn(rf"(?m)^{name}[ \t]*=.*$", line, text)
        if not n:
            text = re.sub(r"(?m)^\[kinds\].*$", lambda m: m[0] + "\n" + line, text, count=1)
    saved = tomllib.loads(text)["kinds"]
    if any(saved.get(n) != {"mode": k.mode, "radius_m": k.radius_m} for n, k in kinds.items()):
        raise ConfigError("could not update config.toml; edit it by hand")
    write(path, text)


def save_zones(root: Path, zones: list[Zone]) -> None:
    text = "# Photos in these zones are never matched. The review page rewrites this file.\n"
    for z in zones:
        text += (f"\n[[zone]]\nname = {json.dumps(z.name, ensure_ascii=False)}\n"
                 f"lat = {z.lat!r}\nlon = {z.lon!r}\nradius_m = {z.radius_m!r}\n")
    tomllib.loads(text)
    write(root / "data" / "private.toml", text)


def immich_login(root: Path) -> tuple[str, str]:
    env = {}
    path = root / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("\"'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("IMMICH_")})
    url, key = env.get("IMMICH_URL", ""), env.get("IMMICH_API_KEY", "")
    if not url or not key:
        raise ConfigError("set IMMICH_URL and IMMICH_API_KEY in .env (see .env.example)")
    return url.rstrip("/").removesuffix("/api"), key
