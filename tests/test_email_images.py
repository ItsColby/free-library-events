"""Tests for bounded SMTP image preparation and cleanup."""

from __future__ import annotations

import asyncio
import itertools
import os
import tempfile
import unittest
from datetime import date, time
from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock, patch

from custom_components.free_library_events import email_images
from custom_components.free_library_events.model import BRANCHES, Event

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
        self.headers = headers or {}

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
    return Event(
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
        landscape_png = (
            b"\x89PNG\r\n\x1a\n"
            + b"\x00\x00\x00\rIHDR"
            + (1200).to_bytes(4, "big")
            + (600).to_bytes(4, "big")
            + b"rest"
        )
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

    def test_reads_jpeg_dimensions(self) -> None:
        jpeg = (
            b"\xff\xd8\xff\xc0\x00\x11\x08"
            + (600).to_bytes(2, "big")
            + (1200).to_bytes(2, "big")
            + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
            + b"\xff\xd9"
        )

        dimensions = email_images._image_dimensions(jpeg, ".jpg")

        self.assertEqual(dimensions, (1200, 600))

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

    def test_short_lossless_webp_header_preserves_dimensions(self) -> None:
        width, height = 7, 2
        bits = (width - 1) | ((height - 1) << 14)
        content = (
            b"RIFF"
            + (18).to_bytes(4, "little")
            + b"WEBPVP8L"
            + (5).to_bytes(4, "little")
            + b"\x2f"
            + bits.to_bytes(4, "little")
            + b"\x00"
        )
        self.assertEqual(email_images._image_dimensions(content, ".webp"), (7, 2))
        invalid = content[:20] + b"\x00" + content[21:]
        self.assertIsNone(email_images._image_dimensions(invalid, ".webp"))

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
        for cutoff in (None, 200):
            with (
                self.subTest(cutoff=cutoff),
                tempfile.TemporaryDirectory() as temporary_directory,
            ):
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
                    email_images.purge_stored_image_runs(root, cutoff)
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
        for cutoff in (None, 200):
            for error_type, partial in ((PermissionError, False), (OSError, True)):
                with (
                    self.subTest(
                        cutoff=cutoff,
                        error_type=error_type,
                        partial=partial,
                    ),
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

                    with patch.object(
                        Path, "iterdir", return_value=unavailable_children()
                    ):
                        email_images.purge_stored_image_runs(root, cutoff)

                    self.assertEqual(Path(bundle.paths[0]).read_bytes(), _PNG)
                    self.assertTrue(marker.is_file())
                    self.assertEqual(
                        unmanaged.read_text(encoding="utf-8"), "Unrelated data"
                    )


if __name__ == "__main__":
    unittest.main()
