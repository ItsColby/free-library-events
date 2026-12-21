"""Build deterministic Free Library email digests from parsed events."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import NamedTuple

from .email_render import (
    MIDDLE_DOT,
    CardImage,
    DigestCard,
    clip,
    event_at_branch,
    google_calendar_url,
    render_event_card,
    render_html,
    render_plain_text,
    subject_week_range,
)
from .matching import matching_fit
from .model import (
    Branch,
    Event,
    digest_week_bounds,
    event_identity,
    event_is_active,
    event_merge_priority,
)

MAX_CARD_DESCRIPTION_CHARS = 1_800
MAX_DIGEST_HTML_BYTES = 80_000
MAX_EMAIL_EVENTS = 100


class Selection(NamedTuple):
    weekly: list[Event]
    included: list[Event]


def select_digest_events(
    events: Sequence[Event],
    *,
    birth_date: date,
    filter_mode: str,
    week_start: date,
    week_end: date,
) -> Selection:
    """Return active weekly occurrences and age matches from merged events."""

    weekly_events = [
        event
        for event in events
        if week_start <= event.event_date <= week_end and event_is_active(event)
    ]
    rank_order = {"best": 0, "good": 1, "possible": 2, "broad": 3}
    included = [
        (event, fit)
        for event in weekly_events
        if (fit := matching_fit(event, birth_date, filter_mode)) is not None
    ]
    included.sort(
        key=lambda item: (
            item[0].starts_at,
            rank_order[item[1]],
            item[0].branch.name,
            item[0].title,
            event_merge_priority(item[0]),
        )
    )
    return Selection(weekly_events, [event for event, _ in included])


def _build_card(
    event: Event,
    images: Mapping[str, CardImage] | None = None,
    routes: Mapping[str, str] | None = None,
) -> DigestCard:
    excerpt, truncated = clip(event.body, MAX_CARD_DESCRIPTION_CHARS)
    image: CardImage | None = None
    if event.image_url:
        image = (
            (event.image_url, "side") if images is None else images.get(event.image_url)
        )
    travel = (
        routes.get(event.branch.code, "") if routes and event_at_branch(event) else ""
    )
    return DigestCard(event, excerpt, truncated, image, travel)


def distance_priority(
    event: Event,
    distance_by_branch_code: Mapping[str, float],
) -> tuple[float, datetime, str, str]:
    distance = distance_by_branch_code.get(event.branch.code, float("inf"))
    return distance, event.starts_at, event.branch.name, event.title


def image_candidates(
    selection: Selection, distance_by_branch_code: Mapping[str, float]
) -> list[Event]:
    """Use the same nearest-first order before and during digest rendering."""

    return sorted(
        selection.included,
        key=lambda event: distance_priority(event, distance_by_branch_code),
    )


def _render_budgeted_html(
    events: Sequence[Event],
    *,
    child_name: str,
    birth_date: date,
    week_start: date,
    week_end: date,
    branches: Sequence[Branch],
    duration_minutes: int,
    show_source_note: bool,
    distance_by_branch_code: Mapping[str, float],
    images: Mapping[str, CardImage] | None = None,
    routes: Mapping[str, str] | None = None,
) -> tuple[str, list[DigestCard], frozenset[str], int]:
    """Fit chronologically displayed cards into both budgets by distance."""

    # Rank display indices so distance ties keep the original order.
    ranked_indices = sorted(
        range(len(events)),
        key=lambda index: distance_priority(events[index], distance_by_branch_code),
    )[:MAX_EMAIL_EVENTS]
    identities = {index: event_identity(events[index]) for index in ranked_indices}
    priority = [identities[index] for index in ranked_indices]
    displayed = {
        identities[index]: _build_card(events[index], images, routes)
        for index in sorted(ranked_indices)
    }
    omitted_count = len(events) - len(displayed)
    rendered_cards = {
        (identity, compact): render_event_card(
            card, duration_minutes=duration_minutes, compact=compact
        )
        for identity, card in displayed.items()
        for compact in (False, True)
    }
    # URL eligibility stays the same as the budget loop removes events.
    calendar_link_ids = frozenset(
        identity
        for identity, card in displayed.items()
        if google_calendar_url(card.event, duration_minutes, compact=True)
    )

    def render(full_ids: frozenset[str]) -> str:
        return render_html(
            list(displayed.values()),
            child_name=child_name,
            birth_date=birth_date,
            week_start=week_start,
            week_end=week_end,
            branches=branches,
            duration_minutes=duration_minutes,
            show_source_note=show_source_note,
            full_event_ids=full_ids,
            email_omitted_count=omitted_count,
            rendered_cards=rendered_cards,
            calendar_link_ids=calendar_link_ids,
        )

    def full_card_delta(identity: str) -> int:
        return len(rendered_cards[(identity, False)].encode("utf-8")) - len(
            rendered_cards[(identity, True)].encode("utf-8")
        )

    compact_html = render(frozenset())
    html_bytes = len(compact_html.encode("utf-8"))
    nearest_delta = full_card_delta(priority[0]) if priority else 0
    # Keep the last compact card when making room for a full card.
    while priority and (
        html_bytes > MAX_DIGEST_HTML_BYTES
        or (len(priority) > 1 and html_bytes + nearest_delta > MAX_DIGEST_HTML_BYTES)
    ):
        del displayed[priority.pop()]
        omitted_count += 1
        compact_html = render(frozenset())
        html_bytes = len(compact_html.encode("utf-8"))

    full_ids: list[str] = []
    for identity in priority:
        delta = full_card_delta(identity)
        if html_bytes + delta <= MAX_DIGEST_HTML_BYTES:
            full_ids.append(identity)
            html_bytes += delta

    # Card deltas cannot account for every shared header change (for example,
    # adding the first photo). Enforce the contract on the final representation.
    while full_ids:
        frozen_ids = frozenset(full_ids)
        rendered = render(frozen_ids)
        if len(rendered.encode("utf-8")) <= MAX_DIGEST_HTML_BYTES:
            return rendered, list(displayed.values()), frozen_ids, omitted_count
        full_ids.pop()
    return compact_html, list(displayed.values()), frozenset(), omitted_count


def build_digest(
    *,
    child_name: str,
    birth_date: date,
    filter_mode: str,
    duration_minutes: int,
    selected_branches: Sequence[Branch],
    reference_date: date,
    selection: Selection,
    source_counts: Mapping[str, int],
    source_errors: Sequence[str] = (),
    source_warnings: Sequence[str] = (),
    supplemental_age_failures: Sequence[str] = (),
    supplemental_age_limitations: Sequence[str] = (),
    images: Mapping[str, CardImage] | None = None,
    distance_by_branch_code: Mapping[str, float] | None = None,
    routes: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Build the complete JSON-serializable email response."""

    week_start, week_end = digest_week_bounds(reference_date)
    weekly_events, source_included = selection
    distances = distance_by_branch_code or {}
    show_source_note = bool(source_errors or source_warnings)
    rendered_html, email_cards, full_event_ids, email_omitted_count = (
        _render_budgeted_html(
            source_included,
            child_name=child_name,
            birth_date=birth_date,
            week_start=week_start,
            week_end=week_end,
            branches=selected_branches,
            duration_minutes=duration_minutes,
            show_source_note=show_source_note,
            distance_by_branch_code=distances,
            images=images,
            routes=routes,
        )
    )
    subject = (
        f"{len(source_included)} library "
        f"activit{'y' if len(source_included) == 1 else 'ies'} "
        f"for {child_name} \U0001f4da {MIDDLE_DOT} "
        f"{subject_week_range(week_start, week_end)}"
    )
    return {
        "subject": subject,
        "message": render_plain_text(
            email_cards,
            child_name=child_name,
            birth_date=birth_date,
            week_start=week_start,
            week_end=week_end,
            branches=selected_branches,
            duration_minutes=duration_minutes,
            show_source_note=show_source_note,
            email_omitted_count=email_omitted_count,
        ),
        "html": rendered_html,
        "metadata": {
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "filter_mode": filter_mode,
            "scanned_count": len(weekly_events),
            "included_count": len(source_included),
            "omitted_count": len(weekly_events) - len(source_included),
            "included_event_ids": [
                event.link.rsplit("/", 1)[-1] if event.link else event_identity(event)
                for event in source_included
            ],
            "included_occurrence_ids": [
                event_identity(event) for event in source_included
            ],
            "html_bytes": len(rendered_html.encode("utf-8")),
            "full_card_count": len(full_event_ids),
            "compact_card_count": len(email_cards) - len(full_event_ids),
            "email_omitted_count": email_omitted_count,
            "truncated_description_count": sum(card.truncated for card in email_cards),
            "distance_priority_used": bool(distances)
            and (len(full_event_ids) < len(source_included) or email_omitted_count > 0),
            "full_card_event_ids": [
                identity
                for identity in (event_identity(card.event) for card in email_cards)
                if identity in full_event_ids
            ],
            "source_counts": dict(source_counts),
            "source_errors": list(source_errors),
            "source_warnings": list(source_warnings),
            "supplemental_age_failures": list(supplemental_age_failures),
            "supplemental_age_limitations": list(supplemental_age_limitations),
        },
    }
