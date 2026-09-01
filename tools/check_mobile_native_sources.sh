#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MOBILE_DIR="$ROOT_DIR/mobile"

cd "$MOBILE_DIR"

xcrun swiftc -parse native/TliaoSecureCore.swift native/TliaoEncryptedCache.swift

node <<'NODE'
const {
  getMirrorStateObject,
} = require("expo-modules-autolinking/build/inlineModules/inlineModules");

getMirrorStateObject({
  watchedDirectories: ["native"],
  appRoot: process.cwd(),
}).then((result) => {
  if (!result.swiftModuleClassNames.includes("TliaoSecureCore")) {
    throw new Error("iOS TliaoSecureCore inline module was not discovered");
  }
  if (!result.kotlinClasses.includes("com.tliao.mobile.TliaoSecureCore")) {
    throw new Error("Android TliaoSecureCore inline module was not discovered");
  }
  if (!result.swiftModuleClassNames.includes("TliaoEncryptedCache")) {
    throw new Error("iOS TliaoEncryptedCache inline module was not discovered");
  }
  if (!result.kotlinClasses.includes("com.tliao.mobile.TliaoEncryptedCache")) {
    throw new Error("Android TliaoEncryptedCache inline module was not discovered");
  }
});
NODE

EXPO_NO_TELEMETRY=1 npx expo prebuild --platform android --no-install >/dev/null
grep -Fq "com.goterl:lazysodium-android:5.2.0@aar" android/app/build.gradle
grep -Fq "net.java.dev.jna:jna:5.19.1@aar" android/app/build.gradle
grep -Fq "net.zetetic:sqlcipher-android:4.17.0@aar" android/app/build.gradle
grep -Fq "androidx.sqlite:sqlite:2.6.2" android/app/build.gradle
grep -Fq "tliao-inline-module-native-dependencies" android/build.gradle
grep -Fq "if (subproject.name == 'expo')" android/build.gradle
grep -Fq "com.goterl:lazysodium-android:5.2.0@aar" android/build.gradle
grep -Fq "net.zetetic:sqlcipher-android:4.17.0@aar" android/build.gradle
grep -Fq 'android:allowBackup="false"' android/app/src/main/AndroidManifest.xml
for permission in \
  android.permission.RECORD_AUDIO \
  android.permission.SYSTEM_ALERT_WINDOW \
  android.permission.READ_EXTERNAL_STORAGE \
  android.permission.WRITE_EXTERNAL_STORAGE; do
  if ! grep -F "android:name=\"$permission\"" android/app/src/main/AndroidManifest.xml |
    grep -Fq 'tools:node="remove"'; then
    echo "Android permission is not blocked: $permission" >&2
    exit 1
  fi
done
grep -Fq "tliao-jna-android-r8" android/app/proguard-rules.pro
grep -Fq -- "-keep class com.sun.jna.** { *; }" android/app/proguard-rules.pro
grep -Fq -- "-keep class com.goterl.lazysodium.** { *; }" android/app/proguard-rules.pro
grep -Fq -- "-keepclasseswithmembernames class *" android/app/proguard-rules.pro
grep -Fq -- "-dontwarn java.awt.Component" android/app/proguard-rules.pro

EXPO_NO_TELEMETRY=1 npx expo prebuild --platform ios --no-install >/dev/null
grep -Fq "https://github.com/jedisct1/swift-sodium.git" ios/t.xcodeproj/project.pbxproj
grep -Fq "version = 0.11.0" ios/t.xcodeproj/project.pbxproj
grep -Fq "productName = Clibsodium" ios/t.xcodeproj/project.pbxproj
grep -Fq "https://github.com/sqlcipher/SQLCipher.swift.git" ios/t.xcodeproj/project.pbxproj
grep -Fq "version = 4.17.0" ios/t.xcodeproj/project.pbxproj
grep -Fq "productName = SQLCipher" ios/t.xcodeproj/project.pbxproj
grep -Fq "SQLITE_HAS_CODEC=1" ios/t.xcodeproj/project.pbxproj
grep -Fq -- "-DSQLITE_HAS_CODEC" ios/t.xcodeproj/project.pbxproj

if rg -n "Math\.random|AsyncStorage|privateKey" native plugins; then
  echo "Forbidden mobile security implementation pattern detected" >&2
  exit 1
fi

echo "Mobile native security sources and pinned dependencies are configured."
