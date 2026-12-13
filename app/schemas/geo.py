"""Minimal GeoJSON geometry types (RFC 7946, WGS84 lon/lat)."""

import json
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field

Longitude = Annotated[float, Field(ge=-180, le=180)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Position = tuple[Longitude, Latitude]


def _check_ring(ring: list[Position]) -> list[Position]:
    if len(ring) < 4:
        raise ValueError("a linear ring needs at least 4 positions")
    if ring[0] != ring[-1]:
        raise ValueError("a linear ring must be closed (first position == last position)")
    return ring


LinearRing = Annotated[list[Position], AfterValidator(_check_ring)]


def point_wkt(longitude: float, latitude: float) -> str:
    return f"POINT({longitude} {latitude})"


class PointGeometry(BaseModel):
    type: Literal["Point"]
    coordinates: Position

    def to_wkt(self) -> str:
        return point_wkt(*self.coordinates)


class PolygonGeometry(BaseModel):
    type: Literal["Polygon"]
    coordinates: list[LinearRing] = Field(min_length=1)


class MultiPolygonGeometry(BaseModel):
    type: Literal["MultiPolygon"]
    coordinates: list[Annotated[list[LinearRing], Field(min_length=1)]] = Field(min_length=1)


ZoneGeometry = Annotated[PointGeometry | PolygonGeometry | MultiPolygonGeometry, Field(discriminator="type")]


def parse_geojson(value: Any) -> Any:
    """Accept the ST_AsGeoJSON text loaded from the database."""
    return json.loads(value) if isinstance(value, str) else value
