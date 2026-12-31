"""Create and use a per-user DPAPI-protected Munshi release signing key."""

import argparse
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import win32crypt

_NO_UI = 1


def load_private_key(path: Path) -> Ed25519PrivateKey:
    _, private_bytes = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, _NO_UI)
    return Ed25519PrivateKey.from_private_bytes(private_bytes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "public"))
    parser.add_argument("key_file", type=Path)
    args = parser.parse_args()
    path = args.key_file.resolve()
    repository = Path(__file__).resolve().parents[1]
    if args.operation == "generate":
        if path.is_relative_to(repository):
            parser.error("Store the private key outside the repository.")
        path.parent.mkdir(parents=True, exist_ok=True)
        private_key = Ed25519PrivateKey.generate()
        encrypted = win32crypt.CryptProtectData(
            private_key.private_bytes_raw(), "Munshi release signing", None, None, None, _NO_UI,
        )
        with path.open("xb") as output:
            output.write(encrypted)
    else:
        private_key = load_private_key(path)
    print(private_key.public_key().public_bytes_raw().hex())


if __name__ == "__main__":
    main()
