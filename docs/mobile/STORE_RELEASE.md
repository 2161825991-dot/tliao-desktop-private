# t聊 Mobile Store Release Checklist

## External prerequisites

- company-owned domain and mainland hosting/filing prerequisites;
- Apple Developer and App Store Connect access;
- Android developer accounts for Huawei, Xiaomi, OPPO, vivo, and 应用宝;
- APNs signing key and Android push-provider application credentials;
- reviewed privacy policy, user agreement, account deletion policy, and
  third-party SDK inventory;
- verified email sending domain and approved verification-code template.

No source code, app-store submission, paid cloud resource, credential, or
production deployment is created until its owner explicitly provides and
authorizes the corresponding account.

## Build gates

- lockfile clean install, typecheck, lint, unit and integration tests pass;
- native iOS and Android release builds pass on clean workers;
- no development menu, local development URL, source map, `.env`, private key,
  token, message, QR payload, or test account in the package;
- Android Hermes, R8, resource shrink, release signing, and exported-component
  checks pass;
- iOS release optimization, stripped symbols, privacy manifest, entitlements,
  ATS, and archive validation pass;
- symbols and source maps are uploaded only to the private diagnostics store;
- SBOM, dependency-license report, vulnerability scan, and artifact hashes are
  retained with the release.

## Functional acceptance

- email login, refresh rotation, logout, and in-app account deletion;
- QR expires, cannot be reused, and requires matching-code confirmation;
- mobile outside the LAN can chat with a real desktop Agent;
- Hub/mobile/Relay disconnect and reconnect without loss or duplication;
- 50 retries of one send create one Hub message and one event;
- seven-day encrypted queue exposes waiting/delivered/expired states;
- device revocation blocks subsequent sync and commands;
- notifications contain no message or Agent content;
- 10,000-message pagination remains responsive.

## Device matrix

- current and previous major iOS on at least two iPhone screen classes;
- Android API levels selected by the current store requirements;
- Huawei, Xiaomi, OPPO, and vivo physical devices;
- Wi-Fi, mobile data, airplane-mode recovery, background restriction, battery
  saver, notification denial, clock skew, and low-storage scenarios.

## Store material

- Chinese app name, subtitle, description, keywords, category, support URL, and
  privacy URL;
- screenshots for every required iPhone and Android form factor;
- review account and a review pairing path that does not require private
  production hardware;
- explanation that cloud Relay stores ciphertext only;
- account deletion instructions;
- third-party SDK disclosures for email, diagnostics, and Android push;
- release notes, support contact, age rating, and data-collection declarations.

## Release progression

1. Internal developer build.
2. TestFlight and signed Android internal distribution.
3. Closed 100-user beta with staged server allowlist.
4. App Store China review and Android store reviews.
5. Staged production rollout: 10%, 30%, 100%, with a minimum 24-hour observation
   between stages.
