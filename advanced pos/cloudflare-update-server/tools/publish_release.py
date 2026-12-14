"""Sign a Windows POS installer without storing the private key in this repo."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")


def main() -> int:
    parser = argparse.ArgumentParser(description="Hash and Ed25519-sign an Advanced Business POS Setup.exe release.")
    parser.add_argument("setup", type=Path, help="Built AdvancedBusinessPOS-Setup.exe")
    parser.add_argument("version", help="Release version, for example 1.0.8")
    parser.add_argument("--key", type=Path, required=True, help="Path to the offline Ed25519 private PEM")
    parser.add_argument("--notes", default="", help="Short release notes shown on the shop update page")
    args = parser.parse_args()

    if not VERSION_RE.fullmatch(args.version):
        parser.error("version must have three numeric components, such as 1.0.8")
    setup = args.setup.resolve(strict=True)
    with setup.open("rb") as stream:
        if stream.read(2) != b"MZ":
            parser.error("setup file is not a Windows executable")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()

    # The key is read only here. This script never copies it or prints its contents.
    key = serialization.load_pem_private_key(args.key.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        parser.error("key must be an unencrypted Ed25519 private PEM")
    signature = key.sign(f"pos-release:v1:{args.version}:{digest}".encode("utf-8"))
    sidecar = setup.with_suffix(".sig.json")
    sidecar.write_text(json.dumps({
        "version": args.version,
        "sha256": digest,
        "signature": base64.b64encode(signature).decode("ascii"),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Installer: {setup}")
    print(f"SHA-256:   {digest}")
    print(f"Signature: {sidecar}")
    print("Open the Worker dashboard > Releases; upload this installer and signature file, then enter the release notes.")
    if args.notes:
        print(f"Release notes to paste: {args.notes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
