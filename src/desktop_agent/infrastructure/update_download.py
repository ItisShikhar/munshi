"""Download verified Windows installers from Munshi's GitHub release channel."""

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from desktop_agent.infrastructure.release_signing import MAX_MANIFEST_BYTES, verify_manifest_envelope
from desktop_agent.product_metadata import REPOSITORY_URL

_REPOSITORY = urlsplit(REPOSITORY_URL).path.strip("/")
_API = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_MAX_INSTALLER_SIZE = 2 * 1024**3
_ALLOWED_HOSTS = {
    "api.github.com", "github.com", "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


class UpdateError(RuntimeError):
    pass


def version_key(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]{1,8}(\.[0-9]{1,8}){2}", value):
        raise ValueError("Invalid release version")
    return tuple(int(part) for part in value.split("."))


@dataclass(frozen=True)
class Release:
    version: str
    name: str
    url: str
    size: int
    sha256: str
    signed_manifest: str | None = None


def _allowed_url(url: str) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.netloc.lower() in _ALLOWED_HOSTS


class _ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed_url(newurl):
            raise UpdateError("Unexpected release download host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    if not _allowed_url(url):
        raise UpdateError("Unexpected release URL")
    return build_opener(_ReleaseRedirect()).open(
        Request(url, headers={"User-Agent": "Munshi-Updates"}), timeout=30,
    )


def latest_release(current: str, *, open_url=_open) -> Release | None:
    try:
        with open_url(_API) as response:
            body = json.loads(response.read(1024 * 1024))
    except URLError as exc:
        if getattr(exc, "code", None) == 404:
            return None
        raise
    return legacy_release(body, current)


def legacy_release(body, current):
    if body.get('draft') or body.get('prerelease'):
        return None
    tag = body.get("tag_name", "")
    version = tag.removeprefix("v")
    try:
        if version_key(version) <= version_key(current):
            return None
    except ValueError:
        return None
    name = f"Munshi-Setup-{version}-win-x64.exe"
    expected = f"https://github.com/{_REPOSITORY}/releases/download/{tag}/{name}"
    for asset in body.get("assets", []):
        if asset.get("name") != name or asset.get("state") != "uploaded":
            continue
        url, size, digest = asset.get("browser_download_url"), asset.get("size"), asset.get("digest")
        if (url != expected or type(size) is not int or not 0 < size <= _MAX_INSTALLER_SIZE
                or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise UpdateError("Missing or invalid release asset integrity metadata")
        return Release(version, name, url, size, digest[7:])
    return None


def trusted_certificate(path: Path) -> str | None:
    try:
        pin = path.read_text(encoding="ascii").strip().lower()
    except (OSError, UnicodeError):
        return None
    return pin if re.fullmatch(r"[0-9a-f]{64}", pin) else None


def verify_authenticode(path: Path, certificate_sha256: str) -> None:
    """Require a valid Authenticode signature and the embedded publisher certificate."""
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    command = """
$ErrorActionPreference = 'Stop'
$s = Get-AuthenticodeSignature -LiteralPath $env:MUNSHI_VERIFY_INSTALLER
if ($s.Status -ne 'Valid' -or !$s.SignerCertificate) { exit 1 }
$sha = [Security.Cryptography.SHA256]::Create()
try { [BitConverter]::ToString($sha.ComputeHash($s.SignerCertificate.RawData)).Replace('-', '') }
finally { $sha.Dispose() }
"""
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "MUNSHI_VERIFY_INSTALLER": str(path.resolve())},
        capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    if result.returncode or result.stdout.strip().lower() != certificate_sha256:
        raise UpdateError("Installer signature is invalid or belongs to a different publisher")


def verify_installer(path: Path, release: Release, pin: str | bytes, *, verify_signature=verify_authenticode):
    if isinstance(pin, bytes):
        try:
            manifest = verify_manifest_envelope(release.signed_manifest, pin)
        except ValueError as exc:
            raise UpdateError("Could not authenticate the installer manifest") from exc
        tag = f"v{release.version}"
        base_name = f"Munshi-Setup-{release.version}-win-x64"
        expected_url = f"https://github.com/{_REPOSITORY}/releases/download/{tag}/{release.name}"
        entry = {"name": release.name, "size": release.size, "sha256": release.sha256}
        entries = manifest.get("installers")
        if (manifest.get("tag") != tag or release.url != expected_url
                or release.name not in {base_name + ".exe", base_name + "-slim.exe"}
                or not isinstance(entries, list) or entry not in entries):
            raise UpdateError("The signed manifest does not authorize this installer")
    if path.stat().st_size != release.size:
        raise UpdateError("Installer size does not match the release")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != release.sha256:
            raise UpdateError("Installer digest does not match the release")
    if isinstance(pin, str):
        verify_signature(path, pin)


def _remember_release(directory: Path, release: Release) -> None:
    temp = directory / "ready.json.tmp"
    try:
        temp.write_text(json.dumps(asdict(release)), encoding="utf-8")
        temp.replace(directory / "ready.json")
    finally:
        temp.unlink(missing_ok=True)


def cached_installer(current: str, directory: Path, pin: str | bytes, *, verify=verify_installer):
    """Recover a ready installer while offline, verifying the bytes and signer again."""
    try:
        manifest = directory / "ready.json"
        with manifest.open("rb") as stream:
            candidate = Release(**json.loads(stream.read(2 * MAX_MANIFEST_BYTES + 4096)))
        expected_name = f"Munshi-Setup-{candidate.version}-win-x64.exe"
        names = {expected_name, expected_name.removesuffix(".exe") + "-slim.exe"}
        if (version_key(candidate.version) <= version_key(current) or candidate.name not in names
                or type(candidate.size) is not int or not 0 < candidate.size <= _MAX_INSTALLER_SIZE
                or not re.fullmatch(r"[0-9a-f]{64}", candidate.sha256)):
            return None
        # Reconstruct the download URL instead of trusting the cached URL.
        base = f"https://github.com/{_REPOSITORY}/releases/download"
        urls = {f"{base}/{tag}/{candidate.name}" for tag in (candidate.version, f"v{candidate.version}")}
        if candidate.url not in urls:
            return None
        installer = directory / candidate.name
        verify(installer, candidate, pin)
        return candidate, installer
    except (OSError, ValueError, TypeError, UpdateError, subprocess.TimeoutExpired):
        return None


def download_installer(release: Release, directory: Path, pin: str | bytes, *,
                       open_url=_open, verify_signature=verify_authenticode, cancelled=lambda: False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / release.name
    if target.exists():
        try:
            verify_installer(target, release, pin, verify_signature=verify_signature)
            _remember_release(directory, release)
            return target
        except (OSError, UpdateError):
            target.unlink(missing_ok=True)
    temp = None
    try:
        with open_url(release.url) as response, NamedTemporaryFile(
            dir=directory, prefix="update-", suffix=".part.exe", delete=False,
        ) as stream:
            temp = Path(stream.name)
            size = 0
            while chunk := response.read(1024 * 1024):
                if cancelled():
                    raise UpdateError("Update download cancelled")
                size += len(chunk)
                if size > release.size:
                    raise UpdateError("Installer exceeded the release size")
                stream.write(chunk)
        verify_installer(temp, release, pin, verify_signature=verify_signature)
        if cancelled():
            raise UpdateError("Update download cancelled")
        temp.replace(target)
        _remember_release(directory, release)
        return target
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
