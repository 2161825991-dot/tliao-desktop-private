"""Stage signed connector metadata from a fixed GitHub revision for the Hub."""

import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


REVISION = "d843ea8e50242af4c3e22f482f202a7564128d91"
RAW_BASE = "https://raw.githubusercontent.com/2161825991-dot/agent-hub-bootstrap"
PUBLIC_KEY = "BEuW3xmEu_5b3anZMMow5TIojPTSU5qghf776UPu2i4"
METADATA_FILES = ("RELEASE_MANIFEST.json", "RELEASE_MANIFEST.sig", "release-public-key.txt")
INVITE_FILES = (
    "join-agenthub.ps1",
    "join-agenthub.sh",
    "install-agent.ps1",
    "install-agent.sh",
    "agenthub_openclaw_connector.mjs",
    "agenthub_hermes_connector.py",
    "agenthub_claude_code_connector.mjs",
    "agenthub_codex_connector.mjs",
    "agenthub_mcp_server.py",
    "verify-release.mjs",
    "verify-release.py",
)


def read_release_file(checkout, name):
    if checkout is not None:
        return subprocess.check_output(
            ["git", "-C", str(checkout), "show", f"{REVISION}:{name}"],
        )
    with urlopen(f"{RAW_BASE}/{REVISION}/{name}", timeout=15) as response:
        return response.read()


def prepare_bundle(destination, checkout):
    release = {name: read_release_file(checkout, name) for name in METADATA_FILES}
    if release["release-public-key.txt"].decode("ascii").strip() != PUBLIC_KEY:
        raise ValueError("Unexpected connector release signing key")
    key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(PUBLIC_KEY + "="))
    signature = base64.urlsafe_b64decode(release["RELEASE_MANIFEST.sig"].strip() + b"==")
    key.verify(signature, release["RELEASE_MANIFEST.json"])
    manifest = json.loads(release["RELEASE_MANIFEST.json"])
    if manifest["schema_version"] != 1:
        raise ValueError("Unsupported connector release manifest schema")
    for name in INVITE_FILES:
        digest = hashlib.sha256(read_release_file(checkout, name)).hexdigest()
        if digest != manifest["sha256"].get(name):
            raise ValueError(f"Connector release file does not match signed manifest: {name}")

    destination.mkdir(parents=True, exist_ok=False)
    for name, data in release.items():
        (destination / name).write_bytes(data)
    (destination / "bootstrap-revision.txt").write_text(REVISION + "\n", encoding="ascii")
    print(f"Verified connector release {manifest['release']} at {REVISION}")


if __name__ == "__main__":
    local_checkout = Path(__file__).resolve().parents[1] / "github-release"
    available = subprocess.run(
        ["git", "-C", str(local_checkout), "cat-file", "-e", f"{REVISION}^{{commit}}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0
    prepare_bundle(Path(sys.argv[1]), local_checkout if available else None)
