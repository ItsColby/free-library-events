"""On-demand openrouteservice distances for the branch picker."""

from __future__ import annotations

import asyncio
import json
from math import isfinite

from aiohttp import ClientError, ClientSession, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .model import BRANCHES

_MATRIX = "https://api.heigit.org/openrouteservice/v2/matrix"
_MAX_BYTES = 64 * 1024


async def _matrix(
    session: ClientSession, key: str, profile: str, locations: list[list[float]]
) -> dict[str, float]:
    """Keep a valid row's positions intact even when a destination is unreachable."""

    try:
        async with session.post(
            f"{_MATRIX}/{profile}",
            headers={"Authorization": key},
            json={
                "locations": locations,
                "sources": [0],
                "destinations": list(range(1, len(locations))),
                "metrics": ["distance"],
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

    match payload:
        case {"distances": [list() as row]} if len(row) == len(BRANCHES):
            return {
                code: value
                for code, value in zip(BRANCHES, row, strict=True)
                if isinstance(value, float) and isfinite(value) and value >= 0
            }
        case _:
            return {}


async def async_branch_routes(
    hass: HomeAssistant, key: str
) -> tuple[dict[str, float], dict[str, float]]:
    """Request both profiles independently, once per picker."""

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
