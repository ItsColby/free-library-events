"""Data coordinator for Free Library Events."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    OFFICIAL_EVENT_TYPES,
    SOURCE_ERROR_EXPANSION_TIMEOUT,
    SOURCE_ERROR_REQUEST_FAILED,
    TYPE_SHARD_BLOCKER_CAPPED,
    TYPE_SHARD_BLOCKER_PARSE_INCOMPLETE,
    TYPE_SHARD_BLOCKER_UNORDERED,
    TYPE_SHARD_INTEGRITY_BLOCKERS,
    BranchFeed,
    LibraryApiError,
    LibraryClient,
    TypeShardBlocker,
    source_error_category,
    source_error_description,
)
from .calendar_data import LibraryCalendarItem, build_calendar_items
from .config import branch_distances, normalize_options
from .const import CONF_AGE_LEEWAY, CONF_FILTER_MODE, DOMAIN
from .digest import image_candidates, select_digest_events
from .email_images import ImagePreparation, async_prepare_images
from .email_memory import EmailMemory
from .model import (
    AGE_CATEGORY_ORDER,
    AGE_CATEGORY_WINDOWS,
    BRANCHES,
    Branch,
    Event,
    age_categories_for_window,
    age_in_months,
    digest_week_bounds,
    event_identity,
    merge_events,
    source_age_categories_for_window,
)

_LOGGER = logging.getLogger(__name__)
SOURCE_AGE_HORIZON = timedelta(days=90)
MAX_TYPE_EXPANSIONS_PER_REFRESH = 12
# A second expansion fills spare HTTP slots in the first one's final round.
MAX_CONCURRENT_TYPE_EXPANSIONS = 2
TYPE_EXPANSION_TIMEOUT_SECONDS = 90
# Leave time for base feed requests within the shared refresh wait. Each
# expansion's timeout starts once it holds a slot, and the base phase plus
# TOTAL_TYPE_EXPANSION_TIMEOUT_SECONDS must stay under
# REQUEST_REFRESH_TIMEOUT_SECONDS.
TOTAL_TYPE_EXPANSION_TIMEOUT_SECONDS = 300
MAX_TYPE_FAILURE_EXAMPLES = 3
EXPEDITED_RETRY_SECONDS = 5 * 60
REQUEST_REFRESH_TIMEOUT_SECONDS = 10 * 60


def _month_day(value: date) -> str:
    """Return the operator-facing month and day without a leading zero."""

    return f"{value:%B} {value.day}"


def type_shard_blocker_data(blocker: TypeShardBlocker) -> dict[str, object]:
    """Return privacy-safe structured evidence for one type-feed blocker."""

    return {
        "event_type": blocker.event_type,
        "reason": blocker.reason,
        "published_item_count": blocker.source_count,
        "parsed_item_count": blocker.parsed_count,
        "last_event_date": blocker.last_event_date.isoformat()
        if blocker.last_event_date
        else None,
    }


def _type_shard_blocker_description(blocker: TypeShardBlocker) -> str:
    """Return a bounded operator-facing description of one type-feed blocker."""

    if blocker.reason == TYPE_SHARD_BLOCKER_CAPPED:
        assert blocker.last_event_date is not None
        return (
            f"{blocker.event_type} returned {blocker.source_count} items "
            f"through {_month_day(blocker.last_event_date)}"
        )
    if blocker.reason == TYPE_SHARD_BLOCKER_PARSE_INCOMPLETE:
        return (
            f"{blocker.event_type} published {blocker.source_count} items but only "
            f"{blocker.parsed_count} could be parsed"
        )
    if blocker.reason == TYPE_SHARD_BLOCKER_UNORDERED:
        return f"{blocker.event_type} was not ordered by event date"
    return f"{blocker.event_type} did not expose a usable coverage boundary"


def _feed_failure_reason(feed: BranchFeed, *, expansion_suffix: str = "") -> str | None:
    """Describe failed base-feed parsing or unusable type expansion."""

    if feed.parsed_count != feed.source_count:
        return (
            f"published {feed.source_count} items but only "
            f"{feed.parsed_count} could be parsed"
        )
    if not feed.ordered:
        return "was not ordered by event date"
    if feed.type_shard_failures:
        return (
            f"event-type expansion failed for {len(feed.type_shard_failures)} "
            f"official feeds{expansion_suffix}"
        )
    integrity_blockers = [
        blocker
        for blocker in feed.type_shard_blockers
        if blocker.reason in TYPE_SHARD_INTEGRITY_BLOCKERS
    ]
    if integrity_blockers:
        examples = "; ".join(
            _type_shard_blocker_description(blocker)
            for blocker in integrity_blockers[:MAX_TYPE_FAILURE_EXAMPLES]
        )
        return (
            f"event-type expansion returned unusable evidence for "
            f"{len(integrity_blockers)} official feeds ({examples}){expansion_suffix}"
        )
    return None


def _feed_limitation_reason(feed: BranchFeed, end_date: date) -> str:
    """Describe incomplete coverage from a healthy feed."""

    if not feed.type_shards_queried:
        # An uncovered, fully parsed feed holds at least RSS_ITEM_LIMIT events.
        assert feed.last_event_date is not None
        return (
            f"reached its {feed.source_count}-item limit through "
            f"{_month_day(feed.last_event_date)}"
        )

    reasons = [
        _type_shard_blocker_description(blocker)
        for blocker in feed.type_shard_blockers
        if blocker.reason == TYPE_SHARD_BLOCKER_CAPPED
    ]
    if len(reasons) > MAX_TYPE_FAILURE_EXAMPLES:
        omitted = len(reasons) - MAX_TYPE_FAILURE_EXAMPLES
        reasons = reasons[:MAX_TYPE_FAILURE_EXAMPLES]
        reasons.append(f"{omitted} additional event types were capped")
    if feed.base_prefix_recovered is False:
        reasons.append("the official event types did not recover every base-feed item")
    if not reasons:
        return (
            f"remained limited because coverage through {_month_day(end_date)} "
            "could not be proven "
            f"after querying {feed.type_shards_queried} official event types"
        )
    if feed.expanded_through is not None:
        reasons.append(
            f"coverage is proven through {_month_day(feed.expanded_through)}"
        )
    return (
        f"remained limited because {'; '.join(reasons)}; proving coverage "
        f"through {_month_day(end_date)} requires later complete publisher evidence"
    )


def source_label(key: str) -> str:
    """Return a human-readable label for a source key."""

    branch_code, source = key.split(":", 1)
    return f"{BRANCHES[branch_code].name} — {source}"


def source_keys_for_window(
    keys: Iterable[str],
    birth_date: date,
    start_date: date,
    end_date: date,
) -> list[str]:
    """Return source keys relevant to the configured person's age."""

    categories = set(age_categories_for_window(birth_date, start_date, end_date))
    return [key for key in keys if key.split(":", 1)[1] in categories]


@dataclass(frozen=True, slots=True)
class SourceExpansionDetails:
    """Compact immutable diagnostics, independent of the feed's event payload."""

    discovered_event_count: int
    type_feeds_queried: int
    type_feed_failure_count: int
    type_feed_failure_examples: tuple[str, ...]
    type_feed_blocker_count: int
    type_feed_blocker_examples: tuple[TypeShardBlocker, ...]
    base_prefix_recovered: bool | None
    coverage_through: date | None

    def attributes(self) -> dict[str, object]:
        """Return fresh mutable containers for the shared public representation."""

        return {
            "discovered_event_count": self.discovered_event_count,
            "type_feeds_queried": self.type_feeds_queried,
            "type_feed_failure_count": self.type_feed_failure_count,
            "type_feed_failure_examples": list(self.type_feed_failure_examples),
            "type_feed_blocker_count": self.type_feed_blocker_count,
            "type_feed_blocker_examples": [
                type_shard_blocker_data(blocker)
                for blocker in self.type_feed_blocker_examples
            ],
            "base_prefix_recovered": self.base_prefix_recovered,
            "coverage_through": self.coverage_through.isoformat()
            if self.coverage_through
            else None,
        }


def source_expansion_snapshots(
    feeds: Mapping[str, BranchFeed],
) -> tuple[tuple[str, SourceExpansionDetails], ...]:
    """Capture only published evidence for adaptively expanded capped sources."""

    return tuple(
        (
            source_label(key),
            SourceExpansionDetails(
                discovered_event_count=len(feed.events),
                type_feeds_queried=feed.type_shards_queried,
                type_feed_failure_count=len(feed.type_shard_failures),
                type_feed_failure_examples=(
                    feed.type_shard_failures[:MAX_TYPE_FAILURE_EXAMPLES]
                ),
                type_feed_blocker_count=len(feed.type_shard_blockers),
                type_feed_blocker_examples=(
                    feed.type_shard_blockers[:MAX_TYPE_FAILURE_EXAMPLES]
                ),
                base_prefix_recovered=feed.base_prefix_recovered,
                coverage_through=feed.expanded_through,
            ),
        )
        for key, feed in feeds.items()
        if feed.type_shards_queried
    )


def source_expansion_details(
    feeds: Mapping[str, BranchFeed],
) -> dict[str, dict[str, object]]:
    """Return compact diagnostics for adaptively expanded capped sources."""

    return {
        label: details.attributes()
        for label, details in source_expansion_snapshots(feeds)
    }


def type_expansion_source_keys(
    statuses: Mapping[str, BranchFeed],
    birth_date: date,
    week_start: date,
    coverage_end: date,
    *,
    limit: int = MAX_TYPE_EXPANSIONS_PER_REFRESH,
) -> tuple[str, ...]:
    """Select capped sources while covering current ages before nearby windows."""

    current_categories = set(
        age_categories_for_window(birth_date, week_start, coverage_end)
    )
    child_months = age_in_months(birth_date, week_start)

    def expansion_priority(key: str) -> tuple[bool, float, int, str]:
        branch_code, category = key.split(":", 1)
        category_order = AGE_CATEGORY_ORDER[category]
        _, minimum, maximum = AGE_CATEGORY_WINDOWS[category_order]
        distance = max(minimum - child_months, child_months - maximum, 0)
        return (
            category not in current_categories,
            distance,
            category_order,
            branch_code,
        )

    return tuple(
        sorted(
            (
                key
                for key, feed in statuses.items()
                if feed.type_shards_queried == 0
                and feed.parsed_count == feed.source_count
                and feed.ordered
                and not feed.covers_through(coverage_end)
            ),
            key=expansion_priority,
        )[:limit]
    )


async def async_expand_source(
    client: LibraryClient,
    branch: Branch,
    age_category: str,
    base_feed: BranchFeed,
    coverage_end: date,
    expansion_slots: asyncio.Semaphore,
    deadline: float,
) -> BranchFeed:
    """Expand one capped source without allowing a stalled refresh.

    The per-source timeout starts only once an expansion slot is held, so
    waiting behind other sources does not consume this source's budget, and is
    capped by the loop-time deadline shared by the whole expansion phase.
    Shards fetched by an expansion that times out are discarded.
    """

    async with expansion_slots:
        try:
            return await asyncio.wait_for(
                client.async_expand_feed(
                    branch,
                    age_category,
                    base_feed,
                    coverage_end,
                ),
                timeout=max(
                    0.0,
                    min(
                        TYPE_EXPANSION_TIMEOUT_SECONDS,
                        deadline - asyncio.get_running_loop().time(),
                    ),
                ),
            )
        except TimeoutError:
            raise LibraryApiError(SOURCE_ERROR_EXPANSION_TIMEOUT) from None


@dataclass(frozen=True, slots=True)
class LibraryData:
    """Latest normalized events and branch-source health."""

    events: tuple[Event, ...]
    source_counts: Mapping[str, int]
    source_statuses: Mapping[str, BranchFeed]
    source_errors: Mapping[str, str]
    fetched_at: datetime
    later_events_known: bool = True

    def __post_init__(self) -> None:
        """Detach and freeze every nested mapping in the normalized snapshot."""

        object.__setattr__(
            self, "source_counts", MappingProxyType(dict(self.source_counts))
        )
        object.__setattr__(
            self, "source_statuses", MappingProxyType(dict(self.source_statuses))
        )
        object.__setattr__(
            self, "source_errors", MappingProxyType(dict(self.source_errors))
        )


@dataclass(frozen=True, slots=True)
class RefreshAttempt:
    """Privacy-safe evidence from the latest completed base-source attempt."""

    completed_at: datetime
    source_keys: tuple[str, ...]
    source_errors: Mapping[str, str]
    retryable_failure_count: int
    expedited_retry_scheduled: bool

    def __post_init__(self) -> None:
        """Detach and freeze nested attempt evidence."""

        object.__setattr__(
            self, "source_errors", MappingProxyType(dict(self.source_errors))
        )

    @property
    def requested_source_count(self) -> int:
        """Return the number of base sources in this attempt."""

        return len(self.source_keys)

    @property
    def failed_source_count(self) -> int:
        """Return the number of failed base sources in this attempt."""

        return len(self.source_errors)

    @property
    def successful_source_count(self) -> int:
        """Return the number of successful base sources in this attempt."""

        return self.requested_source_count - self.failed_source_count

    @property
    def error_category_counts(self) -> Mapping[str, int]:
        """Return stable allow-listed failure-category counts."""

        return MappingProxyType(
            dict(sorted(Counter(self.source_errors.values()).items()))
        )


def coverage_warnings(
    data: LibraryData,
    birth_date: date,
    start_date: date,
    end_date: date,
) -> list[str]:
    """Return unresolved feed-coverage warnings through a target date."""

    warnings: list[str] = []
    relevant_keys = source_keys_for_window(
        data.source_statuses, birth_date, start_date, end_date
    )
    unproven_suffix = f"; later events through {_month_day(end_date)} may be missing"
    for key in relevant_keys:
        feed = data.source_statuses[key]
        if feed.covers_through(end_date):
            continue
        label = source_label(key)
        reason = _feed_failure_reason(feed, expansion_suffix=unproven_suffix)
        if reason is None:
            reason = _feed_limitation_reason(feed, end_date) + unproven_suffix
        warnings.append(f"{label} {reason}")
    return warnings


def listing_is_healthy(data: LibraryData) -> bool:
    """Return whether every feed was read whole, up to the library's item limit.

    The limit is normal. It hides only later dates, which come within reach in time.
    """

    return (
        data.later_events_known
        and not data.source_errors
        and all(
            _feed_failure_reason(feed) is None for feed in data.source_statuses.values()
        )
    )


def supplemental_coverage(
    data: LibraryData,
    birth_date: date,
    start_date: date,
    end_date: date,
) -> tuple[list[str], list[str]]:
    """Return supplemental-age failures separately from feed-cap limitations."""

    relevant = set(age_categories_for_window(birth_date, start_date, end_date))
    failures = [
        f"{source_label(key)} could not be loaded: {source_error_description(error)}"
        for key, error in data.source_errors.items()
        if key.split(":", 1)[1] not in relevant
    ]
    limitations: list[str] = []
    for key, feed in data.source_statuses.items():
        if key.split(":", 1)[1] in relevant:
            continue
        if (reason := _feed_failure_reason(feed)) is not None:
            failures.append(f"{source_label(key)} {reason}")
        elif not feed.covers_through(end_date):
            limitations.append(
                f"{source_label(key)} {_feed_limitation_reason(feed, end_date)}"
                "; later broadly inclusive events may be missing"
            )
    return failures, limitations


class LibraryDataCoordinator(DataUpdateCoordinator[LibraryData]):
    """Coordinate polling across the selected branch feeds."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: LibraryClient,
        branches: Sequence[Branch],
        birth_date: date,
        update_interval: timedelta,
        email_memory: EmailMemory,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=update_interval,
            always_update=False,
        )
        self._client = client
        self.email_memory = email_memory
        self.branches = tuple(branches)
        self.birth_date = birth_date
        self.last_attempt: RefreshAttempt | None = None
        self._complete_failure_streak = False
        self._setup_refresh_in_progress = False
        self._notify_consecutive_failure_attempt = False
        self._attempt_listeners: set[Callable[[], None]] = set()
        self._refresh_completion: asyncio.Future[None] | None = None
        self._explicit_refresh = False
        self._later_feeds: dict[str, tuple[date, BranchFeed]] = {}
        self._later_attempts: dict[str, date] = {}
        self.image_preparation: ImagePreparation | None = None
        self._calendar_projection: (
            tuple[
                tuple[Event, ...],
                dict[str, object],
                tuple[LibraryCalendarItem, ...],
            ]
            | None
        ) = None

    def calendar_items(
        self, config: Mapping[str, object]
    ) -> tuple[LibraryCalendarItem, ...]:
        """Reuse the current event projection for both calendar consumers."""

        events = self.data.events
        cached = self._calendar_projection
        if cached is not None and cached[0] is events and cached[1] == config:
            return cached[2]
        items = build_calendar_items(events, config)
        self._calendar_projection = events, dict(config), items
        return items

    async def async_config_entry_first_refresh(self) -> None:
        """Leave setup retries with Core, which ignores coordinator retry_after."""

        self._setup_refresh_in_progress = True
        try:
            await super().async_config_entry_first_refresh()
        finally:
            self._setup_refresh_in_progress = False

    async def async_request_refresh_and_wait(self) -> None:
        """Wait for a completed attempt, including an already running refresh."""

        if self._shutdown_requested:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="library_refresh_failed",
            )
        self._explicit_refresh = True
        if (completion := self._refresh_completion) is None:
            completion = self._refresh_completion = self.hass.loop.create_future()
            # Schedule only when no attempt is pending or in flight. A second
            # call to the debouncer could otherwise queue another acquisition.
            self._debounced_refresh.async_schedule_call()
        try:
            async with asyncio.timeout(REQUEST_REFRESH_TIMEOUT_SECONDS):
                await asyncio.shield(completion)
        except TimeoutError:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="library_refresh_failed",
            ) from None
        if self._shutdown_requested:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="library_refresh_failed",
            )

    async def async_shutdown(self) -> None:
        """Stop native scheduled work and release waiting response consumers."""

        await super().async_shutdown()
        self._async_resolve_refresh_completion()

    @callback
    def _async_resolve_refresh_completion(self) -> None:
        """Release one shared completion signal without retaining any callers."""

        if self._refresh_completion is not None:
            self._refresh_completion.set_result(None)
            self._refresh_completion = None
            self._explicit_refresh = False

    @callback
    def async_add_attempt_listener(
        self, update_callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Listen for attempt changes Core suppresses after repeated failures."""

        self._attempt_listeners.add(update_callback)

        def remove_listener() -> None:
            self._attempt_listeners.discard(update_callback)

        return remove_listener

    def _prepare_week_images(self, data: LibraryData) -> None:
        """Fetch the week's photos once, on the eve of the week or its first day."""

        today = dt_util.now().date()
        week_start, week_end = digest_week_bounds(today)
        if self.image_preparation and self.image_preparation.week_start != week_start:
            self.image_preparation = None
        entry = self.config_entry
        if (
            entry is None
            or week_start - today > timedelta(days=1)
            or self.image_preparation
        ):
            return
        options = normalize_options(entry.options)
        selection = select_digest_events(
            data.events,
            birth_date=self.birth_date,
            filter_mode=options[CONF_FILTER_MODE],
            leeway_months=options[CONF_AGE_LEEWAY],
            week_start=week_start,
            week_end=week_end,
        )
        if not any(event.image_url for event in selection.included):
            return
        distances = branch_distances(
            self.branches, self.hass.config.latitude, self.hass.config.longitude
        )
        self.image_preparation = ImagePreparation(week_start)
        entry.async_create_background_task(
            self.hass,
            async_prepare_images(
                async_get_clientsession(self.hass),
                image_candidates(selection, distances),
                self.image_preparation,
            ),
            f"{DOMAIN} prepare digest images",
        )

    async def _async_update_data(self) -> LibraryData:
        """Let response consumers join an attempt initiated by any entry point."""

        if self._refresh_completion is None:
            self._refresh_completion = self.hass.loop.create_future()
        try:
            data = await self._async_fetch_data()
            # A forced digest can join a poll while the feeds are in flight.
            # Let that render make the only image request.
            if not self._explicit_refresh:
                self._prepare_week_images(data)
            return data
        except asyncio.CancelledError:
            # Core may propagate cancellation without invoking its finish hook.
            self._async_resolve_refresh_completion()
            raise

    async def _async_fetch_data(self) -> LibraryData:
        """Fetch every selected branch, retaining partial successes."""

        today = dt_util.now().date()
        week_start, coverage_end = digest_week_bounds(today)
        age_categories = source_age_categories_for_window(
            self.birth_date,
            today,
            today + SOURCE_AGE_HORIZON,
        )
        requests = {
            f"{branch.code}:{age_category}": (branch, age_category)
            for branch in self.branches
            for age_category in age_categories
        }
        requested_source_keys = tuple(requests)
        results = await asyncio.gather(
            *(
                self._client.async_fetch_feed(branch, age_category)
                for branch, age_category in requests.values()
            ),
            return_exceptions=True,
        )
        statuses: dict[str, BranchFeed] = {}
        errors: dict[str, str] = {}
        retryable_failure_count = 0
        for key, result in zip(requested_source_keys, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BranchFeed):
                statuses[key] = result
                continue
            errors[key] = source_error_category(result)
            if (
                isinstance(result, LibraryApiError)
                and result.category == SOURCE_ERROR_REQUEST_FAILED
                and result.retryable
            ):
                retryable_failure_count += 1

        if not statuses:
            self._notify_consecutive_failure_attempt = not self.last_update_success
            all_failures_retryable = retryable_failure_count == len(requests)
            schedule_expedited_retry = (
                all_failures_retryable
                and not self._complete_failure_streak
                and not self._setup_refresh_in_progress
            )
            self._complete_failure_streak = True
            completed_at = dt_util.utcnow()
            self.last_attempt = RefreshAttempt(
                completed_at=completed_at,
                source_keys=requested_source_keys,
                source_errors=errors,
                retryable_failure_count=retryable_failure_count,
                expedited_retry_scheduled=schedule_expedited_retry,
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="library_source_update_failed",
                retry_after=(
                    EXPEDITED_RETRY_SECONDS if schedule_expedited_retry else None
                ),
            )

        expansion_keys = type_expansion_source_keys(
            statuses,
            self.birth_date,
            week_start,
            coverage_end,
        )
        expansion_slots = asyncio.Semaphore(MAX_CONCURRENT_TYPE_EXPANSIONS)
        expansion_deadline = (
            asyncio.get_running_loop().time() + TOTAL_TYPE_EXPANSION_TIMEOUT_SECONDS
        )
        expanded_results = await asyncio.gather(
            *(
                async_expand_source(
                    self._client,
                    *requests[key],
                    statuses[key],
                    coverage_end,
                    expansion_slots=expansion_slots,
                    deadline=expansion_deadline,
                )
                for key in expansion_keys
            ),
            return_exceptions=True,
        )
        for key, result in zip(expansion_keys, expanded_results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BranchFeed):
                statuses[key] = result
                continue
            category = source_error_category(result)
            _LOGGER.warning("Unable to expand %s (%s)", source_label(key), category)
            statuses[key] = replace(
                statuses[key],
                type_shards_queried=len(OFFICIAL_EVENT_TYPES),
                type_shard_failures=(category,),
            )

        later_events, later_events_known = await self._async_later_events(
            statuses,
            requests,
            today,
            limit=MAX_TYPE_EXPANSIONS_PER_REFRESH - len(expansion_keys),
            expansion_slots=expansion_slots,
            deadline=expansion_deadline,
        )
        events = [event for feed in statuses.values() for event in feed.events]
        events.extend(later_events)
        merged_events = merge_events(events)
        merged_events.sort(
            key=lambda event: (event.starts_at, event.branch.name, event.title)
        )
        successful_branches = {key.split(":", 1)[0] for key in statuses}
        event_counts = Counter(event.branch.code for event in merged_events)
        counts = {
            branch.code: event_counts[branch.code]
            for branch in self.branches
            if branch.code in successful_branches
        }
        completed_at = dt_util.utcnow()
        self._complete_failure_streak = False
        self.last_attempt = RefreshAttempt(
            completed_at=completed_at,
            source_keys=requested_source_keys,
            source_errors=errors,
            retryable_failure_count=retryable_failure_count,
            expedited_retry_scheduled=False,
        )
        return LibraryData(
            events=tuple(merged_events),
            source_counts=counts,
            source_statuses=statuses,
            source_errors=errors,
            fetched_at=completed_at,
            later_events_known=later_events_known,
        )

    async def _async_later_events(
        self,
        statuses: Mapping[str, BranchFeed],
        requests: Mapping[str, tuple[Branch, str]],
        today: date,
        *,
        limit: int,
        expansion_slots: asyncio.Semaphore,
        deadline: float,
    ) -> tuple[list[Event], bool]:
        """Return events past the cap of feeds that already cover the digest week.

        Also return whether every such feed was looked past, today or yesterday.

        Each source is expanded once a day to keep the publisher's load low, and
        its rows stay for one more day while a replacement is pending. They never
        enter the source statuses, so a failure here cannot mark the week
        incomplete or stop a digest.
        """

        horizon_end = today + SOURCE_AGE_HORIZON
        self._later_feeds = {
            key: (fetched_on, feed)
            for key, (fetched_on, feed) in self._later_feeds.items()
            if today - fetched_on <= timedelta(days=1)
        }
        capped = type_expansion_source_keys(
            statuses, self.birth_date, today, horizon_end, limit=len(statuses)
        )
        keys = sorted(
            (key for key in capped if self._later_attempts.get(key) != today),
            key=self._later_feeds.__contains__,
        )[:limit]
        self._later_attempts.update(dict.fromkeys(keys, today))
        results = await asyncio.gather(
            *(
                async_expand_source(
                    self._client,
                    *requests[key],
                    statuses[key],
                    horizon_end,
                    expansion_slots=expansion_slots,
                    deadline=deadline,
                )
                for key in keys
            ),
            return_exceptions=True,
        )
        refreshed: set[str] = set()
        for key, result in zip(keys, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BranchFeed) and not result.type_shard_failures:
                self._later_feeds[key] = (today, result)
                refreshed.add(key)
                continue
            _LOGGER.debug("Unable to look past the cap of %s", source_label(key))

        fresh = {
            event_identity(event): event
            for feed in statuses.values()
            for event in feed.events
        }
        fresh.update(
            (event_identity(event), event)
            for key in refreshed
            for event in self._later_feeds[key][1].events
        )
        # A row this refresh fetched replaces a carried copy's details, but only the
        # copy says that the event is also listed for its age. A base feed is
        # complete before its last date, so a row missing there was withdrawn.
        later_events = [
            replace(
                fresh.get(event_identity(event), event),
                age_categories=event.age_categories,
            )
            if key not in refreshed
            else event
            for key, (_, later) in self._later_feeds.items()
            if (feed := statuses.get(key)) is not None
            and feed.type_shards_queried == 0
            and feed.last_event_date is not None
            and not feed.covers_through(horizon_end)
            for event in later.events
            if event.event_date >= feed.last_event_date
        ]
        known = all(
            key in self._later_feeds
            and _feed_failure_reason(self._later_feeds[key][1]) is None
            for key in capped
        )
        return later_events, known

    @callback
    def _async_refresh_finished(self) -> None:
        """Publish current attempt evidence after a consecutive failure."""

        super()._async_refresh_finished()
        self._async_resolve_refresh_completion()
        if not self._notify_consecutive_failure_attempt:
            return
        self._notify_consecutive_failure_attempt = False
        for update_callback in list(self._attempt_listeners):
            try:
                update_callback()
            except Exception:
                self.logger.exception(
                    "Unexpected error updating attempt listener %s for %s",
                    id(update_callback),
                    self.name,
                )


type LibraryConfigEntry = ConfigEntry[LibraryDataCoordinator]


def coordinator_error_category(error: BaseException | None) -> str | None:
    """Return a compact category for the coordinator's last exception."""

    if error is None:
        return None
    if isinstance(error, UpdateFailed):
        return "source_update_failed"
    if isinstance(error, LibraryApiError):
        return "source_request_failed"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "unexpected"
