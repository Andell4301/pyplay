# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from pyplay.xapk import Xapk, XapkCompression


def make_xapk(path: Path, files: dict[str, bytes], splits: dict[str, str], **fields: object) -> Path:
    manifest = {
        "package_name": "example.app",
        "version_code": 42,
        "split_apks": [{"id": key, "file": name, "extra": True} for key, name in splits.items()],
        **fields,
    }
    with ZipFile(path, "w") as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
        archive.writestr("manifest.json", json.dumps(manifest))
    return path


class XapkTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.original = make_xapk(
            self.root / "first.xapk",
            {"base.apk": b"base", "config.en.apk": b"old", "icon.png": b"icon"},
            {"base": "base.apk", "config.en": "config.en.apk"},
            total_size=7,
            custom={"flag": True},
        )
        self.donor = make_xapk(
            self.root / "second.xapk",
            {"alt/en.apk": b"updated", "config.de.apk": b"extra"},
            {"config.en": "alt/en.apk", "config.de": "config.de.apk"},
            version_code="42",
        )
        self.output = self.root / "merged.xapk"

    def test_merge_and_replace_preserve_both_inputs_and_manifest_metadata(self) -> None:
        before = self.original.read_bytes(), self.donor.read_bytes()
        self.assertIsNone(Xapk.open(self.donor).base_apk)
        package = Xapk.open(self.original).with_split_from(self.donor, "config.de")
        package.with_split_from(self.donor, "config.en").with_split_from(self.donor, "config.de")
        package.save(self.output)
        self.assertEqual((self.original.read_bytes(), self.donor.read_bytes()), before)

        result = Xapk.open(self.output)
        self.assertEqual(result.base_apk, "base.apk")
        self.assertEqual(result.splits, {"base": "base.apk", "config.en": "alt/en.apk", "config.de": "config.de.apk"})
        self.assertEqual(result.manifest, package.manifest)
        self.assertEqual(result.manifest["total_size"], 16)
        self.assertTrue(result.manifest["custom"]["flag"])
        self.assertTrue(result.manifest["split_apks"][1]["extra"])
        with ZipFile(self.output) as archive:
            self.assertNotIn("config.en.apk", archive.namelist())
            self.assertEqual(archive.read("alt/en.apk"), b"updated")
            self.assertEqual(archive.read("config.de.apk"), b"extra")
            self.assertEqual(archive.read("icon.png"), b"icon")
            self.assertTrue(all(entry.compress_type == ZIP_STORED for entry in archive.infolist()))

    def test_deflated_output_and_string_total_size(self) -> None:
        source = make_xapk(self.original, {"base.apk": b"base"}, {"base": "base.apk"}, total_size="4")
        package = Xapk.open(source).with_split_from(self.donor, "config.de")
        package.save(self.output, compression=XapkCompression.DEFLATED)
        with ZipFile(self.output) as archive:
            self.assertTrue(all(entry.compress_type == ZIP_DEFLATED for entry in archive.infolist()))
            self.assertEqual(json.loads(archive.read("manifest.json"))["total_size"], "9")

    def test_rejects_incompatible_missing_and_conflicting_splits_without_applying_changes(self) -> None:
        package = Xapk.open(self.original)
        before = package.manifest
        for fields in ({"package_name": "other.app"}, {"version_code": 43}, {"version_code": True}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                make_xapk(self.donor, {"de.apk": b"de"}, {"de": "de.apk"}, **fields)
                package.with_split_from(self.donor, "de")
        make_xapk(self.donor, {"base.apk": b"collision"}, {"other": "base.apk"})
        for split_id in ("base", "missing", "other"):
            with self.subTest(split_id=split_id), self.assertRaises(ValueError):
                package.with_split_from(self.donor, split_id)
        self.assertEqual(package.manifest, before)

    def test_rejects_unsafe_names_and_inconsistent_manifests(self) -> None:
        for name in ("../escape.apk", r"..\escape.apk", "/absolute.apk", "C:/drive.apk", "nested/./bad.apk"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Xapk.open(make_xapk(self.donor, {name: b"bad"}, {"split": name}))
        for splits in ({"missing": "absent.apk"}, {"a": "part.apk", "b": "part.apk"}, {"": "part.apk"}):
            with self.subTest(splits=splits), self.assertRaises(ValueError):
                Xapk.open(make_xapk(self.donor, {"part.apk": b"part"}, splits))
        link = ZipInfo("shortcut")
        link.external_attr = stat.S_IFLNK << 16
        with ZipFile(self.original, "a") as archive:
            archive.writestr(link, b"base.apk")
        with self.assertRaises(ValueError):
            Xapk.open(self.original)

    def test_inputs_and_existing_output_survive_aliases_and_corrupt_members(self) -> None:
        package = Xapk.open(self.original).with_split_from(self.donor, "config.de")
        alias = self.root / "alias.xapk"
        alias.hardlink_to(self.original)
        for path in (self.original, self.donor, alias):
            with self.subTest(path=path), self.assertRaises(ValueError):
                package.save(path)

        self.output.write_bytes(b"keep")
        self.donor.write_bytes(self.donor.read_bytes().replace(b"extra", b"wrong", 1))
        with self.assertRaises(BadZipFile):
            package.save(self.output)
        self.assertEqual(self.output.read_bytes(), b"keep")
