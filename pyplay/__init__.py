# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from babel import Locale

from pyplay.api import AuthData, GooglePlayAPI
from pyplay.device import Device, list_devices
from pyplay.download import DownloadedPackage, PackageFormat, PlayFile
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
    http_status,
    is_authentication_error,
    is_rate_limited,
    is_timeout,
)
from pyplay.playprotos.stream import InstalledApp
from pyplay.xapk import Xapk, XapkCompression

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
    "DownloadedPackage",
    "EmptyDownloadsError",
    "GooglePlayAPI",
    "InstalledApp",
    "Locale",
    "PackageFormat",
    "PlayFile",
    "ProtobufResponseError",
    "PurchaseError",
    "ServerError",
    "UnknownError",
    "Xapk",
    "XapkCompression",
    "__version__",
    "http_status",
    "is_authentication_error",
    "is_rate_limited",
    "is_timeout",
    "list_devices",
]
