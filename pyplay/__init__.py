# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from babel import Locale

from pyplay.api import AuthData, GooglePlayAPI
from pyplay.device import Device, list_devices
from pyplay.download import PlayFile
from pyplay.exceptions import (
    AppNotFoundError,
    AppNotPurchasedError,
    AppNotSupportedError,
    AppRemovedError,
    AuthExceptionError,
    DeviceNotFoundError,
    EmptyDownloadsError,
    ProtobufResponseError,
    PurchaseError,
    ServerError,
    UnknownError,
)
from pyplay.playprotos.stream import InstalledApp

try:
    __version__ = version("pyplay")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"

__all__ = [
    "AppNotFoundError",
    "AppNotPurchasedError",
    "AppNotSupportedError",
    "AppRemovedError",
    "AuthData",
    "AuthExceptionError",
    "Device",
    "DeviceNotFoundError",
    "EmptyDownloadsError",
    "GooglePlayAPI",
    "InstalledApp",
    "Locale",
    "PlayFile",
    "ProtobufResponseError",
    "PurchaseError",
    "ServerError",
    "UnknownError",
    "__version__",
    "list_devices",
]
