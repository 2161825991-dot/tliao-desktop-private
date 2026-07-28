#!/usr/bin/env python3
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def private_key_path():
    configured = os.environ.get("AGENT_HUB_RELEASE_SIGNING_KEY")
    if configured:
        return Path(configured).expanduser()
    # Keep the legacy storage path stable across the t聊 brand rename.
    return Path.home() / "Library/Application Support/Agent Hub/Release Signing/release-signing-key.json"


def load_or_create_key(path, create):
    if path.exists():
        value = json.loads(path.read_text(encoding="utf-8"))
        return Ed25519PrivateKey.from_private_bytes(
            base64.urlsafe_b64decode(value["private_key"] + "==")
        )
    if not create:
        raise SystemExit(f"Release signing key is missing: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    key = Ed25519PrivateKey.generate()
    private_bytes = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    public_bytes = key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    value = {
        "algorithm": "Ed25519",
        "key_id": f"ed25519-{hashlib.sha256(public_bytes).hexdigest()[:24]}",
        "private_key": encode(private_bytes),
        "public_key": encode(public_bytes),
    }
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return key


def main():
    parser = argparse.ArgumentParser(description="Hash and sign the t聊 release manifest.")
    parser.add_argument("--release-dir", default="github-release")
    parser.add_argument("--generate-key", action="store_true")
    args = parser.parse_args()

    release_dir = Path(args.release_dir).resolve()
    manifest_path = release_dir / "RELEASE_MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files_path = release_dir / "RELEASE_FILES.txt"
    names = [
        line.strip()
        for line in files_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    key_path = private_key_path()
    key = load_or_create_key(key_path, args.generate_key)
    public_bytes = key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    public_key = encode(public_bytes)
    (release_dir / "release-public-key.txt").write_text(public_key + "\n", encoding="ascii")
    missing = [name for name in names if not (release_dir / name).is_file()]
    if missing:
        raise SystemExit("Missing release files: " + ", ".join(missing))
    manifest["sha256"] = {
        name: hashlib.sha256((release_dir / name).read_bytes()).hexdigest()
        for name in names
    }

    key_id = f"ed25519-{hashlib.sha256(public_bytes).hexdigest()[:24]}"
    manifest["signing"] = {
        "algorithm": "Ed25519",
        "key_id": key_id,
        "public_key_file": "release-public-key.txt",
        "signature_file": "RELEASE_MANIFEST.sig",
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    signature = key.sign(manifest_path.read_bytes())
    (release_dir / "RELEASE_MANIFEST.sig").write_text(encode(signature) + "\n", encoding="ascii")
    print(json.dumps({"key_id": key_id, "public_key": public_key, "files": len(names)}))


if __name__ == "__main__":
    main()
