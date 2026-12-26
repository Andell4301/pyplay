# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import gzip
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import httpx

from pyplay import AuthData, DownloadedPackage, GooglePlayAPI, PackageFormat, PlayFile, PurchaseError, XapkCompression
from pyplay.constants import PlayFileType
from pyplay.playprotos.google_play import DeliveryResponse, DetailsResponse, ResponseWrapperApi

# Play encodes artifact digests as unpadded URL-safe base64. Both values are for b"apk".
APK_SHA256 = "3TfC1ydPfqmCy4M5DDaRj-6c6IiQc8RLaM3AC9uMPgQ"
APK_SHA1 = "9fzh06CSkZf4u_lCPuUHZXQgxMA"


def app_details() -> DetailsResponse:
    details = DetailsResponse()
    details.item.title = "Example"
    details.item.details.app_details.package_name = "example.app"
    details.item.details.app_details.version_code = 1
    details.item.offer.add(offer_type=1)
    return details


def play_file(name: str = "base.apk", *, size: int = 3, file_type: PlayFileType = PlayFileType.BASE) -> PlayFile:
    return PlayFile(name, f"https://example.invalid/{name}?token=download-secret", size, file_type)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.status = 200
        self.content = b"apk"
        self.requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(self.status, content=self.content)

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(client.aclose)
        self.api = GooglePlayAPI(AuthData(gsf_id="test-gsf", auth_token="test-auth"), locale="en_US", client=client)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output_dir = Path(self.directory.name)
        self.delivery = DeliveryResponse(status=1)
        self.delivery.app_delivery_data.download_url = "https://example.invalid/base.apk"
        self.delivery.app_delivery_data.download_size = 3
        self.enterContext(patch.object(self.api, "get_app_details_by_package_name", return_value=app_details()))
        self.enterContext(patch.object(self.api, "purchase", return_value=self.delivery))

    async def download(self, files: list[PlayFile], *, include_dex: bool = False) -> None:
        with patch.object(self.api, "parse_delivery_response", return_value=files):
            await self.api.download_app("example.app", self.output_dir, use_xapk=False, include_dex=include_dex)

    async def test_valid_download_is_saved(self) -> None:
        await self.download([play_file()])
        self.assertEqual((self.output_dir / "base.apk").read_bytes(), b"apk")

    async def test_package_returns_the_installed_apk_even_when_reusing_a_verified_file(self) -> None:
        data = self.delivery.app_delivery_data
        data.sha256 = APK_SHA256
        data.dex_metadata.download_url = "https://example.invalid/base.dm"
        data.dex_metadata.download_size = 3
        details = app_details()
        details.item.details.app_details.version_string = "1.2.3"
        path = self.output_dir / "release.arm64.apk"
        with patch.object(self.api, "get_app_details_by_package_name", return_value=details):
            for _ in range(2):
                package = await self.api.download_package("example.app", self.output_dir, "release.arm64")
                self.assertEqual(package, DownloadedPackage(path, PackageFormat.APK, "example.app", 1, "1.2.3", 3))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(list(self.output_dir.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"apk")

    async def test_package_uses_served_version_and_requested_compression(self) -> None:
        apk = BytesIO()
        with ZipFile(apk, "w") as base:
            base.writestr("AndroidManifest.xml", b"manifest")
        self.content = apk.getvalue()
        data = self.delivery.app_delivery_data
        data.served_version_code = 4
        data.download_size = len(self.content)
        data.split_delivery_data.add(
            name="config.en", download_url="https://example.invalid/en", download_size=len(self.content)
        )
        details = app_details()
        details.item.details.app_details.version_string = "1.2.3"
        for compression in (XapkCompression.STORED, XapkCompression.DEFLATED):
            with self.subTest(compression=compression):
                with patch.object(self.api, "get_app_details_by_package_name", return_value=details):
                    package = await self.api.download_package(
                        "example.app", self.output_dir, "app", version_code=2, compression=compression
                    )
                self.assertEqual(package.path, self.output_dir / "app.xapk")
                self.assertEqual(package.format, PackageFormat.XAPK)
                self.assertEqual(package.version_code, 4)
                self.assertIsNone(package.version_name)
                self.assertEqual(package.size, package.path.stat().st_size)
                self.assertEqual(list(self.output_dir.iterdir()), [package.path])
                with ZipFile(package.path) as archive:
                    self.assertEqual(archive.getinfo("base.apk").compress_type, compression)
                    self.assertEqual(archive.read("config.en.apk"), self.content)
                    self.assertEqual(json.loads(archive.read("manifest.json"))["version_code"], "4")

    async def test_package_validates_names_and_requires_a_matching_base(self) -> None:
        for name in ("", " ", ".", "..", "../escape", r"..\escape", "name:stream", "bad\x00"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await self.api.download_package("example.app", self.output_dir, name)
            with self.subTest(package=name), self.assertRaises(ValueError):
                await self.api.download_package(name, self.output_dir, "app")
        with self.assertRaisesRegex(ValueError, "different package"):
            await self.api.download_package("another.app", self.output_dir, "app")
        data = self.delivery.app_delivery_data
        data.ClearField("download_url")
        data.split_delivery_data.add(name="config.en", download_size=3, download_url="https://example.invalid/en")
        with self.assertRaisesRegex(ValueError, "base APK"):
            await self.api.download_package("example.app", self.output_dir, "app")
        self.assertEqual(self.requests, [])
        self.assertFalse(list(self.output_dir.iterdir()))

    async def test_failed_package_leaves_the_previous_archive_intact(self) -> None:
        path = self.output_dir / "app.xapk"
        path.write_bytes(b"existing archive")
        self.delivery.app_delivery_data.split_delivery_data.add(
            name="config.en", download_size=4, download_url="https://example.invalid/en"
        )
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            await self.api.download_package("example.app", self.output_dir, "app")
        self.assertEqual(list(self.output_dir.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"existing archive")

    async def test_only_verified_downloads_are_reused(self) -> None:
        output = self.output_dir / "base.apk"
        output.write_bytes(b"old")
        self.delivery.app_delivery_data.sha256 = APK_SHA256
        await self.api.download_app("example.app", self.output_dir)
        self.assertEqual(output.read_bytes(), b"apk")
        await self.api.download_app("example.app", self.output_dir)
        self.assertEqual(len(self.requests), 1)

    async def test_hash_mismatches_preserve_existing_files(self) -> None:
        output = self.output_dir / "base.apk"
        output.write_bytes(b"old")
        self.content = b"bad"
        data = self.delivery.app_delivery_data
        for field, digest in (("sha256", APK_SHA256), ("sha1", APK_SHA1)):
            with self.subTest(field=field):
                setattr(data, field, digest)
                with self.assertRaises((ValueError, OSError)):
                    await self.api.download_app("example.app", self.output_dir)
                self.assertEqual(output.read_bytes(), b"old")
                data.ClearField(field)

    async def test_large_gzip_download_requires_a_complete_stream(self) -> None:
        data = self.delivery.app_delivery_data
        payload = b"apk" * 100_000
        data.download_size = len(payload)
        data.compressed_download_url = "https://example.invalid/private.gz"
        self.content = gzip.compress(payload)
        await self.api.download_app("example.app", self.output_dir)
        output = self.output_dir / "base.apk"
        self.assertEqual(output.read_bytes(), payload)
        self.content = self.content[:-1]
        with self.assertRaisesRegex(ValueError, "gzip"):
            await self.api.download_app("example.app", self.output_dir)
        self.assertEqual(output.read_bytes(), payload)
        self.assertEqual(list(self.output_dir.iterdir()), [output])

    async def test_patch_only_split_rejects_incomplete_download_before_writing(self) -> None:
        split = self.delivery.app_delivery_data.split_delivery_data.add(name="config.en")
        split.patch_data.download_url = "https://example.invalid/update.patch"
        with self.assertRaisesRegex(PurchaseError, "binary patch"):
            await self.api.download_app("example.app", self.output_dir)
        self.assertEqual(self.requests, [])
        self.assertFalse(list(self.output_dir.iterdir()))

    async def test_xapk_isolates_loose_files_and_uses_served_version(self) -> None:
        for name in ("base.apk", "manifest.json"):
            (self.output_dir / name).write_bytes(b"keep this")
        data = self.delivery.app_delivery_data
        data.served_version_code = 25
        data.ClearField("download_url")
        data.split_delivery_data.add(name="config.en", download_size=3, download_url="https://example.invalid/en")
        data.additional_file.add(file_type=0, download_size=3, download_url="https://example.invalid/obb")
        data.additional_file.add(file_type=2, download_size=3, download_url="https://example.invalid/pack")
        details = app_details()
        details.item.ClearField("offer")
        details.item.details.app_details.version_string = "latest"
        with patch.object(self.api, "get_app_details_by_package_name", return_value=details):
            await self.api.download_app("example.app", self.output_dir, version_code=27)
        with ZipFile(self.output_dir / "example.app.xapk") as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["version_code"], "25")
            self.assertEqual(manifest["version_name"], "")
            self.assertEqual(manifest["total_size"], 9)
            self.assertEqual(manifest["expansions"][0]["file"], "main.25.example.app.obb")
            self.assertIn("example.app-25-asset.apk", [apk["file"] for apk in manifest["split_apks"]])
        for name in ("base.apk", "manifest.json"):
            self.assertEqual((self.output_dir / name).read_bytes(), b"keep this")

    async def test_gzip_artifacts_are_verified_after_decompression_and_only_base_gets_cookie(self) -> None:
        self.content = gzip.compress(b"apk")
        data = self.delivery.app_delivery_data
        data.sha256 = APK_SHA256
        data.download_auth_cookie.add(name="MarketDA", value="download-secret")
        data.compressed_download_url = "https://example.invalid/base.gz"
        data.compressed_size = len(self.content)
        split = data.split_delivery_data.add(
            name="config.en", download_url="https://example.invalid/en.apk", download_size=3, sha1=APK_SHA1
        )
        split.compressed_app_data.type = 2
        split.compressed_app_data.download_url = "https://example.invalid/en.gz"
        split.compressed_app_data.size = len(self.content)

        await self.api.download_app("example.app", self.output_dir, use_xapk=False)
        cookies = {request.url.path: request.headers.get("Cookie") for request in self.requests}
        self.assertEqual(cookies, {"/base.gz": "MarketDA=download-secret", "/en.gz": None})
        for name in ("base.apk", "config.en.apk"):
            self.assertEqual((self.output_dir / name).read_bytes(), b"apk")

    def test_asset_packs_with_the_same_version_get_distinct_apk_names(self) -> None:
        for name in ("first", "second"):
            self.delivery.app_delivery_data.additional_file.add(
                file_type=2, version_code=1, download_size=3, download_url=f"https://example.invalid/{name}"
            )
        files = self.api.parse_delivery_response("example.app", self.delivery)
        names = {file.name for file in files if file.type == PlayFileType.ASSET_PACK}
        self.assertEqual(len(names), 2)
        self.assertTrue(all(name.endswith(".apk") for name in names))

    def test_unsafe_or_duplicate_split_names_are_rejected(self) -> None:
        for names in (("../escape",), (r"..\escape",), ("config.en", "config.en")):
            with self.subTest(names=names):
                delivery = DeliveryResponse()
                for name in names:
                    delivery.app_delivery_data.split_delivery_data.add(
                        name=name, download_url="https://example.invalid/split", download_size=3
                    )
                with self.assertRaises(ValueError):
                    self.api.parse_delivery_response("example.app", delivery)

    async def test_excluded_dex_leaves_a_single_custom_apk_instead_of_an_archive(self) -> None:
        dex = self.delivery.app_delivery_data.dex_metadata
        dex.download_url = "https://example.invalid/base.dm"
        dex.download_size = 3
        await self.api.download_app("example.app", self.output_dir, use_xapk=True, custom_apk_name="custom.apk")
        self.assertEqual([request.url.path for request in self.requests], ["/base.apk"])
        self.assertEqual(list(self.output_dir.iterdir()), [self.output_dir / "custom.apk"])
        self.assertEqual((self.output_dir / "custom.apk").read_bytes(), b"apk")

    async def test_invalid_sizes_do_not_overwrite_existing_files(self) -> None:
        output_path = self.output_dir / "base.apk"
        output_path.write_bytes(b"existing download")
        for expected_size in (-1, 2, 4):
            with self.subTest(expected_size=expected_size):
                with self.assertRaises((ValueError, OSError)):
                    await self.download([play_file(size=expected_size)])
                self.assertEqual(output_path.read_bytes(), b"existing download")

    async def test_http_error_does_not_create_a_file_or_expose_download_token(self) -> None:
        self.status = 403
        with self.assertRaises(httpx.HTTPStatusError) as caught:
            await self.download([play_file()])
        self.assertEqual(caught.exception.response.status_code, 403)
        self.assertNotIn("download-secret", str(caught.exception))
        self.assertFalse((self.output_dir / "base.apk").exists())

    async def test_excluded_dex_is_not_requested_or_overwritten(self) -> None:
        dex_path = self.output_dir / "base.dm"
        dex_path.write_bytes(b"keep this dex")
        await self.download([play_file(), play_file("base.dm", file_type=PlayFileType.DEX)])
        self.assertEqual([request.url.path for request in self.requests], ["/base.apk"])
        self.assertEqual(dex_path.read_bytes(), b"keep this dex")

    async def test_each_downloaded_file_has_its_size_checked(self) -> None:
        files = [play_file(), play_file("config.apk", size=4, file_type=PlayFileType.SPLIT)]
        with self.assertRaises((ValueError, OSError)):
            await self.download(files)
        self.assertEqual((self.output_dir / "base.apk").read_bytes(), b"apk")
        self.assertFalse((self.output_dir / "config.apk").exists())

    async def test_download_logs_include_totals_without_signed_urls(self) -> None:
        with self.assertLogs("pyplay.api", level="DEBUG") as captured:
            await self.download([play_file()])
        rendered = "\n".join(captured.output)
        self.assertNotIn("download-secret", rendered)
        totals = [record for record in captured.records if hasattr(record, "downloaded_bytes")]
        self.assertTrue(totals, "download completion should include downloaded byte totals")
        self.assertEqual(totals[-1].downloaded_bytes, 3)

    async def test_package_name_newlines_are_escaped_in_download_logs(self) -> None:
        invalid_output_dir = self.output_dir / "existing-file"
        invalid_output_dir.write_bytes(b"existing content")

        with self.assertLogs("pyplay.api", level="INFO") as captured, self.assertRaises(ValueError):
            await self.api.download_app("example\nINJECT", invalid_output_dir)

        for record in captured.records:
            self.assertNotIn("\n", record.getMessage())
        self.assertTrue(any(r"example\nINJECT" in record.getMessage() for record in captured.records))


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.api = GooglePlayAPI(AuthData(gsf_id="test-gsf", auth_token="test-auth"), locale="en_US")
        await self.api.client.aclose()
        self.status = 200
        self.body = b""
        self.api.client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(self.status, content=self.body))
        )
        self.addAsyncCleanup(self.api.client.aclose)

    async def test_profile_404_returns_none(self) -> None:
        self.status = 404
        self.assertIsNone(await self.api.get_user_profile())

    async def test_other_profile_failures_propagate(self) -> None:
        for status in (401, 403, 429, 500):
            self.status = status
            with self.subTest(status=status):
                with self.assertRaises(httpx.HTTPStatusError) as caught:
                    await self.api.get_user_profile()
                self.assertEqual(caught.exception.response.status_code, status)

    async def test_successful_profile_is_decoded(self) -> None:
        wrapper = ResponseWrapperApi()
        wrapper.payload.user_profile_response.user_profile.name = "Example User"
        self.body = wrapper.SerializeToString()
        profile = await self.api.get_user_profile()
        self.assertIsNotNone(profile)
        self.assertEqual(profile.name, "Example User")


class XapkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = GooglePlayAPI.__new__(GooglePlayAPI)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output_dir = Path(self.directory.name)
        apk_data = BytesIO()
        with ZipFile(apk_data, "w") as apk:
            apk.writestr("AndroidManifest.xml", b"manifest")
        (self.output_dir / "base.apk").write_bytes(apk_data.getvalue())
        (self.output_dir / "config.apk").write_bytes(b"config")
        self.files = [play_file(), play_file("config.apk", file_type=PlayFileType.SPLIT)]

    def test_excluded_dex_survives_cleanup(self) -> None:
        dex_path = self.output_dir / "base.dm"
        dex_path.write_bytes(b"existing dex")
        files = [*self.files, play_file("base.dm", file_type=PlayFileType.DEX)]
        self.api.make_xapk("example.app", app_details(), files, self.output_dir, include_dex=False)
        self.assertEqual(dex_path.read_bytes(), b"existing dex")
        self.assertFalse((self.output_dir / "base.apk").exists())
        self.assertFalse((self.output_dir / "config.apk").exists())
        with ZipFile(self.output_dir / "example.app.xapk") as archive:
            self.assertIn("base.apk", archive.namelist())
            self.assertNotIn("base.dm", archive.namelist())

    def test_archive_creation_failure_preserves_inputs(self) -> None:
        message = "cannot read icon"
        with (
            patch.object(self.api, "extract_icon_from_apk", side_effect=OSError(message)),
            self.assertRaises(OSError),
        ):
            self.api.make_xapk("example.app", app_details(), self.files, self.output_dir)
        self.assertTrue((self.output_dir / "base.apk").exists())
        self.assertTrue((self.output_dir / "config.apk").exists())
        self.assertTrue((self.output_dir / "manifest.json").exists())

    def test_cleanup_failure_warns_and_continues_after_archive_is_created(self) -> None:
        original_unlink = Path.unlink

        def unlink(path: Path, *, missing_ok: bool = False) -> None:
            if path.name == "base.apk":
                message = "cannot delete input"
                raise PermissionError(message)
            original_unlink(path, missing_ok=missing_ok)

        with patch.object(Path, "unlink", new=unlink), self.assertLogs("pyplay.api", level="WARNING") as captured:
            self.api.make_xapk("example.app", app_details(), self.files, self.output_dir)
        self.assertEqual(captured.records[-1].cleanup_failures, 1)
        self.assertTrue((self.output_dir / "base.apk").exists())
        self.assertFalse((self.output_dir / "config.apk").exists())
        self.assertFalse((self.output_dir / "manifest.json").exists())
        with ZipFile(self.output_dir / "example.app.xapk") as archive:
            self.assertIsNone(archive.testzip())
