"""Ed25519 envelopes for Munshi's release manifests."""

import base64
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MANIFEST_NAME = "munshi_release_manifest.json"
MAX_MANIFEST_BYTES = 128 * 1024
SIGNING_CONTEXT = b"Munshi release manifest v1\0"


def trusted_public_key(path: Path) -> bytes | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    value = raw.strip()
    return bytes.fromhex(value.decode("ascii")) if re.fullmatch(rb"[0-9a-f]{64}", value) else None


def verify_manifest_envelope(envelope: str, public_key: bytes) -> dict:
    if not isinstance(envelope, str) or len(envelope) > MAX_MANIFEST_BYTES:
        raise ValueError("Invalid signed release manifest size")
    try:
        fields = json.loads(envelope)
        if type(fields) is not dict or fields.keys() != {"payload", "signature"}:
            raise ValueError("Unknown signed release manifest envelope")
        payload = base64.b64decode(fields["payload"], validate=True)
        signature = base64.b64decode(fields["signature"], validate=True)
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, SIGNING_CONTEXT + payload)
        manifest = json.loads(payload)
        if type(manifest) is not dict or type(manifest.get("schema")) is not int or manifest["schema"] != 1:
            raise ValueError("Unknown signed release manifest schema")
        return manifest
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise ValueError("Release manifest signature or format is invalid") from exc
