"""What the email keeps between renders: photo shapes and which programs are listed."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .model import Event
from .programs import ProgramCard, ProgramNotices, review_programs


class _Stored(TypedDict):
    photo_ratios: dict[str, float]
    last_listed: dict[str, str]
    stopped: list[str]
    new: list[str]


class EmailMemory:
    """Own the integration's one storage file."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[_Stored] = Store(hass, 1, f"{DOMAIN}.email")
        self._last_listed: dict[str, date] = {}
        self.photo_ratios: dict[str, float] = {}
        self.notices = ProgramNotices()

    async def async_load(self) -> None:
        if (stored := await self._store.async_load()) is None:
            return
        self.photo_ratios = dict(stored["photo_ratios"])
        self._last_listed = {
            title: date.fromisoformat(day)
            for title, day in stored["last_listed"].items()
        }
        self.notices = ProgramNotices(tuple(stored["stopped"]), tuple(stored["new"]))

    async def async_remove(self) -> None:
        await self._store.async_remove()

    def remember_photos(
        self, ratios: Mapping[str, float], events: Sequence[Event]
    ) -> bool:
        """Add photo shapes, keep those still listed, and return whether any changed."""

        listed = {event.image_url for event in events}
        before = self.photo_ratios
        self.photo_ratios = {
            url: ratio
            for url, ratio in {**self.photo_ratios, **ratios}.items()
            if url in listed
        }
        return self.photo_ratios != before

    def review(
        self,
        events: Sequence[Event],
        cards: Sequence[ProgramCard],
        today: date,
        relevant: Callable[[Event], bool],
    ) -> None:
        """Update when each program was last listed, and the program notices."""

        self.notices, self._last_listed = review_programs(
            events, cards, self._last_listed, today, relevant
        )

    async def async_save(self) -> None:
        await self._store.async_save(
            {
                "photo_ratios": self.photo_ratios,
                "last_listed": {
                    title: day.isoformat() for title, day in self._last_listed.items()
                },
                "stopped": list(self.notices.stopped),
                "new": list(self.notices.new),
            }
        )
