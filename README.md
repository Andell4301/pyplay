# Google Play API Python Library

A Python library for interacting with the Google Play API.

This would not be possible without the excellent work of [AuroraOSS's GPlayApi](https://gitlab.com/AuroraOSS/gplayapi) and [EFF's rs-google-play](https://github.com/EFForg/rs-google-play), both of which this project draws from and was inspired by.

The protobuf files and device configs are sourced from both projects. The protobuf definitions have been modified for snake_case naming and a few consistency changes with the Rust version of this library.

[gplaydl](https://github.com/rehmatworks/gplaydl) informed the download handling and provided the [Pixel Watch 2 profiles](pyplay/res/LICENSE.gplaydl). Use `google_pixel_watch_2` for Android 17 or `google_pixel_watch_2_android_13` for Android 13.

This is an unofficial client for interacting with Google Play APIs. It is not affiliated with, endorsed by, or supported by Google. Users are responsible for complying with Google Play’s terms and any applicable laws or third-party licenses.


## Notes

- I try to keep this reasonably up to date with relevant changes from Aurora and EFF.
- This library will generally follow updates I make in the [Rust version](https://github.com/Andell4301/playrs) I update in tandem.
- This code is primarily for my own use, so I cannot guarantee that breaking changes will not happen.
- I did not originally plan to open source this, so the git history was wiped when publishing. This project has been around for a while, though.
- Not all code paths have been tested, especially areas I do not personally use.

## Usage

```py
from pathlib import Path
from pyplay import AuthData, GooglePlayAPI

async def download(email: str, aas_token: str, package: str):
    auth_data = AuthData(email=email, aas_token=aas_token)
    async with GooglePlayAPI(auth_data=auth_data, device="google_pixel_9a", locale="en_US") as api:
        await api.setup()
        await api.download_app(package, output_dir=Path("."), additional_locales=["de", "fr-CA"])
```

### Reusing a device

After setup, `api.get_device_identity()` returns `(gsf_id, security_token)` if Play supplied both, otherwise `None`. Store the hexadecimal ID and unsigned 64-bit token together as credentials. On a later run with the same device profile, call `api.set_device_identity(gsf_id, security_token)` before setup or supply both fields in `AuthData`.

A client with a GSF ID and an auth token skips setup unless you call `await api.setup(force=True)`. Forced check-ins reuse a complete pair. Read the pair again after setup in case Play updated it. The library does not persist it.

You can also pass an existing device and an `httpx.AsyncClient`. The API keeps the device's locale and property overrides. If you supply a client, you control its lifetime, timeouts and redirect settings.

```py
import httpx
from pyplay import AuthData, Device, GooglePlayAPI, Locale

device = Device("google_pixel_7a", Locale.parse("ja_JP"))
auth = AuthData(email=email, auth_token=auth_token)
async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
    async with GooglePlayAPI(auth, device=device, client=client) as api:
        await api.setup()
```

### App details

After `setup()`, use `get_items` to fetch one or more packages in a single request. Play can omit packages, so match results by package name.

```py
for item in await api.get_items(["com.android.chrome", "org.mozilla.firefox"]):
    metadata = item.metadata
    print(metadata.package_name.data, api.get_item_developer_name(item))
    print(metadata.generic_metadata.summary.data)
```

The same item type appears in `StreamResponse.item`. The developer helper prefers the name on the listing because the raw `developer_name` field can identify the merchant. Use `get_app_details_by_package_name` and `get_bulk_app_details_by_package_names` for the original details responses.

For update checks, pass the installed version and derived APK ID for each package you have installed. Play can then return patch sizes in the APK metadata.

```py
from pyplay import InstalledApp

installed = {"com.example": InstalledApp(version_code=40, derived_apk_id=7)}
items = await api.get_items(["com.example"], installed=installed)
```

Use `pyplay.constants.Restriction.from_item_code(code)` for `getItems` availability and `Restriction(code)` for legacy details. For example, code 2 means a purchase is required in `getItems` and a country restriction in details.

### Streams and downloads

For streams that return items and a node tree, use `await api.get_stream_tree_response("getHomeStream?c=3")`. The returned `StreamResponse` has `item` and `tree` fields. The same method accepts child URLs and page URLs with a `ptkn` cursor.

Use `additional_locales` with `get_delivery_response`, `purchase`, or `download_app` to request language splits alongside the device locale. The primary metadata language stays unchanged.

Downloads stream to disk and use whole-file gzip transfers when available. Pyplay checks the final size and the SHA-256 digest supplied by Play, falling back to SHA-1 when available. It reuses loose files only after a digest and size match. XAPKs are assembled separately so existing loose files survive. Only selected files count toward the two-file minimum for an XAPK.

Delivery methods accept `installed_derived_apk_id`, `installed_frosting_id`, and `patch_formats` alongside a positive `installed_version_code`. The single `patch_format` argument is also supported. Use `purchase` to inspect binary patches. If Play only offers a patch for any required file, `download_app` stops before writing an incomplete package. Omit the installed version to request full files.

### Downloading a single package

`download_package` takes a filename stem and appends `.apk` for a standalone app or `.xapk` when multiple files are selected. It requires a base APK and replaces the destination only after the download and any archive assembly succeed. The existing `download_app` method keeps its naming, return value and loose-file behavior.

```py
from pathlib import Path

package = await api.download_package("com.example.app", Path("downloads"), "release.arm64")
print(package.path, package.size)
```

`DownloadedPackage` includes the path, format, package name, final size in bytes and served version code. If Play omits the served code, it uses the requested code. The version name is available only if the listing matches that code. XAPKs use stored members by default so nested APKs are seekable. Pass `compression=XapkCompression.DEFLATED` to compress them.

### Inspecting and combining XAPKs

```py
from pathlib import Path
from pyplay import Xapk

downloads = Path("downloads")
app = Xapk.open(downloads / "release.arm64.xapk")
print(app.base_apk)
app.with_split_from(downloads / "release.arm32.xapk", "config.armeabi_v7a")
app.save(downloads / "release.xapk")
```

`app.manifest` returns a copy of the current manifest and `app.splits` maps IDs to filenames, including the base when present. Use a split ID without the `.apk` suffix. Both archives must have the same package name and version code. `with_split_from` adds or replaces a split in memory and returns the same object. The base stays intact. Keep the inputs available until saving finishes. Saving streams the selected files and atomically replaces a separate output. Pass `compression=XapkCompression.DEFLATED` to `save` for a compressed archive. Manifest JSON is limited to 16 MiB.

### Inspecting errors

Import `http_status`, `is_authentication_error`, `is_rate_limited` and `is_timeout` from `pyplay` and pass the caught exception. Authentication errors include HTTP 401. Rate limits correspond to HTTP 429. A timeout indicates a transport or I/O timeout. Callers decide whether to retry.

### Updating existing callers

`ReviewFilter.ONE` and `ReviewFilter.TWO` now serialize as `"rating=1"` and `"rating=2"`. The strings `"1"` and `"2"` still select positive and critical reviews. Use the enum members in calls to `get_reviews`.

Existing `Restriction` names remain available as aliases. If you store `.name`, expect the updated names when reading an enum member. Details codes 7 and 9 now report `UNAVAILABLE_UNLESS_PURCHASED` and `UNAVAILABLE_DEVICE_HARDWARE`. When processing delivery files, handle `PlayFileType.ASSET_PACK` as an APK.

## Logging

Pyplay uses Python's standard `logging` module and leaves handlers and log levels to the calling application. To send its debug logs to stderr:

```py
import logging
import sys

logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="%(levelname)s %(name)s: %(message)s",
)
logging.getLogger("pyplay").setLevel(logging.DEBUG)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
```

Set the `pyplay` logger to `logging.INFO` for authentication and download progress, or `logging.ERROR` to suppress informational and warning messages. Request logs include method and route context; structured log records also provide request IDs, timing, status, and response sizes for custom handlers. Download completion records include byte and file counts.

Pyplay's own logs and request error messages omit URL query strings and complete credential values. `repr(AuthData(...))` hides emails, IDs, and cookies. Token fields show only a three-character prefix and suffix when the value contains at least twelve printable ASCII characters without whitespace; shorter or non-printable tokens remain redacted. `repr(PlayFile(...))` hides its download URL.

These safeguards apply to Pyplay's own representations, logs, and error messages. HTTPX and other dependencies have their own logging behavior. Keep their log levels at `WARNING` or higher as shown above: HTTPX request logs can include signed download URLs and other sensitive query parameters. Accessing credential fields directly, logging raw request headers, or printing the OAuth helper's output still exposes complete credentials.

## Tests

With the project dependencies installed, run the regression tests without making network requests:

```sh
python -m unittest discover -s tests -v
```
