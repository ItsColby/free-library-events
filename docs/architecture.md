# Architecture

## Runtime shape

```mermaid
flowchart TD
    Entry[Single profile entry] --> Coordinator[LibraryDataCoordinator]
    Feeds[Official RSS feeds] --> Coordinator
    Coordinator --> Snapshot[LibraryData snapshot]
    Coordinator --> Attempt[RefreshAttempt]
    Snapshot --> Status
    Attempt --> Status
    Snapshot --> CalendarItems[Shared calendar projection]
    CalendarItems --> Calendar[Home Assistant calendar]
    CalendarItems --> WebCal
    Snapshot --> Digest[Digest response with optional images]
    Household[Calendar, forecast and program cards from the caller] --> Digest
    Digest --> Memory[Photo shapes and program dates]
    Memory --> Status
    Digest --> Delivery[Caller-owned delivery]
```

The coordinator lives in `ConfigEntry.runtime_data`. Entry setup refreshes the sources before adding platforms and attempts to unload acquired platforms if platform setup fails or is cancelled. The globally registered response-only [`free_library_events.render_digest`](usage.md#interpret-the-response) action and HTTP route can outlive an entry. Their handlers require a loaded runtime. The integration reads official feeds only and does not scrape event detail pages.

See [tests by contract](development.md#start-with-the-affected-contract).

## Branch selection

The optional routing key stays in entry options, outside coordinator configuration and diagnostics. The picker and digest share a [route client](../custom_components/free_library_events/routes.py) for the [matrix API](https://giscience.github.io/openrouteservice/api-reference/endpoints/matrix/). Both use the full directory to keep selections private. See [when coordinates leave Home Assistant](usage.md#adjust-your-profile-and-matching).

Each form holds its own results through validation retries. Saving checks the entry against the snapshot taken before the lookup. A concurrent change aborts the save. A proposed key requires a successful route and confirmation in the checklist. Canceling discards the preview. Removing the key clears digest routing and leaves branch selections intact. The digest checks its entry again after routing and includes estimates and attribution in the HTML byte budget.

## Acquisition must prove its horizon

A source is a branch and official age-category pair keyed as `branch_code:age_category`. Each refresh plans sources using the birth date and Home Assistant's local date through 90 days ahead. For minors it adds all minor categories to find explicitly inclusive events. Adult and senior sources follow the overlapping local age windows. The plan keeps categories on both sides of any life-stage boundary in the horizon. Coverage recovery targets the [digest week's Sunday](usage.md#render-and-send-a-weekly-digest).

Base feeds are fetched concurrently through [`LibraryClient`](../custom_components/free_library_events/api.py), which uses Home Assistant's shared HTTP session, bounds requests, and parses off the event loop. The [publisher URL policy](../custom_components/free_library_events/model.py) applies to the initial request and every redirect.

The [coordinator](../custom_components/free_library_events/coordinator.py) expands unresolved capped sources through RSS feeds for `OFFICIAL_EVENT_TYPES`, prioritizing the digest week's relevant ages, then nearby age windows. Each source's timeout starts when it acquires a slot. A source or phase timeout reports `expansion_timeout` and discards that source's fetched shards.

After digest recovery, the coordinator uses remaining expansion slots for capped feeds that lack coverage through the 90-day planning horizon. That horizon selects feeds, not a cutoff for returned events. Each loaded coordinator attempts this at most once per source per local day. A source can go unqueried if earlier sources use all the slots. The coordinator keeps those rows apart from the source statuses: they add events but no coverage evidence, and a failure there cannot mark a week incomplete. Only rows on or after the base feed's last date are used, because the base feed is newer before it. The type feeds are capped too, so a frequent series such as storytimes can hide its later dates until nearer ones pass. The publisher's series feeds list some of them.

Availability marks come only from feed titles and descriptions. The integration misses statuses shown only on the publisher's event or calendar pages.

Without proof from expansion, a `BranchFeed` can prove coverage only if every published row parsed. Below the cap defined by [`BranchFeed.covers_through`](../custom_components/free_library_events/api.py), that is sufficient. A capped feed must also be date-ordered and end **strictly later** than the requested date.

Expansion proves coverage only if all official type requests succeed, every type feed parses completely in date order, and the union of type feeds recovers every base-feed occurrence. If each type feed proves the requested horizon, so does the expansion. Otherwise it proves coverage through the day before the earliest last event date among capped type feeds. This can cover the [status week](usage.md#check-coverage-and-recover) while leaving the following week incomplete. The proof assumes the publisher returns the earliest events first and assigns each event an official type.

Recovered rows contribute even when proof fails. Failures, malformed or unordered type feeds, capped type feeds, and missing base-prefix recovery remain separate evidence. Bounded examples appear in state attributes and digest metadata, while diagnostics retain all structured type-feed blockers.

## Normalization and matching preserve source meaning

[`parse_feed`](../custom_components/free_library_events/model.py) turns RSS rows into frozen `Event` records with publisher dates and start times and a safe, immutable description tree. Its text projection preserves source line and paragraph breaks for matching and calendar details. The parser recognizes wording for end times, durations, venues, rooms, and online or hybrid attendance. Recognized negations such as “not a virtual program” supply no online attendance evidence. Event and description links require bounded HTTP(S) URLs without credentials. Automatically loaded images require publisher-hosted HTTPS.

The parser requires an RSS document with exactly one channel, so XML error or challenge pages cannot become successful empty feeds. A valid channel with no items remains a valid empty feed. The parser skips individual rows with unusable dates, times, or oversized fields while retaining the original published count. A base feed whose published rows all fail parsing counts as an invalid source. The parser limits processing to 100 RSS items and rejects XML DTD and entity declarations, including multibyte encodings. Skipped rows and processing limits leave coverage incomplete.

Email and [calendar](usage.md#use-the-calendar) projections share venue labels, source wording, and hosting library context. They omit physical locations for online-only events. The email omits event directions for online-only events and conditional venues. A cancellation-only weather warning still allows directions to a fixed venue.

### Occurrence identity

```text
{event.link or event.title}:{branch.code}:{event_date ISO}:{start_time ISO}
```

The branch, date, and time distinguish occurrences when the publisher reuses a URL across branches or a recurring series. A source date or time change creates a new occurrence identity.

`merge_events` applies a deterministic, input-order-independent rule. It keeps the description tree with the longest text, using node count to break ties, and unions age-category provenance and safe related links from all duplicate rows. It fills available image, end-time, venue, and room fields. An inactive publisher title takes precedence over an overlapping active row, so a cancellation cannot disappear because another feed still carries older copy. See [how each consumer treats those titles](usage.md#adjust-your-profile-and-matching).

A digest card shows the program card's text or the main points of the publisher's description. Calendar links use the full event, so supporting wording and links outside the main points still count.

### Age fit

Matching is deterministic and evaluates age **on the event date**. It first considers explicit numeric age wording, then matching publisher categories and specific audience wording, followed by explicit inclusive language. Events before the birth date are excluded. Age and source-category windows consider only dates on or after birth; a wholly pre-birth window has no categories.

[Audience matching](../custom_components/free_library_events/matching.py) requires wording that identifies who can participate or describes a recognized program. Incidental mentions can refer to a topic or another role, so they supply no evidence of eligibility.

Explicit numeric ranges joined directly by `or`, such as “ages 3 to 5 or ages 6 to 8,” can describe alternative eligible ages. Each range needs its own age context or units. Intervening roles, session qualifiers, or paragraph breaks prevent the ranges from combining.

An open-ended minimum, such as “ages 5 and up,” excludes younger children but is not by itself a match for older ones. A rule that children below an age need an adult with them is not an upper age limit.

[`AGE_CATEGORY_WINDOWS`](../custom_components/free_library_events/model.py) gives publisher categories local month ranges with inclusive starts and exclusive ends. [Match mode](usage.md#adjust-your-profile-and-matching) and the age leeway apply to results through `FILTER_MODE_FITS` independently of acquisition.

## Projections have different clocks and guarantees

[`LibraryData`](../custom_components/free_library_events/coordinator.py) is the cached data snapshot. [`RefreshAttempt`](../custom_components/free_library_events/coordinator.py) records the latest completed base-source refresh. Both are immutable and their nested mappings are detached and read-only. Refresh, attempt, image-expiry, and HTTP/calendar modification timestamps use UTC.

The status entity keeps an immutable projection for property reads. It rebuilds on coordinator updates, consecutive failed-attempt notifications, local Monday midnight, and a Home Assistant timezone change. It writes state only when the projection changes and removes its scheduled callback when unloaded. Cached re-evaluation avoids source requests and keeps the week current during an outage. The status checks the week in progress rather than the next digest week: a capped feed often cannot prove the following Sunday until late in the week, so judging that week from Tuesday on would report routine publisher lag as a coverage problem.

The [Home Assistant calendar](../custom_components/free_library_events/calendar.py) and [WebCal](../custom_components/free_library_events/webcal.py) share the coordinator's calendar projection for the current snapshot and matching settings. Put shared calendar formatting in [`build_calendar_items`](../custom_components/free_library_events/calendar_data.py). The native calendar selects the current or next event and events overlapping a query. A Sunday event ending on Monday belongs to the digest week ending on Sunday and can overlap a Monday calendar query.

The Home Assistant calendar, WebCal, and the digest's Google Calendar links share UTC start and end instants. Ambiguous source times use the first occurrence, and skipped times move forward by the DST gap. Published clock ranges can cross midnight. Published durations and the [`calendar_duration_minutes` fallback](usage.md#adjust-your-profile-and-matching) use elapsed minutes. Each projection labels a fallback end.

## Recovery retains evidence without concealing failure

A refresh with at least one successful base feed rebuilds the snapshot from successful sources and expansions. Extra calendar rows may come from a successful expansion earlier today or yesterday. Failed base sources contribute errors instead of older rows. If every base source fails, the coordinator fails the update and retains its previous snapshot, if any. The event cache is memory-only. See [coverage and recovery](usage.md#check-coverage-and-recover) for how each consumer handles failure.

The first failure in a complete-failure streak can receive a five-minute expedited retry only when all failures are retryable transport/HTTP failures and setup has finished. Policy, TLS, parsing, and unsafe-source failures do not qualify. Later failures in the same streak use Core's normal scheduling; any successful base-source refresh resets the streak. Setup retry scheduling belongs to Home Assistant Core.

Manual refresh and forced digest rendering share the coordinator's debounced completion wait and join any active refresh. A canceled caller or ten-minute wait timeout does not cancel the shared source refresh. Unload releases waiters and prevents them from treating an unloaded coordinator as a successful result.

## A digest is a response with optional temporary files

The [digest action](usage.md#render-and-send-a-weekly-digest) captures the profile, options, and coordinator before a forced refresh. It rejects the result if the entry unloaded, the runtime was replaced, or settings changed during the wait. The action selects active weekly events and age matches once from the immutable `LibraryData` snapshot used for coverage metadata and `fetched_at`. Image downloads use a distance-sorted copy of the matches, leaving the chronological order for email rendering.

Event details, registration, directions, and Google Calendar creation are user-followed links. Google Calendar creation links give their 4,096-character budget first to the official listing and required location and fallback-duration context, then to optional related links and description text. If the required content exceeds the budget, the email omits the creation link and keeps the official listing.

[`digest.py`](../custom_components/free_library_events/digest.py) decides what the email says and [`email_render.py`](../custom_components/free_library_events/email_render.py) how it looks, as HTML and plain text. The digest must remain readable in clients that ignore responsive CSS, so the HTML uses none: photo sizes come from each photo's shape and the measured [letter widths](../custom_components/free_library_events/letter_widths.py) of the text beside it. See the [email tests](../tests/test_weekly_email.py).

The caller names the household calendar and forecast entities and passes the days-off rules and [program cards](usage.md#write-cards-for-recurring-programs), so entry options hold no household detail. [`household_read.py`](../custom_components/free_library_events/household_read.py) reads both entities through their response actions with the caller's context. A calendar failure appears in the email; a forecast failure only leaves the forecast out. A program card applies only while the listing still matches it, so a changed program falls back to the publisher's words.

[`EmailMemory`](../custom_components/free_library_events/email_memory.py) stores the shapes of listed photos, when each program card was last listed, and the current program notices. A card first seen without a listing counts from that day. Only a render with program cards and complete listings updates the notices.

The first successful setup or automatic refresh with matching images, from the day before the digest week through its Monday, starts one background batch per loaded entry for that digest week. Polls joined by an explicit refresh skip preparation to avoid duplicate requests during rendering. Preparation uses the same selection and distance order as the digest. Each unique URL gets at most one direct request, without redirects. The coordinator keeps only supported images with an explicit HTTP freshness lifetime in memory. Unloading cancels preparation. Restarting or reloading loses the batch, and the next week's automatic refresh replaces it.

With [embedding enabled](usage.md#include-inline-event-images), [`email_images.py`](../custom_components/free_library_events/email_images.py) deduplicates URLs, limits downloads, and revalidates redirects. A fresh prepared image for the same week and URL replaces a download, and an expired one stands in when the download fails. The render never waits for preparation. Supported file signatures identify image types. Cards use images from the resulting map keyed by source URL. Stored images carry a CID. Transient request failures, batch limits, and storage failures can retain the remote URL. Invalid data, unsafe redirects, missing images, and per-file oversize failures omit the image. With embedding disabled, cards use the event's remote image.

The [image store](../custom_components/free_library_events/email_images.py) owns run directories, rollback, and cleanup eligibility. CID values use attachment basenames, and only images referenced by final HTML are returned. The [storage task](../custom_components/free_library_events/__init__.py) schedules cleanup even if the caller cancels during writes. Later embedded renders attempt to purge stale runs, and startup can purge runs at the current location before expiry. Setup and rendering continue if the image directory is unreadable. Filesystem errors or downtime can delay removal.

## WebCal is a revocable read capability

GET and HEAD on `/api/free_library_events/calendar/{token}.ics` have the same [entry and token requirements](usage.md#check-coverage-and-recover) and return the same cache metadata. `ETag` hashes the body, and `Last-Modified` uses the later of the snapshot and entry modification time. `If-None-Match` takes precedence over `If-Modified-Since`. The cache policy is `private, max-age=300, must-revalidate`.

The options flow generates a token with `token_urlsafe(32)` when enabling a subscription without one or rotating it. Submitting a staged subscription URL aborts if entry data or options changed since staging.

The serializer uses deterministic RFC 5545 content, escaped text, CRLF line endings, and UTF-8-safe line folding. Calendar UIDs append `@free-library-events.home-assistant` to the shared occurrence identity. Entries are transparent, published events. The feed omits attendance and upstream revision sequences.

[Diagnostics](../custom_components/free_library_events/diagnostics.py) use allow-listed error categories. Invalid stored configuration produces `config: null` and the fixed `invalid_config` category without exposing the rejected values. Home coordinates and calculated branch distances stay out of logs, persistence, and action metadata.

## Persistent identity and change boundaries

Entry data holds the profile, and entry options hold behavior and subscription settings. [`normalize_profile` and `normalize_options`](../custom_components/free_library_events/config.py) validate both UI and runtime reads. The WebCal token stays in options and is excluded from effective runtime config.

See the [entry migration](../custom_components/free_library_events/__init__.py) for supported upgrade paths. Restore a pre-upgrade backup if rolling back. For older shapes (per-branch booleans or combined settings), install a release that migrates them before upgrading.

The config entry unique ID is `free_library_events`, the service-device identity is `(free_library_events, free_library_events)`, and entity unique IDs are `free_library_events_calendar`, `free_library_events_status`, and `free_library_events_refresh`. Home Assistant users may rename their visible entity IDs.

The native [profile reconfiguration flow](../custom_components/free_library_events/config_flow.py) reloads only when profile data changes. See the [subscription reload exception](usage.md#adjust-your-profile-and-matching) for options.

Parser and matching changes must stay consistent across the digest, status counts, and both calendars.
