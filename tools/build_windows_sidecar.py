"""Build a native x64 sidecar from locked dependencies and verify its contents."""
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise SystemExit("Native Windows x64 is required")
    with TemporaryDirectory(prefix="tliao-connector-") as stage:
        metadata = Path(stage) / "metadata"
        subprocess.run(
            [sys.executable, str(ROOT / "tools/prepare_connector_bundle.py"), str(metadata)],
            cwd=ROOT, check=True,
        )
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
            "--name", "AgentHubServer", "--noupx", "--optimize", "2",
            "--specpath", "build/windows/spec", "--workpath", "build/windows/work",
            "--distpath", "build/windows/dist",
            "--add-data", f"{metadata}:github-release",
            "--collect-submodules", "uvicorn", "--collect-submodules", "nacl",
            "--collect-submodules", "websockets", "server.py",
        ], cwd=ROOT, check=True)
    output = ROOT / "build/windows/dist/AgentHubServer"
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(output / "AgentHubServer.exe"))
    forbidden = {".py", ".pyw", ".ts", ".tsx", ".jsx", ".map", ".db", ".sqlite"}
    for path in output.rglob("*"):
        if path.is_file() and path.suffix.lower() in forbidden:
            raise RuntimeError(f"Forbidden runtime file: {path.relative_to(output)}")
    for name in archive.toc:
        if Path(name).suffix.lower() in forbidden:
            raise RuntimeError(f"Forbidden archive file: {name}")
    with TemporaryDirectory(prefix="tliao-version-check-") as folder:
        smoke = Path(folder)
        env = {
            **os.environ,
            "AGENT_HUB_DB_PATH": str(smoke / "hub.db"),
            "AGENT_HUB_TOKEN_PATH": str(smoke / "admin.token"),
            "AGENT_HUB_DEVICE_SECRET_PATH": str(smoke / "device.secret"),
            "AGENT_HUB_BACKUP_SECRET_PATH": str(smoke / "backup.secret"),
            "AGENT_HUB_BACKUP_DIR": str(smoke / "backups"),
            "AGENT_HUB_RELAY_ENABLED": "0",
            # Exercise a redirected Western-code-page parent environment.
            "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "cp1252",
        }
        version = subprocess.run(
            [str(output / "AgentHubServer.exe"), "--version"], cwd=smoke,
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        if version.returncode or version.stdout.strip() != "t聊 2.0.0":
            raise RuntimeError(f"Packaged sidecar version probe failed:\n{version.stderr}")
    print(f"Windows sidecar built; {len(archive.toc)} archive entries checked")


if __name__ == "__main__":
    main()
