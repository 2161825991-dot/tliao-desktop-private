#!/usr/bin/env python3
import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path


SKIP_PARTS = {
    ".git",
    ".gradle",
    ".agenthub-chrome-profile",
    ".expo",
    ".venv",
    "Pods",
    "__pycache__",
    "artifacts",
    "backups",
    "build",
    "dist",
    "Encrypted Backups",
    "node_modules",
    "output",
    "target",
    "tmp",
}
SKIP_SUFFIXES = {".db", ".log", ".dmg", ".app", ".png", ".jpg", ".jpeg", ".icns", ".pyc"}
SECRET_PATTERNS = {
    "bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._~-]{20,}", re.I),
    "device token": re.compile(r"\bahd_[A-Za-z0-9_-]{20,}\b"),
    "private key": re.compile(r'"private_key"\s*:\s*"[A-Za-z0-9_-]{20,}"'),
    "PEM private key": re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    ),
}
RELEASE_PRIVATE_IP = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|"
    r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])"
)
ALLOWED_RELEASE_CIDRS = {
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
}


def source_files(root):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        yield path


def scan(root):
    findings = []
    for path in source_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        relative = path.relative_to(root)
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                findings.append(f"{relative}: possible {label}")
        release_text = text
        for cidr in ALLOWED_RELEASE_CIDRS:
            release_text = release_text.replace(cidr, "")
        if "github-release" in relative.parts and RELEASE_PRIVATE_IP.search(release_text):
            findings.append(f"{relative}: private network address in release content")
        if path.suffix == ".py":
            try:
                tree = ast.parse(text, filename=str(relative))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                    findings.append(f"{relative}:{node.lineno}: dynamic {node.func.id}")
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                ):
                    for keyword in node.keywords:
                        if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
                            findings.append(f"{relative}:{node.lineno}: subprocess shell=True")
    return findings


def run(command, cwd):
    result = subprocess.run(command, cwd=cwd)
    if result.returncode:
        raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser(description="Run t聊 local security release checks.")
    parser.add_argument("--root", default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = Path(args.root).resolve()
    findings = scan(root)
    if findings:
        print("\n".join(findings), file=sys.stderr)
        raise SystemExit(1)
    release = root / "github-release"
    public_key = (release / "release-public-key.txt").read_text(encoding="ascii").strip()
    run(
        [
            sys.executable,
            str(release / "verify-release.py"),
            "--public-key",
            public_key,
            "--manifest",
            str(release / "RELEASE_MANIFEST.json"),
            "--signature",
            str(release / "RELEASE_MANIFEST.sig"),
            "--release-dir",
            str(release),
        ],
        root,
    )
    print("t聊 security scan passed.")


if __name__ == "__main__":
    main()
