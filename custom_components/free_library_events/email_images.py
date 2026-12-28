"""Bounded, deterministic image preparation for SMTP CID embedding."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
import urllib.parse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.mime.image import MIMEImage
from email.utils import parsedate_to_datetime
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from uuid import uuid4

import aiohttp
from PIL import Image

from .model import Event, clean_image_url

# Import every format plugin now, in the executor that imports this module,
# so the first image read on the event loop imports none.
Image.init()

EMAIL_IMAGE_DIRECTORY = ".free_library_events_email"
IMAGE_CACHE_TTL_SECONDS = 60 * 60
MAX_EMBEDDED_IMAGES = 20
MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_REQUEST_CONCURRENCY = 4
MAX_IMAGE_REDIRECTS = 2
REMOTE_FALLBACK_HTTP_STATUSES = frozenset({403, 408, 425, 429})
MAX_FAILURE_EXAMPLES = 3

_MANAGED_MARKER = ".managed-by-free-library-events"
_RUN_DIRECTORY_PATTERN = re.compile(r"^run-[0-9a-f]{32}$")
SUBTYPE_EXTENSIONS = {
    "gif": ".gif",
    "jpeg": ".jpg",
    "png": ".png",
    "webp": ".webp",
}


@dataclass(frozen=True, slots=True)
class DownloadedImage:
    """One validated publisher image held in memory before storage."""

    source_url: str
    content: bytes
    extension: str
    width: int | None = None
    height: int | None = None
    fresh_until: float = 0


@dataclass(slots=True)
class ImagePreparation:
    """One week's background batch, including its progress and cache."""

    week_start: date
    images: dict[str, DownloadedImage] = field(default_factory=dict, repr=False)
    errors: Counter[str] = field(default_factory=Counter)
    attempted: int = 0
    completed_at: datetime | None = None

    def summary(self) -> dict[str, object]:
        """Snapshot aggregate outcomes without event or request details."""

        now = time.time()
        fresh = sum(image.fresh_until > now for image in self.images.values())
        return {
            "week_start": self.week_start.isoformat(),
            "completed_at": self.completed_at.isoformat()
            if self.completed_at
            else None,
            "attempted_count": self.attempted,
            "fresh_count": fresh,
            "expired_count": len(self.images) - fresh,
            "error_category_counts": dict(self.errors),
        }


@dataclass(frozen=True, slots=True)
class ImageDownloadBatch:
    """Bounded image-download result."""

    images: tuple[DownloadedImage, ...]
    requested_count: int
    failure_count: int
    failure_examples: tuple[str, ...]
    fallback_urls: tuple[str, ...] = ()

    @property
    def ratios(self) -> dict[str, float]:
        """Return each measured photo's width divided by its height."""

        return {
            image.source_url: image.width / image.height
            for image in self.images
            if image.width and image.height
        }


@dataclass(frozen=True, slots=True)
class StoredImageBundle:
    """Stored images and the CID mapping used by the digest renderer."""

    source_url_to_cid: dict[str, str]
    paths: tuple[str, ...]
    run_directory: Path | None


class _ImageDownloadError(ValueError):
    """A classified image failure with an explicit remote-fallback policy."""

    def __init__(
        self, category: str, message: str, *, allow_remote_fallback: bool
    ) -> None:
        super().__init__(message)
        self.category = category
        self.allow_remote_fallback = allow_remote_fallback


def _image_extension(content: bytes) -> str:
    """Return an email-safe extension after stdlib MIME signature detection."""

    try:
        subtype = MIMEImage(content, _encoder=lambda _: None).get_content_subtype()
    except TypeError:
        return ""
    return SUBTYPE_EXTENSIONS.get(subtype, "")


def _image_dimensions(content: bytes) -> tuple[int, int] | None:
    """Read image dimensions from the header without decoding pixels."""

    try:
        with Image.open(BytesIO(content)) as image:
            width, height = image.size
    except OSError, ValueError, Image.DecompressionBombError:
        return None
    return (width, height) if 0 < width <= 100_000 and 0 < height <= 100_000 else None


def _fresh_until(response: aiohttp.ClientResponse, started: float) -> float | None:
    """Reuse only direct, explicitly fresh responses for the same HTTP client."""

    headers = response.headers
    if any(value.lower() != "accept-encoding" for value in headers.getall("Vary", [])):
        return None
    directives = ",".join(headers.getall("Cache-Control", [])).lower()
    if "no-store" in directives or "no-cache" in directives:
        return None
    try:
        age = headers.get("Age", "0")
        if not age.isdecimal():
            return None
        date = (
            parsedate_to_datetime(headers["Date"]).timestamp()
            if "Date" in headers
            else started
        )
        origin = min(started - int(age), date)
        if "max-age" in directives:
            ages = re.findall(r'(?:^|,)\s*max-age="?([0-9]+)"?\s*(?=,|$)', directives)
            if len(ages) == 1 and directives.count("max-age") == 1:
                return origin + int(ages[0])
            return None
        if "Expires" in headers:
            return origin + (
                parsedate_to_datetime(headers["Expires"]).timestamp() - date
            )
    except ValueError, OverflowError, OSError:
        return None
    return None


async def _read_image(response: aiohttp.ClientResponse) -> bytes:
    if response.content_length is None or response.content_length <= MAX_IMAGE_BYTES:
        try:
            await response.content.readexactly(MAX_IMAGE_BYTES + 1)
        except asyncio.IncompleteReadError as err:
            return err.partial
    raise _ImageDownloadError(
        "file_size_limit",
        "image exceeds the per-file size limit",
        allow_remote_fallback=False,
    )


async def _async_download_one(
    session: aiohttp.ClientSession,
    source_url: str,
    *,
    preparing: bool = False,
) -> DownloadedImage:
    """Download and validate one image through a bounded trusted redirect chain."""

    current_url = source_url
    try:
        for redirect_count in range(MAX_IMAGE_REDIRECTS + 1):
            started = time.time()
            async with session.get(
                current_url,
                allow_redirects=False,
                headers={"User-Agent": "HomeAssistant Free Library Events"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if not preparing and 300 <= response.status < 400:
                    location = response.headers.get("Location", "")
                    redirected_url = clean_image_url(
                        urllib.parse.urljoin(current_url, location)
                    )
                    if not redirected_url or redirect_count == MAX_IMAGE_REDIRECTS:
                        raise _ImageDownloadError(
                            "redirect",
                            "unsafe or excessive image redirect",
                            allow_remote_fallback=False,
                        )
                    current_url = redirected_url
                    continue
                if preparing and response.headers.get("cf-mitigated") == "challenge":
                    raise _ImageDownloadError(
                        "cloudflare_challenge",
                        "Cloudflare challenge",
                        allow_remote_fallback=True,
                    )
                if response.status != 200:
                    raise _ImageDownloadError(
                        f"http_{response.status}",
                        f"HTTP {response.status}",
                        allow_remote_fallback=(
                            response.status >= 500
                            or response.status in REMOTE_FALLBACK_HTTP_STATUSES
                        ),
                    )
                expiry = 0.0
                if preparing:
                    deadline = _fresh_until(response, started)
                    if deadline is None or deadline <= time.time():
                        raise _ImageDownloadError(
                            "cache_policy" if deadline is None else "already_expired",
                            "image requires a fresh request",
                            allow_remote_fallback=True,
                        )
                    expiry = deadline
                content = await _read_image(response)
                break
    except TimeoutError, aiohttp.ClientError:
        raise _ImageDownloadError(
            "request_failed",
            "publisher image request failed",
            allow_remote_fallback=True,
        ) from None
    extension = _image_extension(content)
    if not extension:
        raise _ImageDownloadError(
            "unsupported_image",
            "response is not a supported email image",
            allow_remote_fallback=False,
        )
    width, height = _image_dimensions(content) or (None, None)
    return DownloadedImage(source_url, content, extension, width, height, expiry)


def _image_requests(events: Sequence[Event]) -> list[tuple[str, str]]:
    requests_by_url: dict[str, str] = {}
    for event in events:
        if source_url := clean_image_url(event.image_url):
            requests_by_url.setdefault(source_url, event.title)
    return list(requests_by_url.items())


async def async_prepare_images(
    session: aiohttp.ClientSession,
    events: Sequence[Event],
    batch: ImagePreparation,
) -> None:
    """Stage a single batch without holding up polling or a concurrent render."""

    remaining = MAX_TOTAL_IMAGE_BYTES
    for url, _title in _image_requests(events)[:MAX_EMBEDDED_IMAGES]:
        if not remaining:
            break
        batch.attempted += 1
        try:
            image = await _async_download_one(session, url, preparing=True)
        except _ImageDownloadError as err:
            batch.errors[err.category] += 1
            continue
        if len(image.content) <= remaining:
            batch.images[url] = image
            remaining -= len(image.content)
        else:
            batch.errors["batch_size_limit"] += 1
    batch.completed_at = datetime.now(UTC)


async def async_download_event_images(
    session: aiohttp.ClientSession,
    events: Sequence[Event],
    prepared: Mapping[str, DownloadedImage] | None = None,
) -> ImageDownloadBatch:
    """Download a bounded set of unique images used by the selected events."""

    requests = _image_requests(events)
    attempted = requests[:MAX_EMBEDDED_IMAGES]
    semaphore = asyncio.Semaphore(MAX_IMAGE_REQUEST_CONCURRENCY)

    async def download(url: str) -> DownloadedImage:
        image = prepared.get(url) if prepared else None
        if image and image.fresh_until > time.time():
            return image
        async with semaphore:
            try:
                return await _async_download_one(session, url)
            except _ImageDownloadError as err:
                # The publisher refuses some requests at random. An older copy of
                # the same photo beats a remote one the reader's app may not load.
                if image and err.allow_remote_fallback:
                    return image
                raise

    results = await asyncio.gather(
        *(download(url) for url, _title in attempted),
        return_exceptions=True,
    )

    images: list[DownloadedImage] = []
    failures: list[str] = []
    fallback_urls: list[str] = []
    total_bytes = 0
    for (source_url, title), result in zip(attempted, results, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            if isinstance(result, _ImageDownloadError):
                failures.append(f"{title}: {result}")
                if result.allow_remote_fallback:
                    fallback_urls.append(source_url)
            else:
                failures.append(f"{title}: unexpected image failure")
            continue
        if total_bytes + len(result.content) > MAX_TOTAL_IMAGE_BYTES:
            failures.append(f"{title}: digest image size limit reached")
            fallback_urls.append(source_url)
            continue
        total_bytes += len(result.content)
        images.append(result)

    skipped = requests[MAX_EMBEDDED_IMAGES:]
    failures.extend(
        f"{title}: digest image count limit reached" for _url, title in skipped
    )
    fallback_urls.extend(url for url, _title in skipped)
    return ImageDownloadBatch(
        images=tuple(images),
        requested_count=len(requests),
        failure_count=len(failures),
        failure_examples=tuple(failures[:MAX_FAILURE_EXAMPLES]),
        fallback_urls=tuple(fallback_urls),
    )


def store_downloaded_images(
    root_directory: Path,
    batch: ImageDownloadBatch,
) -> StoredImageBundle:
    """Store downloaded images in an integration-owned run directory."""

    if not batch.images:
        return StoredImageBundle({}, (), None)

    run_directory = root_directory / f"run-{uuid4().hex}"
    paths: list[str] = []
    source_url_to_cid: dict[str, str] = {}
    # Claim a fresh directory before rollback can remove anything. A name
    # collision or failed mkdir must never remove a pre-existing directory.
    run_directory.mkdir(parents=True)
    try:
        (run_directory / _MANAGED_MARKER).write_text(
            datetime.now(UTC).isoformat(), encoding="utf-8"
        )
        for index, image in enumerate(batch.images, start=1):
            filename = f"event-{index:02d}{image.extension}"
            path = run_directory / filename
            path.write_bytes(image.content)
            paths.append(str(path))
            source_url_to_cid[image.source_url] = f"cid:{filename}"
    except OSError:
        shutil.rmtree(run_directory, ignore_errors=True)
        raise
    return StoredImageBundle(
        source_url_to_cid,
        tuple(paths),
        run_directory,
    )


def remove_stored_image_run(
    run_directory: Path, cutoff_timestamp: float | None = None
) -> None:
    """Remove an owned image run whose marker satisfies the optional cutoff."""

    if not _RUN_DIRECTORY_PATTERN.fullmatch(run_directory.name):
        return
    try:
        marker = (run_directory / _MANAGED_MARKER).stat()
    except OSError, ValueError:
        return
    if S_ISREG(marker.st_mode) and (
        cutoff_timestamp is None or marker.st_mtime < cutoff_timestamp
    ):
        shutil.rmtree(run_directory, ignore_errors=True)
        with contextlib.suppress(OSError):
            run_directory.parent.rmdir()


def purge_stored_image_runs(
    root_directory: Path, cutoff_timestamp: float | None = None
) -> None:
    """Remove owned image runs, optionally only those older than a cutoff."""

    try:
        candidates = tuple(root_directory.iterdir())
    except OSError:
        candidates = ()
    for candidate in candidates:
        remove_stored_image_run(candidate, cutoff_timestamp)
    with contextlib.suppress(OSError):
        root_directory.rmdir()
