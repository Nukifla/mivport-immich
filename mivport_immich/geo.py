"""Distances in metres on a flat map centred on one point (fine for a few km)."""

import math

import shapely
from shapely.geometry.base import BaseGeometry

M_PER_DEG = 111_320.0


def deg_box(lat: float, lon: float, metres: float) -> tuple[float, float, float, float]:
    dy = metres / M_PER_DEG
    dx = dy / max(math.cos(math.radians(lat)), 0.01)
    return lon - dx, lat - dy, lon + dx, lat + dy


def local(geom: BaseGeometry, lat: float, lon: float) -> BaseGeometry:
    """geom (lon/lat degrees) in metres, with lat/lon as the origin."""
    kx = M_PER_DEG * math.cos(math.radians(lat))
    return shapely.transform(geom, lambda c: (c - [lon, lat]) * [kx, M_PER_DEG])


def distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a = math.radians(lat1), math.radians(lat2)
    h = (math.sin((a[1] - a[0]) / 2) ** 2
         + math.cos(a[0]) * math.cos(a[1]) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6_371_000 * math.asin(min(1, math.sqrt(h)))
