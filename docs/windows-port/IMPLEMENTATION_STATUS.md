# Windows x64 acceptance status — 2026-12-05

Branch: `windows/x64-shell`. Candidate shell version: `0.1.5`. No Windows download has passed the release gate.

Current single-host setup and native acceptance criteria are in [Windows 单机配置与验收](WINDOWS_LOCAL_SETUP.md). The notes below retain the Windows port history.

## Implemented in this branch

- Current-user Windows Credential Manager storage with separate production and QA targets.
- Random, local-only Named Pipe with a private DACL and a single server instance.
- Both endpoints verify the OS-reported peer PID; the supervisor verifies nonce, version, port and HMAC.
- Job Object ownership of the Hub process tree and kill-on-close cleanup.
- A parent-owned stdin shutdown channel allows Uvicorn to finish requests and close normally.
- Current-user data ACLs and atomic replacement of desktop settings on Windows.
- Native Python 3.12 x64 PyInstaller directory build with hashed dependency locks.
- The bundle contains signed connector metadata and pinned download URLs; connector source is excluded.
- Every runtime file is hashed and checked on shell initialization.
- Current-user NSIS installation with Chinese/English setup and WebView2 bootstrapper.
- Windows-only tests cover native authentication, rejection of wrong PID/nonce/HMAC, restart and shutdown.
- Isolated runner installation checks cover a Chinese path, runtime hashes, data ACLs, launch, forced shell exit, restart, uninstall and data retention.

## Verified locally on macOS

- 2026-12-05: 79 Hub/protocol tests ran on macOS (75 passed, 4 skipped); frontend 10/10 passed and the production frontend build succeeded.
- Frontend: 10 tests pass; TypeScript and production build pass.
- Rust: 8 tests pass, including malformed proof encoding rejection.
- Connector release signature and all release hashes verified for commit `d843ea8e50242af4c3e22f482f202a7564128d91`.
- The single-host round-trip regression uses the desktop session and CSRF headers, a Windows local-only invite, and a signed Agent fixture over HTTP. It verifies delivery, ACK, and reply readback without invoking a real Agent CLI or Windows UI.

Rust tests on a Mac without a packaged macOS runtime use:

```sh
TAURI_CONFIG='{"bundle":{"resources":[]}}' cargo test --manifest-path desktop/src-tauri/Cargo.toml --features qa
```

This is a test configuration only. Windows CI must build the real runtime before running native tests.

## Native build

Use native Windows x64 with Python 3.12, Node 22, Rust MSVC and Visual Studio C++ tools.
Check out the public connector repository into `github-release` at the pinned commit above.

```powershell
cd desktop
npm ci
cd ..
./desktop/scripts/build-windows-sidecar.ps1
cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml --features qa -- --test-threads=1
cd desktop
npm run desktop:build:windows
```

The Windows source branch includes the manual native build. The proposed Actions workflow stores the installer, SHA256SUMS and build manifest as a temporary artifact, not a Release. It requires workflow-write access to upload.

## Unverified / blocked

- First Windows CI run is blocked by the GitHub CLI token lacking `workflow` scope.
- No successful Windows installer has been produced yet.
- Windows 10/11 physical-device installation, SmartScreen behavior, tray interaction, sleep/wake, real Agent and Android-to-Windows round trips remain unverified.
- No Authenticode certificate is configured. Deliverables must be labeled unsigned internal test packages.
- Long-duration stability, upgrade from a future Windows version, rollback and a formal update channel remain out of scope for this first build.

An Actions run on Windows Server 2022 provides build and automated lifecycle evidence, not a substitute for Windows 10/11 user acceptance.
