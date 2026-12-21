"""On-demand openrouteservice estimates for branch selection and email."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from math import ceil, isfinite

from aiohttp import ClientError, ClientSession, ClientTimeout
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.unit_system import UnitSystem

from .model import BRANCHES

_MATRIX = "https://api.heigit.org/openrouteservice/v2/matrix"
_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class Route:
    meters: float
    minutes: int | None


def route_label(
    walk: Route | None, drive: Route | None, units: UnitSystem, *, compact: bool = False
) -> str:
    """Keep each mode together in email and allow the picker to wrap before times."""

    def mode(name: str, route: Route | None) -> str:
        if route is None:
            return f"{name} —"
        length = units.length(route.meters, UnitOfLength.METERS)
        space = "\N{NO-BREAK SPACE}"
        gap = "" if compact else space
        label = f"{name}{space}{length:.1f}{gap}{units.length_unit}"
        if route.minutes is None:
            return label
        hours, minutes = divmod(route.minutes, 60)
        parts = []
        if hours:
            parts.append(f"{hours}h" if compact else f"{hours} hr")
        if minutes or not hours:
            parts.append(f"{minutes}m" if compact else f"{minutes} min")
        if compact:
            return f"{label} {''.join(parts)}"
        return f"{label} ({' '.join(parts)})".replace(" ", space)

    return f"{mode('Walk', walk)} · {mode('Drive', drive)}"


def _row(value: object) -> dict[str, float]:
    """Keep a valid row's positions intact even when a destination is unreachable."""

    match value:
        case [list() as row] if len(row) == len(BRANCHES):
            return {
                code: cell
                for code, cell in zip(BRANCHES, row, strict=True)
                if isinstance(cell, float) and isfinite(cell) and cell >= 0
            }
        case _:
            return {}


async def _matrix(
    session: ClientSession, key: str, profile: str, locations: list[list[float]]
) -> dict[str, Route]:
    try:
        async with session.post(
            f"{_MATRIX}/{profile}",
            headers={"Authorization": key},
            json={
                "locations": locations,
                "sources": [0],
                "destinations": list(range(1, len(locations))),
                "metrics": ["distance", "duration"],
                "units": "m",
            },
            allow_redirects=False,
            timeout=ClientTimeout(total=8),
        ) as response:
            if response.status != 200:
                return {}
            try:
                await response.content.readexactly(_MAX_BYTES + 1)
            except asyncio.IncompleteReadError as error:
                payload = json.loads(error.partial, parse_int=float)
            else:
                return {}
    except ClientError, TimeoutError, ValueError, RecursionError:
        return {}

    if not isinstance(payload, dict):
        return {}
    seconds = _row(payload.get("durations"))
    return {
        code: Route(meters, ceil(seconds[code] / 60) if code in seconds else None)
        for code, meters in _row(payload.get("distances")).items()
    }


async def async_branch_routes(
    hass: HomeAssistant, key: str
) -> tuple[dict[str, Route], dict[str, Route]]:
    """Use the same public destinations regardless of selections or events."""

    home = [hass.config.longitude, hass.config.latitude]
    if not all(isfinite(value) for value in home):
        return {}, {}
    locations = [home, *([b.longitude, b.latitude] for b in BRANCHES.values())]
    session = async_get_clientsession(hass)
    walking, driving = await asyncio.gather(
        _matrix(session, key, "foot-walking", locations),
        _matrix(session, key, "driving-car", locations),
    )
    return walking, driving
