# Use Free Library Events

## Adjust your profile and matching

Open **Free Library Events** in **Settings > Devices & services**.

Use **Configure > Library branches** to select at least one branch for both calendars and the weekly digest. The checklist keeps your current selections. Each additional branch adds feed requests at every refresh.

To compare walks and drives from home, open **Configure > Route distances** and enter a [free HeiGIT API key](https://account.heigit.org/). Review the weekly digest switch and save the checklist to keep the key. Cancel to discard the preview. Return to **Route distances** to replace or remove the key, or leave the field blank to change only the switch. Digest estimates start on for new keys and stay off for previously saved keys until enabled.

**Configure > Library branches** shows every branch, shortest walk first when available. With a saved key, **Configure > Branches by walking time** narrows the checklist for one visit. Enter a maximum in minutes (initially 20). Previously selected branches stay visible even outside the limit. Only checked branches are saved. If no walking times are available, the checklist shows all branches.

The preview, each keyed checklist and each enabled digest render with matching branch events send the Home Assistant home coordinates and all branch coordinates to [openrouteservice](https://api.heigit.org/) once for walking and once for driving. No profile details, events or branch selections are sent. Routes use approximate branch locations and [modeled speeds](https://giscience.github.io/openrouteservice/technical-details/travel-speeds/) without live traffic. Times round up to whole minutes. A dash means a missing route. Feed refreshes alone never request routes.

With digest estimates enabled, recipients can see one travel time from home for each event at a branch: the walk when it is within **Longest walk**, otherwise the drive. An event whose place depends on the weather shows the time to its branch. Check the listing for off-site locations the integration may have missed. Routing failures leave the digest usable and do not affect coverage warnings or event priority.

Use **Reconfigure** to change your display name or birth date. The name personalizes the digest and must contain 1–80 characters. Enter a valid birth date no later than today.

Use **Configure > Matching, timing and email** for these options. Changes to matching, timing, the profile or selected branches reload the integration. Calendar subscription and routing key changes take effect without a reload.

| Setting | Default | Allowed values and effect |
| --- | --- | --- |
| **Age-match mode** | `Recommended` | See the modes below. Applies to the digest and both calendars. |
| **Age leeway (months)** | `6` | Whole number from 0–24. Keeps an event whose stated age range misses the person's age by up to this many months. `0` follows stated ages exactly. Applies in Recommended. |
| **Fallback event duration (minutes)** | `60` | Whole number from 15–240. Supplies a calendar end time only when no end time was recognized in the feed. |
| **Automatic refresh interval (seconds)** | `21600` (6 hours) | Whole number from 900–86400, equivalent to 15 minutes to 24 hours. |
| **Longest walk (minutes)** | `30` | Whole number from 0–180. The digest shows the walk to branches this close and the drive to others. Needs digest estimates. |
| **Extra favorites** | None | Program or branch names to mark as favorites in the digest. A program found twice in the past year on the [household calendar](#add-your-calendar-and-forecast) becomes one by itself. |

Matching runs locally against the age on each event date, so birthdays need no profile update. Published age ranges take precedence.

| Mode | What it includes |
| --- | --- |
| **Strict** | The strongest matches from an explicit age range, a matching category, or age-specific wording. |
| **Recommended** | Strict matches plus recognized inclusive wording and possible matches, such as an appropriate playgroup, and years-only upper age limits for children under three (see below). |

Both modes exclude an age range that is incompatible by more than the age leeway. For children under three, recognized years-only upper limits of six or greater, such as “ages 6 and under,” match only in Recommended, even when the child meets the stated limit. An “and under” limit needs an age word or unit, such as “ages,” “children” or “months.” Events marked canceled, cancelled, postponed, or rescheduled in the title leave both calendars. The digest still lists them, marked, for its own week. See the [age-based source plan](architecture.md#acquisition-must-prove-its-horizon).

## Use the calendar

The integration creates **Calendar**, **Status**, and **Refresh events** entities. Typical entity IDs are `calendar.free_library_events_calendar`, `sensor.free_library_events_status`, and `button.free_library_events_refresh_events`; use the IDs shown in your own entity registry if they differ.

The read-only Home Assistant calendar shows cached matches, including separate occurrences of a series and events beyond the digest week. Each refresh checks the base feeds. Spare requests look beyond their limits at most once per source per local day while the integration stays loaded. Later listings can be missing or out of date, especially if many feeds reach their limits or a request fails. Browsing a wider date range does not fetch more events.

Event times use Philadelphia's `America/New_York` time zone, and fallback ends are marked as placeholders. A title starts with `🚫 Full |` or `⏳ Waitlist |` when the listing's title or description plainly says the event is full; the weekly email shows a red **Full** or **Waitlist** tag on the same events. No mark does not mean places are left. Descriptions retain the publisher's age listing and official link. They identify the hosting branch for explicitly named off-site or weather-dependent venues. For weather-dependent venues, the calendar marks the location as conditional and keeps the publisher’s wording.

Save the prefilled form from a digest's Google Calendar link to make a one-time copy. If the [creation link is missing](architecture.md#a-digest-is-a-response-with-optional-temporary-files), open the official listing. [Subscribe](#subscribe-from-another-calendar-app) to receive later changes.

## Subscribe from another calendar app

1. Open **Configure > Calendar subscription**.
2. Turn on **Enable calendar subscription** (off by default) and set **Calendar name** if desired. The default is `Free Library Events`; names must contain 1–80 characters.
3. Continue to **Calendar subscription URL**. Copy the HTTP(S) URL, or the `webcal://` URL for an app that supports it.
4. Select **Submit** on the URL screen to save the settings. Displaying or copying a preview does not enable it.
5. Add the URL using your calendar app's subscription or “from URL” feature.

Subscription requests serve the [Home Assistant calendar's cached matches](#use-the-calendar) without starting a refresh. The feed advertises the configured refresh interval. Each calendar app decides when to poll and display changes.

Home Assistant's external or cloud address is preferred; an internal address is used when no external address is available. The form identifies which it found. The subscribing app or service must be able to reach that address. An internal URL may work for a device on your network while being unreachable to a cloud calendar service. If no address can be obtained, configure a Home Assistant URL and reopen the form.

For external subscribers, configure a reachable HTTPS route without interactive login. Restrict any proxy authentication exception to `/api/free_library_events/calendar/`.

**Treat the complete subscription URL as a password**, including in calendar app and proxy logs. Anyone holding it can read the selected events and chosen calendar name without signing in, which can reveal interests or profile information. The feed includes your profile name or birth date only if you put them in the calendar name.

To replace an exposed URL, select **Configure > Regenerate calendar subscription URL**, continue, and submit the replacement URL screen. Saving invalidates the old URL; subscribers must use the new one. To stop publication, turn off **Enable calendar subscription** and save. This removes the token. Unsubscribing or disabling publication does not erase events already copied by another app. If another settings change invalidates an open form, reopen **Configure** and try again with the current settings.

## Render and send a weekly digest

`free_library_events.render_digest` returns email content and metadata for exactly one loaded integration entry. The caller owns delivery, including scheduling, recipients, credentials, send conditions, and deduplication. The action accepts no recipient or date-range parameter.

The local date in Home Assistant after any forced refresh selects the digest week. Monday selects the week beginning that day. Tuesday through Sunday select the following week. Events are selected by their published start dates.

### Preview the response

In Home Assistant's action tool, select **Free Library Events: Render weekly digest**. In a script or automation, capture the response with `response_variable`, as in the [SMTP example](#send-html-email-with-smtp).

| Input | Default | Meaning |
| --- | --- | --- |
| `force_refresh` | `true` | Wait for a completed refresh. Complete source failure or [changes to the loaded entry during refresh](architecture.md#a-digest-is-a-response-with-optional-temporary-files) fail the render. Partial success can return coverage warnings. |
| `embed_images` | `false` | When enabled, download supported publisher images and prepare temporary inline attachments. |
| `calendar`, `weather`, `days_off` | None | Add your [calendar and forecast](#add-your-calendar-and-forecast). |
| `programs` | None | Your own [cards for recurring programs](#write-cards-for-recurring-programs). |

With `force_refresh: false`, the action requires a cached snapshot. Check its `metadata.fetched_at` and [coverage warnings](#check-coverage-and-recover).

### Add your calendar and forecast

Pass `calendar` and `weather` entities to fit the digest to the household. The calendar marks events already on it, timed entries that overlap an event, past visits and favorites. The digest shows the titles of overlapping entries to every recipient. The forecast appears beside each day it covers.

`days_off` lists rules that find weekdays off on that calendar. Each `match` is a case-insensitive regular expression tested on the entry title. Give a `person` for one person's day off or a `label` for everyone's, and set `all_day: true` to ignore timed entries.

```yaml
calendar: calendar.household
weather: weather.outside
days_off:
  - match: daycare closed
    label: No daycare
  - match: ^alex pto$
    person: Alex
    all_day: true
```

If the calendar can't be read, the digest says that days off are not shown, and `metadata.calendar_available` is `false`. A missing forecast is left out. Both failures write a warning to the log.

### Write cards for recurring programs

A program card replaces a long recurring description with your own short one.

```yaml
programs:
  - title: Example Storytime
    text: Songs and stories, then time to play.
    needs:
      - playtime
    ends: "11:30"
    visits:
      - "2026-05-30"
```

| Field | Meaning |
| --- | --- |
| `title` | The program's listed title. Case, punctuation and small words don't matter. |
| `text` | The description to show. |
| `needs`, `photo` | Phrases the listing must still contain, and part of its image URL. If either no longer matches, the digest returns to the library's own words. Give at least one, or the card also covers a changed program. |
| `ends` | The usual end time, in quotes, for a listing without one. Ignored on a date that starts later. |
| `park`, `park_from` | Where the program meets in warm weather, and the forecast high from which it does. |
| `visits` | Past visits that aren't on the calendar. |

Each render that receives `programs` also compares them with every listed event. The [Status sensor](#check-coverage-and-recover) then lists carded programs missing from every listing for four weeks in `stopped_programs`, and programs suited to the person's age with at least three listed dates and no card in `new_programs`. A render with failed or incomplete listings leaves both lists alone, unless only the library's item limit on later dates makes them incomplete. After you edit the cards, run the action once with them to update both lists.

### Send HTML email with SMTP

Set up Home Assistant's [SMTP integration](https://www.home-assistant.io/integrations/smtp/) and replace `notify.library_email` with your recipient's notify entity in the [`smtp.send_message` action](https://www.home-assistant.io/actions/smtp.send_message/). Test the automation before enabling its weekly schedule in Home Assistant's time zone.

```yaml
alias: Weekly library events email
triggers:
  - trigger: time
    at: "18:00:00"
conditions:
  - condition: time
    weekday:
      - sun
actions:
  - action: free_library_events.render_digest
    data:
      force_refresh: true
      embed_images: false
    response_variable: digest
  - action: smtp.send_message
    target:
      entity_id: notify.library_email
    data:
      title: "{{ digest.subject }}"
      message: "{{ digest.message }}"
      html: "{{ digest.html }}"
mode: single
```

A failed render stops the send. Partial digests are sent with their coverage warnings. To suppress mail with source failures or current-age coverage warnings, add this condition between the two actions:

```yaml
- condition: template
  value_template: >-
    {{ not digest.metadata.source_errors
       and not digest.metadata.source_warnings }}
```

That condition permits healthy supplemental feed limits. Also require `not digest.metadata.supplemental_age_limitations` to suppress those digests. These conditions use the [digest week's coverage](#check-coverage-and-recover) and cannot prove the publisher listed every event. Gate a Tuesday-through-Sunday run on this metadata rather than the **Status** sensor, because that run covers the following week.

For a plain-text notification, send `digest.subject` as `title` and `digest.message` as `message` through your notification action. HTML support varies by notification integration.

### Include inline event images

To use SMTP attachments, configure [Local Media](https://www.home-assistant.io/integrations/media_source/#local-media) and ensure Home Assistant can write to the selected media directory. Change the render input to `embed_images: true` and add this field alongside `title`, `message`, and `html` in the SMTP action:

```yaml
attachments: "{{ digest.attachments }}"
```

Pass `digest.attachments` as a whole to preserve the media-source references and matching Content-IDs. `digest.images` contains local paths for other consumers.

The integration stores images in `.free_library_events_email` under the authenticated Local Media directory with ID `local`, or the first ID in alphabetical order. Without Local Media, it uses Home Assistant's public `www` directory and returns an empty `attachments` list.

Send immediately after rendering. `metadata.image_expires_at` reports the scheduled one-hour expiry when files were stored. See [image fallback and cleanup](architecture.md#a-digest-is-a-response-with-optional-temporary-files).

Embedding supports GIF, JPEG, PNG, and WebP, within the count and size limits in [`email_images.py`](../custom_components/free_library_events/email_images.py). On Sundays and Mondays, the integration [prepares matching images](architecture.md#a-digest-is-a-response-with-optional-temporary-files) in memory during a regular feed refresh, within these same limits. Preparation runs even if you never request attachments. A send before Sunday's first automatic refresh relies on downloads at render time.

The action downloads missing or expired images when embedding is on, and reuses an expired prepared image if its new download fails. If neither is available, the email can reference the remote image and its display depends on the mail client. With embedding off, cards may reference remote publisher images that the mail client can fetch.

## Interpret the response

The response always contains `subject`, `message` (plain text), `html`, and `metadata`. When `embed_images: true`, it also contains `images` and `attachments`, even when those lists are empty.

| Fields | Meaning |
| --- | --- |
| `week_start`, `week_end`, `filter_mode`, `fetched_at` | The requested week, match mode, and timestamp of the cached fetch used for this digest. |
| `scanned_count`, `included_count`, `omitted_count` | Occurrences in that week, those accepted by the age filter, and those rejected by it. All three include events marked canceled. These are not a count of every event offered by the library. |
| `included_event_ids`, `included_occurrence_ids` | Event IDs use the last source-URL component or fall back to occurrence identity when the URL is absent. Series can repeat event IDs. Use [occurrence IDs](architecture.md#occurrence-identity) to distinguish dates. |
| `source_counts` | Deduplicated cached events by branch before weekly, age, and cancellation filtering. A missing branch is not a confirmed zero. |
| `source_errors`, `source_warnings` | Unavailable current-age feeds and current-age coverage warnings; operational supplemental failures also appear in `source_warnings`. |
| `supplemental_age_failures`, `supplemental_age_limitations` | Failures in additional age feeds, separated from healthy but incomplete feed coverage. |
| `expanded_capped_sources` | Evidence from attempts to recover events beyond a capped base feed, including remaining failures, blockers, and `coverage_through`, the date the recovered events are proven complete through, which can be earlier than the requested week's end. |
| `html_bytes` | Email size. |
| `calendar_available` | `false` when the named calendar could not be read. |

With image embedding requested, `image_download_count` counts unique images requested, including those skipped by limits. `prepared_image_count` counts images reused from memory before storage. Metadata also includes `embedded_image_count`, `smtp_attachment_count`, `image_download_failure_count`, `image_download_failure_examples`, and `image_expires_at`.

For a missing image, compare `metadata.image_preparation` with the render's download failures. This snapshot describes the whole batch for that week when the render began. Download the integration's diagnostics for a current snapshot. A null batch means no preparation is available. A null `completed_at` means the batch hasn't finished.

The snapshot counts attempted requests and shows how many stored images are still fresh or have expired. In `error_category_counts`, `cloudflare_challenge` means Cloudflare marked the response as a challenge. A plain forbidden response appears as `http_403`. `cache_policy` means the response lacked a usable caching policy, and `already_expired` means it was stale on arrival. The snapshot omits event names, URLs and response headers.

The email lists every match. Above the size in [`digest.py`](../custom_components/free_library_events/digest.py), it only shortens calendar links, and a mail app may show the rest behind a link. The subject's count leaves out canceled events, which stay listed.

## Check coverage and recover

A calendar or digest can be empty when source coverage is incomplete. The **Status** sensor describes the current Monday-through-Sunday week in Home Assistant's time zone. Use `source_warnings` and `source_errors` to judge coverage for the [digest's selected week](#render-and-send-a-weekly-digest). Check official listings for dates outside the status week and before making plans, including eligibility, registration, availability, accessibility, and changes.

| Displayed state | Meaning |
| --- | --- |
| **OK** (`ok`) | No detected current-age or supplemental coverage problem for that week. It is not a guarantee of a complete library schedule. |
| **Limited** (`limited`) | Current-age coverage has no detected problem, but otherwise healthy supplemental feeds may omit later inclusive events. |
| **Partial** (`partial`) | A relevant source failed, current-age coverage is incomplete, or supplemental data has an operational or parsing problem. |
| **Error** (`error`) | The latest refresh failed completely. |

The most useful attributes are `last_refresh` (the cached-data timestamp), `last_attempt` (the latest attempt, including failures), `week_events` (age matches for that week), and `cached_events` / `cached_events_by_branch` (unfiltered cache counts). `current_age_coverage_complete`, `supplemental_age_coverage_complete`, and the warning/failure lists explain the coverage state. Attempt counts and `last_attempt_error_categories` help distinguish current request failures from older cached results.

| Symptom | Next step |
| --- | --- |
| A known event is missing | Check its official date, branch, age wording, and cancellation status; then check coverage warnings. Try another match mode only if its inclusion rules fit what you want. |
| Status is Limited | Read the supplemental limitations and check the official branch calendar for missing later events. More frequent polling cannot remove a publisher feed cap. |
| Status is Partial or Error | Press **Refresh events** and wait for the result. Inspect `last_attempt` and its error categories if the request fails. Home Assistant retries automatically. |
| Setup is retrying and entities are absent | Inspect the setup error and access to the library feeds. The refresh button appears after setup succeeds. |
| The digest action reports unavailable data or changed settings | Wait for a successful setup/refresh or completed reload, then run it again. |
| SMTP sends text but images are missing | Check the [attachment setup and expiry](#include-inline-event-images). Compare `embedded_image_count` with `smtp_attachment_count`, which can differ without Local Media, and check the mail client's image policy. |
| A subscription does not update | Check reachability from the subscriber, publication settings, URL rotation, and [polling](#subscribe-from-another-calendar-app). |

After a complete failure, the native calendar becomes unavailable. **Status** reports the latest refresh outcome, and **Refresh events** remains available. The coverage flags and the digest's `source_warnings` and `source_errors` still describe the retained snapshot, so the flags can remain true. A subscription with a loaded entry or a digest with `force_refresh: false` can still use that cache. Check `last_refresh` before relying on it. `expedited_retry_scheduled` records whether the failed attempt scheduled an [expedited retry](architecture.md#recovery-retains-evidence-without-concealing-failure).

For direct subscription troubleshooting, HTTP `404` means the token does not match an enabled, loaded entry; `304` means the conditional request found no change. Opening the URL successfully proves reachability from that client only.

## Privacy and removal

The display name and birth date stay in Home Assistant configuration and are not sent to the library. Feed requests reveal selected branches and age categories to the library, together with ordinary network request information. The configured Home Assistant location is used locally to rank branches by distance. It is not sent to the library. [Optional route lookups](#adjust-your-profile-and-matching) send your home coordinates to openrouteservice. Rendered digests contain the person's name, and with a [household calendar](#add-your-calendar-and-forecast) its days off and overlapping entries, so notification recipients and retained automation traces may receive that information. See [subscription security](#subscribe-from-another-calendar-app) for what its URL exposes.

Removing the integration deletes what it stored about programs and photo shapes. Delivered email, calendar copies, Home Assistant backups, and retained history or traces survive uninstall. [Temporary image cleanup](#include-inline-event-images) can still be pending. To clean up image leftovers manually, remove only this integration's `.free_library_events_email` directory in the media directory it used and its fallback directory under `www`, if present.
