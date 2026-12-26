# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import base64
import gzip
import unittest
from unittest.mock import patch
from uuid import UUID

from babel import Locale

from pyplay.device import Device, list_devices
from pyplay.playprotos.stream import Locality, RequestHeader, TimestampContainer


def _decode_header_message(encoded: str) -> bytes:
    return gzip.decompress(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))


class DeviceTests(unittest.TestCase):
    def test_bundled_profiles_can_describe_the_device_to_get_items(self) -> None:
        profiles = list_devices()
        self.assertIn("samsung_a13_5g", profiles)
        for profile in profiles:
            with self.subTest(profile=profile):
                device = Device(profile, Locale.parse("en_US"))
                self.assertTrue(device.device_configuration.native_platform)
                header = RequestHeader.FromString(_decode_header_message(device.generate_request_header(42)))
                self.assertNotIn("\\", header.user_agent.build_fingerprint)
                self.assertTrue(header.user_agent.finsky_version.removeprefix("Finsky/"))

    def test_dalvik_user_agent_uses_sdk_and_device_build(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("en_US"))
        self.assertEqual(
            device.dalvik_user_agent_string,
            "Dalvik/2.1.0 (Linux; U; Android 35; google Pixel 9a Build/BD4A.250405.003)",
        )

    def test_request_header_matches_checkin_and_preserves_unsigned_android_id(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("en_US"))
        build = device.generate_android_checkin_request().checkin.build
        android_id = 0xFFFF_FFFF_FFFF_FFFF
        encoded = device.generate_request_header(android_id)
        self.assertRegex(encoded, r"^[A-Za-z0-9_-]+$")
        header = RequestHeader.FromString(_decode_header_message(encoded))

        self.assertEqual(header.user_agent.android_id, android_id)
        self.assertEqual(header.user_agent.device_name, build.device)
        self.assertEqual(header.user_agent.device_model_name, build.model)
        self.assertEqual(header.user_agent.build_fingerprint, build.id)
        self.assertIn("tegu:15/", build.id)
        self.assertNotIn("\\", build.id)
        self.assertEqual(header.device_meta.android.android_sdk, device.sdk_version)
        self.assertEqual(header.device_meta.android.unknown, 82_201_710)
        self.assertTrue(header.device_meta.HasField("unknown1"))
        self.assertTrue(header.HasField("empty"))
        self.assertEqual(header.unknown.integer, 5)
        self.assertEqual(UUID(header.uuid.uuid).version, 4)
        second = RequestHeader.FromString(_decode_header_message(device.generate_request_header(android_id)))
        self.assertNotEqual(header.uuid.uuid, second.uuid.uuid)

    def test_request_header_encodes_nested_timestamps_and_country(self) -> None:
        for locale, country in [("zh_Hans_CN", "CN"), ("en", "")]:
            with self.subTest(locale=locale):
                device = Device("google_pixel_9a", Locale.parse(locale))
                with patch("pyplay.device.time.time_ns", return_value=1_700_000_001_234_567_890):
                    encoded = device.generate_request_header(42)
                header = RequestHeader.FromString(_decode_header_message(encoded))
                timestamps = TimestampContainer.FromString(_decode_header_message(header.encoded_timestamps.data))
                nested = timestamps.nested_timestamp
                self.assertFalse(timestamps.HasField("entry_wrapper"))
                self.assertEqual(nested.wrapper.timestamp, nested.timestamp)
                self.assertEqual(nested.timestamp.seconds, 1_700_000_001)
                self.assertEqual(nested.timestamp.nanos, 234_000_000)

                locality = Locality.FromString(_decode_header_message(header.locality.encoded_locality_proto))
                self.assertEqual(locality.country.entry, country)
                self.assertEqual(locality.region, locality.country)
                self.assertEqual(locality.country.timestamp, nested.timestamp)
                self.assertTrue(locality.HasField("country_code"))
                self.assertTrue(locality.HasField("unknown3"))

    def test_request_header_uses_sdk_default_and_explicit_vending_version_code(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("en_US"))
        device.override_properties({"Build.VERSION.SDK_INT": "0", "Vending.versionCode": "123456"})
        header = RequestHeader.FromString(_decode_header_message(device.generate_request_header(42)))
        self.assertEqual(header.device_meta.android.android_sdk, 34)
        self.assertEqual(header.device_meta.android.unknown, 123456)

    def test_pixel_watch_profiles_advertise_wear_os(self) -> None:
        for profile, sdk in [("google_pixel_watch_2", 37), ("google_pixel_watch_2_android_13", 33)]:
            with self.subTest(profile=profile):
                device = Device(profile, Locale.parse("en_US"))
                self.assertEqual(device.sdk_version, sdk)
                self.assertIn("android.hardware.type.watch", device.device_configuration.system_available_feature)

    def test_googlebook_profiles_load_with_unescaped_fingerprints(self) -> None:
        profiles = {
            "acer_googlebook_14_moonstone": "moonstone",
            "asus_googlebook_14_lapis": "lapis",
            "dell_xps_googlebook_mica": "mica",
            "hp_googlebook_14_quartz": "quartz",
            "lenovo_googlebook_15_ruby": "ruby",
        }
        available = list_devices()

        for profile, expected_device in profiles.items():
            with self.subTest(profile=profile):
                self.assertIn(profile, available)
                device = Device(profile, Locale.parse("en_US"))
                build = device.generate_android_checkin_request().checkin.build
                self.assertEqual(build.device, expected_device)
                self.assertIn(":17/", build.id)
                self.assertNotIn("\\", build.id)
                self.assertIn("android.hardware.type.pc", device.device_configuration.system_available_feature)

    def test_user_languages_omit_script_and_keep_country(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("zh_Hans_CN"))

        self.assertEqual(device.user_languages, "zh_CN")
        self.assertEqual(str(device.locale).replace("_", "-"), "zh-Hans-CN")

    def test_user_languages_keep_regular_locale(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("en_US"))

        self.assertEqual(device.user_languages, "en_US")

    def test_user_languages_accept_locale_without_country(self) -> None:
        device = Device("google_pixel_9a", Locale.parse("en"))

        self.assertEqual(device.user_languages, "en")
