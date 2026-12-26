# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import stat
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from typing import Any, Self, cast
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

_MANIFEST = "manifest.json"
_MAX_MANIFEST_SIZE = 16 * 1024 * 1024
_MAX_SIZE = (1 << 64) - 1


class XapkCompression(IntEnum):
    STORED = ZIP_STORED
    DEFLATED = ZIP_DEFLATED


@dataclass(frozen=True)
class _Member:
    path: Path
    size: int
    crc: int


def _number(value: object) -> int:
    # XAPK writers use both JSON numbers and decimal strings.
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= _MAX_SIZE:
        msg = "Expected an unsigned integer in the XAPK manifest"
        raise ValueError(msg)
    return value


def _members(path: Path, archive: ZipFile) -> dict[str, _Member]:
    members: dict[str, _Member] = {}
    names: set[str] = set()
    for info in archive.infolist():
        name = info.filename
        if (
            name != info.orig_filename
            or "\\" in name
            or ":" in name
            or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
            or stat.S_ISLNK(info.external_attr >> 16)
            or name in names
        ):
            msg = f"Unsafe or duplicate XAPK member: {name!r}"
            raise ValueError(msg)
        names.add(name)
        if not info.is_dir():
            members[name] = _Member(path, info.file_size, info.CRC)
    return members


class _Archive:
    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()
        with ZipFile(self.path) as archive:
            self.members = _members(self.path, archive)
            manifest = self.members.pop(_MANIFEST, None)
            if not manifest or manifest.size > _MAX_MANIFEST_SIZE:
                msg = "Missing or oversized XAPK manifest"
                raise ValueError(msg)
            raw = archive.read(_MANIFEST)
            if len(raw) != manifest.size:
                msg = "XAPK manifest size mismatch"
                raise ValueError(msg)
            data = json.loads(raw)
        if not isinstance(data, dict) or "split_apks" not in data:
            msg = "Invalid XAPK manifest"
            raise ValueError(msg)
        self.manifest = cast("dict[str, Any]", data)
        package = self.manifest.get("package_name")
        if not isinstance(package, str) or not package.strip():
            msg = "Missing XAPK package name"
            raise ValueError(msg)
        self.package = package
        self.version = _number(self.manifest.get("version_code"))
        if "total_size" in self.manifest:
            _number(self.manifest["total_size"])
        self.splits = self._index_splits()

    def _index_splits(self) -> dict[str, dict[str, Any]]:
        files: set[str] = set()
        splits: dict[str, dict[str, Any]] = {}
        entries = self.manifest["split_apks"]
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in cast("list[object]", entries)):
            msg = "Expected a list of split APKs in the XAPK manifest"
            raise ValueError(msg)
        for split in cast("list[dict[str, Any]]", entries):
            split_id, name = split.get("id"), split.get("file")
            if not isinstance(split_id, str) or not split_id.strip() or split_id in splits:
                msg = "Invalid or duplicate XAPK split ID"
                raise ValueError(msg)
            if not isinstance(name, str) or not name.endswith(".apk") or name not in self.members or name in files:
                msg = f"Invalid or duplicate APK for split {split_id!r}"
                raise ValueError(msg)
            splits[split_id] = split
            files.add(name)
        return splits


class Xapk:
    """Inspect or combine XAPKs. Keep the input files available until save completes."""

    def __init__(self, path: Path) -> None:
        self._archive = _Archive(path)
        self._sources = {self._archive.path}

    @classmethod
    def open(cls, path: Path) -> Self:
        return cls(path)

    @property
    def manifest(self) -> dict[str, Any]:
        return deepcopy(self._archive.manifest)

    @property
    def base_apk(self) -> str | None:
        return self.splits.get("base")

    @property
    def splits(self) -> dict[str, str]:
        return {split_id: split["file"] for split_id, split in self._archive.splits.items()}

    def with_split_from(self, source: Path, split_id: str) -> Self:
        """Add or replace one non-base split, identified by its manifest ID."""
        current, other = self._archive, _Archive(source)
        if current.package != other.package or current.version != other.version:
            msg = "XAPK package name or version code does not match"
            raise ValueError(msg)
        if split_id == "base" or split_id not in other.splits:
            msg = f"Expected a non-base split ID from the source XAPK, got {split_id!r}"
            raise ValueError(msg)

        split = other.splits[split_id]
        name = split["file"]
        previous = self.splits.get(split_id)
        if name in current.members and name != previous:
            msg = f"XAPK already contains another file named {name!r}"
            raise ValueError(msg)
        member = other.members[name]
        if "total_size" in current.manifest:
            total = current.manifest["total_size"]
            old_size = current.members[previous].size if previous else 0
            remaining = _number(total) - old_size
            if remaining < 0 or remaining + member.size > _MAX_SIZE:
                msg = "Invalid XAPK total_size"
                raise ValueError(msg)
            updated = remaining + member.size
            current.manifest["total_size"] = str(updated) if isinstance(total, str) else updated

        if previous:
            del current.members[previous]
        current.members[name] = member
        self._sources.add(member.path)
        current.splits[split_id] = split
        current.manifest["split_apks"] = list(current.splits.values())
        return self

    def save(self, destination: Path, *, compression: XapkCompression = XapkCompression.STORED) -> None:
        """Stream the selected members to a new archive, preserving all source files."""
        compression = XapkCompression(compression)
        destination = Path(destination)
        if destination.exists() and any(destination.samefile(source) for source in self._sources):
            msg = "XAPK destination must differ from all input archives"
            raise ValueError(msg)
        manifest = json.dumps(self._archive.manifest, ensure_ascii=False, allow_nan=False, indent=2).encode()
        if len(manifest) > _MAX_MANIFEST_SIZE:
            msg = "XAPK manifest is too large"
            raise ValueError(msg)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as directory:
            partial = Path(directory) / "bundle.xapk"
            with ExitStack() as stack, ZipFile(partial, "w", compression=compression) as output:
                sources = {path: stack.enter_context(ZipFile(path)) for path in self._sources}
                for name, member in self._archive.members.items():
                    archive = sources[member.path]
                    info = archive.getinfo(name)
                    if info.file_size != member.size or member.crc != info.CRC:
                        msg = f"XAPK member changed since opening: {name!r}"
                        raise ValueError(msg)
                    entry = ZipInfo(name)
                    entry.file_size = member.size
                    entry.compress_type = compression
                    with archive.open(info) as reader, output.open(entry, "w") as writer:
                        copyfileobj(reader, writer)
                    if entry.file_size != member.size:
                        msg = f"XAPK member size mismatch: {name!r}"
                        raise ValueError(msg)
                output.writestr(_MANIFEST, manifest)
            partial.replace(destination)
