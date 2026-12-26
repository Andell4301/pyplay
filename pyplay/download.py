# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import base64
import hashlib
import zlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from pyplay.constants import PlayFileType
from pyplay.exceptions import PurchaseError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Iterator

    import httpx

    from pyplay.playprotos.google_play import AppFileMetadata, CompressedAppData, DeliveryResponse, DexMetadata

_CHUNK_SIZE = 64 * 1024
_GZIP = 2


class PackageFormat(StrEnum):
    APK = "apk"
    XAPK = "xapk"


@dataclass(frozen=True)
class DownloadedPackage:
    """A complete package with the served version and final size on disk in bytes."""

    path: Path
    format: PackageFormat
    package_name: str
    version_code: int
    version_name: str | None
    size: int


def _gzip_url(legacy: str, *variants: CompressedAppData) -> str:
    # The legacy URL and type 2 both carry a whole gzip file. Chunked formats do not.
    if legacy.strip():
        return legacy
    return next((data.download_url for data in variants if data.type == _GZIP and data.download_url.strip()), "")


async def _download_chunks(response: httpx.Response, *, gzipped: bool) -> AsyncIterator[bytes]:
    # HTTPX already decodes HTTP Content-Encoding. Play also serves gzip as a file.
    if not gzipped or response.headers.get("Content-Encoding", "").lower() == "gzip":
        async for chunk in response.aiter_bytes(_CHUNK_SIZE):
            yield chunk
        return

    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    try:
        async for chunk in response.aiter_bytes(_CHUNK_SIZE):
            remaining = chunk
            while remaining:
                if decoder.eof:
                    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
                yield decoder.decompress(remaining, _CHUNK_SIZE)
                remaining = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
    except zlib.error:
        msg = "Invalid gzip download"
        raise ValueError(msg) from None
    if not decoder.eof:
        msg = "Truncated or invalid gzip download"
        raise ValueError(msg)


@dataclass(repr=False)
class PlayFile:
    name: str
    url: str
    size: int
    type: PlayFileType
    sha256: str = ""
    sha1: str = ""
    gzip_url: str = ""
    cookie: str = ""

    def __repr__(self) -> str:
        return f"PlayFile(name={self.name!r}, url='<redacted>', size={self.size!r}, type={self.type!r})"

    @property
    def _algorithm(self) -> str:
        return "sha256" if self.sha256 else "sha1"

    def _matches(self, digest: bytes) -> bool:
        expected = (self.sha256 or self.sha1).rstrip("=").replace("+", "-").replace("/", "_")
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=") == expected

    def already_downloaded(self, path: Path) -> bool:
        if not (self.sha256 or self.sha1):
            return False
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != self.size:
                return False
            with path.open("rb") as existing:
                return self._matches(hashlib.file_digest(existing, self._algorithm).digest())
        except OSError:
            return False

    async def save(self, response: httpx.Response, path: Path) -> int:
        if self.size < 0:
            msg = f"Invalid download size: {self.size}"
            raise ValueError(msg)
        digest = hashlib.new(self._algorithm) if self.sha256 or self.sha1 else None
        actual = 0
        # A sibling temporary file lets us replace the destination only after validation.
        with TemporaryDirectory(dir=path.parent) as directory:
            partial = Path(directory) / "download"
            with partial.open("wb") as output:
                async for chunk in _download_chunks(response, gzipped=bool(self.gzip_url)):
                    actual += len(chunk)
                    if actual > self.size:
                        break
                    if digest:
                        digest.update(chunk)
                    output.write(chunk)
            if actual != self.size:
                msg = f"Download size mismatch: expected {self.size} bytes, got {actual}"
                raise ValueError(msg)
            if digest and not self._matches(digest.digest()):
                msg = f"Download checksum mismatch for {self.name}"
                raise ValueError(msg)
            partial.replace(path)
        return actual


def _dex_file(name: str, metadata: DexMetadata) -> PlayFile | None:
    compressed = _gzip_url("", metadata.compressed_app_data)
    if not metadata.download_url.strip() and not compressed:
        return None
    return PlayFile(
        name=f"{name}.dm",
        url=metadata.download_url,
        size=metadata.download_size,
        type=PlayFileType.DEX,
        sha256=metadata.sha256,
        gzip_url=compressed,
    )


def has_patch(response: DeliveryResponse) -> bool:
    data = response.app_delivery_data
    files = (data, *data.split_delivery_data, *data.additional_file)
    return any(file.patch_data.download_url.strip() for file in files)


def _available(url: str, compressed: str, patch: str) -> bool:
    if url.strip() or compressed.strip():
        return True
    if patch.strip():
        msg = "Play supplied only a binary patch. Request full files without installed_version_code."
        raise PurchaseError(msg)
    return False


def _extra_files(package_name: str, version_code: int, extras: Iterable[AppFileMetadata]) -> Iterator[PlayFile]:
    asset_count = 0
    for extra in extras:
        if not _available(extra.download_url, extra.compressed_download_url, extra.patch_data.download_url):
            continue
        version = extra.version_code or version_code
        match extra.file_type:
            case 0:
                file_type, name = PlayFileType.OBB, f"main.{version}.{package_name}.obb"
            case 1:
                file_type, name = PlayFileType.PATCH, f"patch.{version}.{package_name}.obb"
            case 2:
                asset_count += 1
                suffix = "" if asset_count == 1 else f"-{asset_count}"
                file_type, name = PlayFileType.ASSET_PACK, f"{package_name}-{version}-asset{suffix}.apk"
            case _:
                continue
        yield PlayFile(
            name,
            extra.download_url,
            extra.download_size,
            file_type,
            sha1=extra.sha1,
            gzip_url=extra.compressed_download_url.strip(),
        )


def delivery_files(package_name: str, response: DeliveryResponse, version_code: int) -> list[PlayFile]:
    data = response.app_delivery_data
    files: list[PlayFile] = []
    base_gzip = _gzip_url(data.compressed_download_url, data.compressed_app_data, data.alternate_compressed_app_data)
    if _available(data.download_url, base_gzip, data.patch_data.download_url):
        cookies = "; ".join(f"{c.name}={c.value}" for c in data.download_auth_cookie if c.name.strip())
        files.append(
            PlayFile(
                name="base.apk",
                url=data.download_url,
                size=data.download_size,
                type=PlayFileType.BASE,
                sha256=data.sha256,
                sha1=data.sha1,
                gzip_url=base_gzip,
                cookie=cookies,
            )
        )

    files.extend(_extra_files(package_name, data.served_version_code or version_code, data.additional_file))
    for split in data.split_delivery_data:
        compressed = _gzip_url(
            split.compressed_download_url, split.compressed_app_data, split.alternate_compressed_app_data
        )
        if not _available(split.download_url, compressed, split.patch_data.download_url):
            continue
        if not split.name.strip():
            msg = "Missing split name"
            raise ValueError(msg)
        files.append(
            PlayFile(
                name=f"{split.name}.apk",
                url=split.download_url,
                size=split.download_size,
                type=PlayFileType.SPLIT,
                sha256=split.sha256,
                sha1=split.sha1,
                gzip_url=compressed,
            )
        )
        if dex := _dex_file(split.name, split.dex_metadata):
            files.append(dex)
    if dex := _dex_file("base", data.dex_metadata):
        files.append(dex)

    _validate_names(files)
    return files if any(file.type != PlayFileType.DEX for file in files) else []


def _validate_names(files: list[PlayFile]) -> None:
    names: set[str] = set()
    for file in files:
        if any(char in file.name for char in ("/", "\\", ":", "\x00")) or file.name in names:
            msg = "Invalid or duplicate delivery filename"
            raise ValueError(msg)
        names.add(file.name)
