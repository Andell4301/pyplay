# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import unittest

import httpx

from pyplay import AuthData, AuthExceptionError, GooglePlayAPI
from pyplay.playprotos.google_play import AndroidCheckinRequest, AndroidCheckinResponse, ResponseWrapper


class DeviceIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.response = AndroidCheckinResponse(android_id=0xFEDCBA9876543210, security_token=(1 << 64) - 1)
        self.checkins: list[AndroidCheckinRequest] = []
        self.uploads: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/checkin":
                self.checkins.append(AndroidCheckinRequest.FromString(request.content))
                return httpx.Response(200, content=self.response.SerializeToString())
            if request.url.path == "/auth":
                return httpx.Response(200, content=b"Auth=test-auth")
            self.assertEqual(request.url.path, "/fdfe/uploadDeviceConfig")
            self.uploads.append(request)
            response = ResponseWrapper()
            response.payload.upload_device_config_response.upload_device_config_token = "test-config"
            return httpx.Response(200, content=response.SerializeToString())

        self.api = GooglePlayAPI(AuthData(email="test@example.invalid", aas_token="test-aas"), locale="en_US")
        await self.api.client.aclose()
        self.api.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(self.api.client.aclose)

    async def test_setup_reuses_the_complete_identity_only_on_another_check_in(self) -> None:
        self.assertIsNone(self.api.get_device_identity())
        await self.api.setup()
        self.assertEqual(self.checkins[0].id, 0)
        self.assertFalse(self.checkins[0].HasField("security_token"))
        expected = ("fedcba9876543210", (1 << 64) - 1)
        self.assertEqual(self.api.get_device_identity(), expected)
        self.assertNotIn(expected[0], repr(self.api.auth_data))
        self.assertNotIn(str(expected[1]), repr(self.api.auth_data))

        await self.api.setup()
        self.assertEqual(len(self.checkins), 1)
        self.response.ClearField("security_token")
        await self.api.setup(force=True)
        self.assertEqual(self.checkins[1].id, -0x0123456789ABCDF0)
        self.assertEqual(self.checkins[1].security_token, expected[1])
        self.assertEqual(self.api.get_device_identity(), expected)
        self.assertEqual(self.uploads[1].headers["X-DFE-Device-Id"], expected[0])

    async def test_restore_and_rotate_token_without_pairing_it_with_another_device(self) -> None:
        self.api.set_device_identity("000A", 42)
        self.response = AndroidCheckinResponse(android_id=10, security_token=0)
        await self.api.setup()
        self.assertEqual((self.checkins[0].id, self.checkins[0].security_token), (10, 42))
        self.assertEqual(self.api.get_device_identity(), ("a", 0))
        self.response = AndroidCheckinResponse(android_id=11)
        await self.api.setup(force=True)
        self.assertTrue(self.checkins[1].HasField("security_token"))
        self.assertIsNone(self.api.get_device_identity())
        self.assertNotIn("X-DFE-Device-Config-Token", self.uploads[1].headers)
        await self.api.setup(force=True)
        self.assertEqual(self.checkins[2].id, 0)
        self.assertFalse(self.checkins[2].HasField("security_token"))

    async def test_auth_data_accepts_a_saved_identity(self) -> None:
        credentials = AuthData(gsf_id="00AB", security_token=123, auth_token="test-auth")
        async with GooglePlayAPI(credentials, locale="en_US") as api:
            self.assertEqual(api.get_device_identity(), ("ab", 123))
        with self.assertRaises(AuthExceptionError):
            GooglePlayAPI(AuthData(email="test@example.invalid", aas_token="test-aas", security_token=123))

    async def test_invalid_identity_preserves_existing_credentials(self) -> None:
        self.api.set_device_identity("ab", 123)
        for gsf_id in ("", "0", "+1", "0xff", "invalid-id", "10000000000000000"):
            with self.subTest(gsf_id=gsf_id), self.assertRaises(AuthExceptionError):
                self.api.set_device_identity(gsf_id, 42)
        for token in (-1, 1 << 64, True):
            with self.subTest(token=token), self.assertRaises(AuthExceptionError):
                self.api.set_device_identity("cd", token)
        for response in (AndroidCheckinResponse(), AndroidCheckinResponse(android_id=0)):
            self.response = response
            with self.assertRaises(AuthExceptionError):
                await self.api.setup()
        self.assertEqual(self.api.get_device_identity(), ("ab", 123))
        self.assertFalse(self.uploads)
