"""Build a native x64 sidecar from locked dependencies and verify its contents."""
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
    print(f"Windows sidecar built; {len(archive.toc)} archive entries checked")


if __name__ == "__main__":
    main()
