"""Discover signed app and model releases and stage only the required changes."""

import base64
from dataclasses import dataclass, replace
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import URLError

from desktop_agent.infrastructure.model_packs import REQUIRED, ModelPlan, bundled_model_directory
from desktop_agent.infrastructure.update_download import (
    _API, _MAX_INSTALLER_SIZE, _REPOSITORY, _open, Release, UpdateError,
    legacy_release, verify_installer, version_key,
)

from desktop_agent.infrastructure.release_signing import (
    MANIFEST_NAME, MAX_MANIFEST_BYTES, verify_manifest_envelope,
)

_LEGACY_MANIFEST = "munshi_release_manifest.ps1"


@dataclass(frozen=True)
class ReleaseOffer:
    plan: ModelPlan
    full: Release | None
    slim: Release | None
    packs: dict[str, Release]

    @property
    def version(self):
        return self.plan.app_version


def _fetch(url, open_url):
    try:
        with open_url(url) as response:
            return json.loads(response.read(1024 * 1024))
    except URLError as error:
        if getattr(error, "code", None) == 404:
            return None
        raise


def _asset(body, version, name, limit):
    matches = [asset for asset in body["assets"]
               if asset.get("name") == name and asset.get("state") == "uploaded"]
    if len(matches) != 1:
        raise UpdateError(f"Missing or duplicate release asset: {name}")
    asset = matches[0]
    expected = f"https://github.com/{_REPOSITORY}/releases/download/{body['tag_name']}/{name}"
    size, digest = asset.get("size"), asset.get("digest")
    if (asset.get("browser_download_url") != expected
            or type(size) is not int or not 0 < size <= limit
            or not isinstance(digest, str) or len(digest) != 71
            or not digest.startswith("sha256:") or any(c not in "0123456789abcdef" for c in digest[7:])):
        raise UpdateError(f"Invalid release metadata: {name}")
    return Release(version, name, expected, size, digest[7:])


def _download(asset, directory, suffix, open_url, cancelled, consume):
    directory.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with open_url(asset.url) as response, NamedTemporaryFile(
            dir=directory, suffix=suffix, delete=False,
        ) as output:
            path = Path(output.name)
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > asset.size or cancelled():
                    raise UpdateError("Release download exceeded its size or was cancelled")
                output.write(chunk)
        if size != asset.size or cancelled():
            raise UpdateError("Release download was incomplete or cancelled")
        return consume(path)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def _manifest(path, asset, pin, verify):
    verify(path, asset, pin)
    content = path.read_bytes()
    encoding = "utf-16" if content.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    first = content.decode(encoding).splitlines()[0]
    prefix = "# MUNSHI-RELEASE "
    if not first.startswith(prefix):
        raise UpdateError("Unknown release manifest format")
    return json.loads(base64.b64decode(first[len(prefix):], validate=True))


def discover_offer(current, pin, cache, *, open_url=_open, verify=verify_installer):
    return _discover(current, pin, cache, _API, open_url, verify)


def discover_compatible_offer(current, pin, cache, *, open_url=_open, verify=verify_installer):
    url = f"{_API.removesuffix('/latest')}/tags/v{current}"
    return _discover(current, pin, cache, url, open_url, verify)


def _discover(current, pin, cache, url, open_url, verify):
    body = _fetch(url, open_url)
    if not body or body.get("draft") or body.get("prerelease"):
        return None
    tag = body.get("tag_name", "")
    version, marker, sequence = tag.removeprefix("v").partition("-models.")
    try:
        relation = version_key(version) >= version_key(current)
    except ValueError:
        return None
    if not relation:
        return None
    if marker and version != current:
        # Bring older clients to the app baseline before offering model-only updates.
        body = _fetch(f"{_API.removesuffix('/latest')}/tags/v{version}", open_url)
        if not body or body.get("draft") or body.get("prerelease") or body.get("tag_name") != f"v{version}":
            raise UpdateError("The app release required by the model update is unavailable")
        tag, marker = body["tag_name"], ""
    envelope = None
    if isinstance(pin, bytes):
        manifest = _asset(body, version, MANIFEST_NAME, MAX_MANIFEST_BYTES)
        try:
            envelope = _download(manifest, cache, ".json", open_url, lambda: False,
                                 lambda path: path.read_text(encoding="utf-8"))
            data = verify_manifest_envelope(envelope, pin)
        except (UnicodeError, ValueError) as exc:
            raise UpdateError("Could not authenticate the release manifest") from exc
    else:
        if not any(asset.get("name") == _LEGACY_MANIFEST for asset in body.get("assets", [])):
            if marker:
                raise UpdateError("Model release is missing its signed manifest")
            return legacy_release(body, current)
        manifest = _asset(body, version, _LEGACY_MANIFEST, MAX_MANIFEST_BYTES)
        data = _download(manifest, cache, ".ps1", open_url, lambda: False,
                         lambda path: _manifest(path, manifest, pin, verify))
    if data.get("schema") != 1 or data.get("tag") != tag:
        raise UpdateError("The signed manifest does not match the release")
    plan = ModelPlan.parse(data["models"])
    if plan.app_version != version or (marker and sequence != str(plan.sequence)):
        raise UpdateError("The model plan does not match the release version")
    packs = {}
    for pack in plan.packs:
        asset = _asset(body, version, pack.name, 1024**3)
        if (asset.size, asset.sha256) != (pack.size, pack.sha256):
            raise UpdateError("The model download does not match the signed manifest")
        packs[pack.model_id] = asset
    installers = []
    entries = data["installers"]
    if len(entries) != (0 if marker else 2):
        raise UpdateError("Unexpected installers in the signed manifest")
    for suffix in (() if marker else ("", "-slim")):
        name = f"Munshi-Setup-{version}-win-x64{suffix}.exe"
        asset = _asset(body, version, name, _MAX_INSTALLER_SIZE)
        if {"name": name, "size": asset.size, "sha256": asset.sha256} not in entries:
            raise UpdateError("The installer does not match the signed manifest")
        installers.append(replace(asset, signed_manifest=envelope))
    return ReleaseOffer(plan, *(installers or [None, None]), packs)


def stage_pack(offer, model_id, store, cache, cancelled=lambda: False, *, open_url=_open):
    pack = offer.plan.by_id(model_id)
    if pack is None:
        raise UpdateError("The release does not include this model")
    if not store.valid(pack):
        _download(offer.packs[model_id], cache, ".zip", open_url, cancelled,
                  lambda archive: store.stage(archive, pack))
    return pack


def stage_offer(offer, store, cache, cancelled, *, legacy_models=False):
    for pack in offer.plan.packs:
        if cancelled():
            raise UpdateError("Update download cancelled")
        if legacy_models and store.reuse_files(bundled_model_directory(pack.model_id), pack):
            continue
        if pack.model_id in REQUIRED or legacy_models or store.has_model(pack.model_id):
            stage_pack(offer, pack.model_id, store, cache, cancelled)
    return offer.slim
