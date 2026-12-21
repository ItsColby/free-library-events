"""Tests for bounded SMTP image preparation and cleanup."""

from __future__ import annotations

import asyncio
import itertools
import os
import tempfile
import unittest
from datetime import date, time
from io import BytesIO
from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock, patch

from multidict import CIMultiDict
from PIL import Image

from custom_components.free_library_events import email_images
from custom_components.free_library_events.model import BRANCHES, Event
from tests.support import make_event


def _image_bytes(image_format: str, width: int, height: int) -> bytes:
    output = BytesIO()
    Image.new("L", (width, height)).save(output, image_format)
    return output.getvalue()


_PNG = b"\x89PNG\r\n\x1a\n" + (b"test" * 8)
_STORAGE_BATCH = email_images.ImageDownloadBatch(
    images=(
        email_images.DownloadedImage(
            "https://libwww.freelibrary.org/images/first.png", _PNG, ".png"
        ),
    ),
    requested_count=1,
    failure_count=0,
    failure_examples=(),
)


class _Content:
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def readexactly(self, size: int) -> bytes:
        if len(self._content) < size:
            raise asyncio.IncompleteReadError(self._content, size)
        return self._content[:size]


class _Response:
    def __init__(
        self,
        content: bytes,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.content_length: int | None = len(content)
        self.content = _Content(content)
        self.headers = CIMultiDict(headers or {})

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class _Session:
    def __init__(self, responses: dict[str, _Response]) -> None:
        self.responses = responses
        self.requests: list[tuple[str, dict[str, object]]] = []

    def get(self, url: str, **kwargs: object) -> _Response:
        self.requests.append((url, kwargs))
        return self.responses[url]


def _event(title: str, image_url: str) -> Event:
    return make_event(
        title=title,
        event_date=date(2026, 7, 20),
        start_time=time(10, 30),
        description="Stories for children.",
        link="https://libwww.freelibrary.org/calendar/event/1001",
        image_url=image_url,
        branch=BRANCHES["CEN"],
        age_categories=("Toddler",),
    )


class EmailImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_preparation_counts_only_marked_challenges_among_forbidden_images(
        self,
    ) -> None:
        urls = [f"https://libwww.freelibrary.org/images/{i}.png" for i in range(3)]
        session = _Session(
            {
                urls[0]: _Response(b"", 403, {"Cf-Mitigated": "challenge"}),
                urls[1]: _Response(b"challenge", 403),
                urls[2]: _Response(b"", 403, {"cf-mitigated": "challenge"}),
            }
        )
        batch = email_images.ImagePreparation(date(2026, 7, 20))
        events = [_event("Story", url) for url in urls]
        await email_images.async_prepare_images(session, events, batch)
        summary = batch.summary()
        self.assertEqual(summary["attempted_count"], 3)
        self.assertEqual(
            summary["error_category_counts"], {"cloudflare_challenge": 2, "http_403": 1}
        )
        self.assertEqual(len(session.requests), 3)

    async def test_preparation_leaves_misses_for_the_normal_render(self) -> None:
        url = "https://libwww.freelibrary.org/images/poster.png"
        response = _Response(_PNG, headers={"Cache-Control": "max-age=3600"})
        for first, category in (
            (_Response(b"challenge", 403), "http_403"),
            (_Response(b"", 302, {"Location": "/images/new.png"}), "http_302"),
            (
                _Response(b"not an image", headers={"Cache-Control": "max-age=3600"}),
                "unsupported_image",
            ),
            (_Response(_PNG), "cache_policy"),
            (
                _Response(_PNG, headers={"Cache-Control": "no-store, max-age=3600"}),
                "cache_policy",
            ),
            (
                _Response(_PNG, headers={"Cache-Control": "max-age=3600, no-cache"}),
                "cache_policy",
            ),
            (
                _Response(_PNG, headers={"Cache-Control": "max-age=60", "Age": "60"}),
                "already_expired",
            ),
            (
                _Response(_PNG, headers={"Cache-Control": "max-age=60", "Vary": "*"}),
                "cache_policy",
            ),
            (_Response(_PNG, headers={"Expires": "invalid"}), "cache_policy"),
        ):
            with self.subTest(status=first.status, headers=first.headers):
                session = _Session({url: first})
                prepared = email_images.ImagePreparation(date(2026, 7, 20))
                events = [_event("Story", url)]
                await email_images.async_prepare_images(session, events, prepared)
                self.assertEqual(prepared.images, {})
                self.assertEqual(
                    prepared.summary()["error_category_counts"], {category: 1}
                )
                session.responses[url] = response
                batch = await email_images.async_download_event_images(
                    session, events, prepared.images
                )
                self.assertEqual(batch.failure_count, 0)
                self.assertEqual([image.content for image in batch.images], [_PNG])
                self.assertEqual([item[0] for item in session.requests], [url, url])

    async def test_preparation_bounds_unique_requests_and_retained_bytes(self) -> None:
        urls = [f"https://libwww.freelibrary.org/images/{i}.png" for i in range(3)]
        session = _Session(
            {
                url: _Response(_PNG, headers={"Cache-Control": "public, max-age=3600"})
                for url in urls
            }
        )
        events = [_event("Duplicate", urls[0]), *(_event("Story", url) for url in urls)]
        prepared = email_images.ImagePreparation(date(2026, 7, 20))
        with (
            patch.object(email_images, "MAX_EMBEDDED_IMAGES", 2),
            patch.object(email_images, "MAX_TOTAL_IMAGE_BYTES", len(_PNG) + 1),
        ):
            await email_images.async_prepare_images(session, events, prepared)
        self.assertEqual(list(prepared.images), urls[:1])
        summary = prepared.summary()
        self.assertEqual(summary["attempted_count"], 2)
        self.assertEqual(summary["fresh_count"], 1)
        self.assertEqual(summary["error_category_counts"], {"batch_size_limit": 1})
        self.assertEqual([item[0] for item in session.requests], urls[:2])

    async def test_downloads_unique_supported_images_without_redirects(self) -> None:
        first_url = "https://libwww.freelibrary.org/images/first.png"
        bad_url = "https://libwww.freelibrary.org/images/not-an-image"
        session = _Session(
            {
                first_url: _Response(_PNG),
                bad_url: _Response(b"not an image"),
            }
        )

        batch = await email_images.async_download_event_images(
            session,  # type: ignore[arg-type]
            [
                _event("First event", first_url),
                _event("Duplicate flyer", first_url),
                _event("Bad flyer", bad_url),
            ],
        )

        self.assertEqual(batch.requested_count, 2)
        self.assertEqual(len(batch.images), 1)
        self.assertEqual(batch.images[0].extension, ".png")
        self.assertEqual(batch.failure_count, 1)
        self.assertIn("Bad flyer", batch.failure_examples[0])
        self.assertEqual(batch.fallback_urls, ())
        self.assertEqual(len(session.requests), 2)
        self.assertTrue(
            all(request[1]["allow_redirects"] is False for request in session.requests)
        )

    async def test_unexpected_download_exception_is_reported_without_raw_text(
        self,
    ) -> None:
        source_url = "https://libwww.freelibrary.org/images/first.png"
        private_detail = "synthetic private transport detail"

        with patch.object(
            email_images,
            "_async_download_one",
            new_callable=AsyncMock,
            side_effect=RuntimeError(private_detail),
        ):
            batch = await email_images.async_download_event_images(
                object(),  # type: ignore[arg-type]
                [_event("First event", source_url)],
            )

        self.assertEqual(batch.failure_count, 1)
        self.assertEqual(
            batch.failure_examples,
            ("First event: unexpected image failure",),
        )
        self.assertNotIn(private_detail, repr(batch))
        self.assertEqual(batch.fallback_urls, ())

    async def test_image_batch_limits_keep_first_image_and_fall_back(self) -> None:
        first_url = "https://libwww.freelibrary.org/images/first.png"
        second_url = "https://libwww.freelibrary.org/images/second.png"
        events = [_event("First event", first_url), _event("Second event", second_url)]
        cases = (
            ("MAX_EMBEDDED_IMAGES", 1, "count limit", [first_url]),
            (
                "MAX_TOTAL_IMAGE_BYTES",
                len(_PNG) + 1,
                "size limit",
                [first_url, second_url],
            ),
        )
        for constant, limit, reason, requested in cases:
            with (
                self.subTest(limit=constant),
                patch.object(email_images, constant, limit),
            ):
                session = _Session({url: _Response(_PNG) for url in requested})
                batch = await email_images.async_download_event_images(
                    session,  # type: ignore[arg-type]
                    events,
                )
                self.assertEqual(batch.requested_count, 2)
                self.assertEqual(
                    [image.source_url for image in batch.images], [first_url]
                )
                self.assertEqual(batch.failure_count, 1)
                self.assertIn(reason, batch.failure_examples[0])
                self.assertEqual(
                    [request[0] for request in session.requests], requested
                )
                self.assertEqual(batch.fallback_urls, (second_url,))

    async def test_per_image_size_cap_rejects_declared_and_streamed_overflow(
        self,
    ) -> None:
        url = "https://libwww.freelibrary.org/images/first.png"
        declared = _Response(_PNG)
        declared.content_length = len(_PNG) + 1
        streamed = _Response(_PNG)
        streamed.content_length = None
        for name, response in (("declared", declared), ("streamed", streamed)):
            with (
                self.subTest(overflow=name),
                patch.object(email_images, "MAX_IMAGE_BYTES", len(_PNG) - 1),
            ):
                batch = await email_images.async_download_event_images(
                    _Session({url: response}),  # type: ignore[arg-type]
                    [_event("Big flyer", url)],
                )
                self.assertEqual(batch.failure_count, 1)
                self.assertIn("per-file size limit", batch.failure_examples[0])
                self.assertEqual(batch.fallback_urls, ())
                self.assertEqual(batch.images, ())

    async def test_rejects_non_publisher_image_urls_before_request(self) -> None:
        session = _Session({})

        batch = await email_images.async_download_event_images(
            session,  # type: ignore[arg-type]
            [_event("Untrusted flyer", "https://example.test/private.png")],
        )

        self.assertEqual(batch.requested_count, 0)
        self.assertEqual(batch.images, ())
        self.assertEqual(session.requests, [])

    async def test_follows_only_bounded_trusted_redirects_and_classifies_layout(
        self,
    ) -> None:
        first_url = "https://libwww.freelibrary.org/images/start.png"
        final_url = "https://libwww.freelibrary.org/images/final.png"
        landscape_png = _image_bytes("PNG", 1200, 600)
        session = _Session(
            {
                first_url: _Response(b"", 302, {"Location": "/images/final.png"}),
                final_url: _Response(landscape_png),
            }
        )

        batch = await email_images.async_download_event_images(
            session,  # type: ignore[arg-type]
            [_event("Landscape flyer", first_url)],
        )

        self.assertEqual(
            [request[0] for request in session.requests], [first_url, final_url]
        )
        self.assertEqual((batch.images[0].width, batch.images[0].height), (1200, 600))
        with tempfile.TemporaryDirectory() as temporary_directory:
            bundle = email_images.store_downloaded_images(
                Path(temporary_directory), batch
            )
            self.assertEqual(bundle.source_url_to_layout[first_url], "hero")

    async def test_rejects_unsafe_or_excessive_image_redirects(self) -> None:
        first_url = "https://libwww.freelibrary.org/images/start.png"
        for urls in (
            [first_url, "https://libwww.freelibrary.org:8443/images/final.png"],
            [first_url, "https://example.test/image.png"],
            [
                first_url,
                *(
                    f"https://libwww.freelibrary.org/images/hop{index}.png"
                    for index in range(email_images.MAX_IMAGE_REDIRECTS + 1)
                ),
            ],
        ):
            with self.subTest(urls=urls):
                session = _Session(
                    {
                        url: _Response(b"", 302, {"Location": next_url})
                        for url, next_url in itertools.pairwise(urls)
                    }
                )
                batch = await email_images.async_download_event_images(
                    session,  # type: ignore[arg-type]
                    [_event("Unsafe redirect", first_url)],
                )
                self.assertEqual(
                    [request[0] for request in session.requests], urls[:-1]
                )
                self.assertEqual(batch.images, ())
                self.assertEqual(batch.fallback_urls, ())
                self.assertEqual(batch.failure_count, 1)
                self.assertEqual(
                    batch.failure_examples,
                    ("Unsafe redirect: unsafe or excessive image redirect",),
                )

    def test_reads_dimensions_by_content_and_rejects_unreadable_or_oversized(
        self,
    ) -> None:
        for name, content, expected in (
            ("png", _image_bytes("PNG", 7, 2), (7, 2)),
            ("gif", _image_bytes("GIF", 7, 2), (7, 2)),
            ("jpeg", _image_bytes("JPEG", 7, 2), (7, 2)),
            ("webp", _image_bytes("WEBP", 7, 2), (7, 2)),
            ("oversized", _image_bytes("PNG", 100_001, 1), None),
            ("truncated", _image_bytes("PNG", 7, 2)[:12], None),
            ("not an image", _PNG, None),
        ):
            with self.subTest(name):
                self.assertEqual(email_images._image_dimensions(content), expected)

    async def test_remote_fallback_is_reason_aware(self) -> None:
        unavailable_url = "https://libwww.freelibrary.org/images/unavailable.png"
        challenged_url = "https://libwww.freelibrary.org/images/challenged.png"
        missing_url = "https://libwww.freelibrary.org/images/missing.png"
        session = _Session(
            {
                unavailable_url: _Response(b"", 503),
                challenged_url: _Response(b"challenge", 403),
                missing_url: _Response(b"", 404),
            }
        )

        batch = await email_images.async_download_event_images(
            session,  # type: ignore[arg-type]
            [
                _event("Unavailable", unavailable_url),
                _event("Cloudflare challenge", challenged_url),
                _event("Missing", missing_url),
            ],
        )

        self.assertEqual(batch.fallback_urls, (unavailable_url, challenged_url))
        self.assertEqual(batch.failure_count, 3)

    def test_storage_uses_cid_basenames_and_removes_only_managed_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "email-images"
            bundle = email_images.store_downloaded_images(root, _STORAGE_BATCH)
            unmanaged = root / "keep-me"
            unmanaged.mkdir()

            self.assertEqual(len(bundle.paths), 1)
            self.assertEqual(Path(bundle.paths[0]).name, "event-01.png")
            self.assertEqual(
                bundle.source_url_to_cid[_STORAGE_BATCH.images[0].source_url],
                "cid:event-01.png",
            )
            self.assertTrue(Path(bundle.paths[0]).is_file())

            email_images.purge_stored_image_runs(root)

            self.assertFalse(bundle.run_directory.exists())
            self.assertTrue(unmanaged.is_dir())

    def test_storage_collision_preserves_the_existing_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with patch.object(email_images, "uuid4") as new_uuid:
                new_uuid.return_value.hex = "a" * 32
                existing = root / ("run-" + "a" * 32)
                existing.mkdir()
                retained_file = existing / "retain.txt"
                retained_file.write_text("Existing data", encoding="utf-8")
                with self.assertRaises(FileExistsError):
                    email_images.store_downloaded_images(root, _STORAGE_BATCH)
                self.assertEqual(
                    retained_file.read_text(encoding="utf-8"), "Existing data"
                )

    def test_cleanup_tolerates_expiry_removing_the_root_during_enumeration(
        self,
    ) -> None:
        original_iterdir = Path.iterdir
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "email-images"
            bundle = email_images.store_downloaded_images(root, _STORAGE_BATCH)
            run_directory = bundle.run_directory
            assert run_directory is not None

            def expire_before_enumeration(
                directory: Path,
                root: Path = root,
                run_directory: Path = run_directory,
            ):
                if directory == root:
                    email_images.remove_stored_image_run(run_directory)
                return original_iterdir(directory)

            with patch.object(Path, "iterdir", expire_before_enumeration):
                email_images.purge_stored_image_runs(root, None)
            self.assertFalse(root.exists())

    def test_stale_cleanup_preserves_fresh_managed_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "email-images"
            stale = email_images.store_downloaded_images(root, _STORAGE_BATCH)
            fresh = email_images.store_downloaded_images(root, _STORAGE_BATCH)
            stale_marker = stale.run_directory / ".managed-by-free-library-events"
            os.utime(stale_marker, (100, 100))

            email_images.purge_stored_image_runs(root, 200)

            self.assertFalse(stale.run_directory.exists())
            self.assertTrue(fresh.run_directory.exists())

    def test_cleanup_preserves_files_when_enumeration_is_unavailable(self) -> None:
        for error_type, partial in ((PermissionError, False), (OSError, True)):
            with (
                self.subTest(error_type=error_type, partial=partial),
                tempfile.TemporaryDirectory() as temporary_directory,
            ):
                root = Path(temporary_directory) / "email-images"
                bundle = email_images.store_downloaded_images(root, _STORAGE_BATCH)
                run_directory = bundle.run_directory
                assert run_directory is not None
                marker = run_directory / ".managed-by-free-library-events"
                os.utime(marker, (100, 100))
                unmanaged = root / "retain.txt"
                unmanaged.write_text("Unrelated data", encoding="utf-8")

                def unavailable_children(
                    partial: bool = partial,
                    run_directory: Path = run_directory,
                    error_type: type[OSError] = error_type,
                ):
                    if partial:
                        yield run_directory
                    raise error_type("Image directory is unavailable")

                with patch.object(Path, "iterdir", return_value=unavailable_children()):
                    email_images.purge_stored_image_runs(root, None)

                self.assertEqual(Path(bundle.paths[0]).read_bytes(), _PNG)
                self.assertTrue(marker.is_file())
                self.assertEqual(
                    unmanaged.read_text(encoding="utf-8"), "Unrelated data"
                )
