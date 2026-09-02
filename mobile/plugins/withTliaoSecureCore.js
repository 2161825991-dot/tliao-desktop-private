const {
  AndroidConfig,
  createRunOncePlugin,
  withAppBuildGradle,
  withAndroidManifest,
  withDangerousMod,
  withProjectBuildGradle,
  withXcodeProject,
} = require("expo/config-plugins");
const fs = require("fs");
const path = require("path");

const PLUGIN_NAME = "with-tliao-secure-core";
const PLUGIN_VERSION = "1.4.0";

const SODIUM_PACKAGE_ID = "544C49414F53504D30303031";
const SODIUM_PRODUCT_ID = "544C49414F53504D30303032";
const SODIUM_BUILD_FILE_ID = "544C49414F53504D30303033";
const SQLCIPHER_PACKAGE_ID = "544C49414F53514C30303031";
const SQLCIPHER_PRODUCT_ID = "544C49414F53514C30303032";
const SQLCIPHER_BUILD_FILE_ID = "544C49414F53514C30303033";

function findSectionItem(section, predicate) {
  return Object.entries(section || {}).find(
    ([key, value]) => !key.endsWith("_comment") && predicate(value),
  );
}

function appendUniqueReference(list, value, comment) {
  const current = Array.isArray(list) ? list : [];
  if (!current.some((item) => item && item.value === value)) {
    current.push({ value, comment });
  }
  return current;
}

function appendBuildSetting(settings, key, value) {
  const current = settings[key];
  const values = Array.isArray(current)
    ? current
    : current === undefined
      ? []
      : [current];
  if (!values.includes(value)) values.push(value);
  settings[key] = values;
}

function withSwiftSodium(config) {
  return withXcodeProject(config, (projectConfig) => {
    const project = projectConfig.modResults;
    const objects = project.hash.project.objects;
    const packageSection =
      objects.XCRemoteSwiftPackageReference ||
      (objects.XCRemoteSwiftPackageReference = {});
    const productSection =
      objects.XCSwiftPackageProductDependency ||
      (objects.XCSwiftPackageProductDependency = {});
    const buildFileSection = objects.PBXBuildFile;

    const existingPackage = findSectionItem(
      packageSection,
      (item) =>
        String(item?.repositoryURL || "").includes("jedisct1/swift-sodium"),
    );
    const packageId = existingPackage?.[0] || SODIUM_PACKAGE_ID;
    if (!existingPackage) {
      packageSection[packageId] = {
        isa: "XCRemoteSwiftPackageReference",
        repositoryURL: '"https://github.com/jedisct1/swift-sodium.git"',
        requirement: {
          kind: "exactVersion",
          version: "0.11.0",
        },
      };
      packageSection[`${packageId}_comment`] =
        'XCRemoteSwiftPackageReference "swift-sodium"';
    }

    const existingProduct = findSectionItem(
      productSection,
      (item) => item?.productName === "Clibsodium",
    );
    const productId = existingProduct?.[0] || SODIUM_PRODUCT_ID;
    if (!existingProduct) {
      productSection[productId] = {
        isa: "XCSwiftPackageProductDependency",
        package: packageId,
        package_comment: 'XCRemoteSwiftPackageReference "swift-sodium"',
        productName: "Clibsodium",
      };
      productSection[`${productId}_comment`] = "Clibsodium";
    }

    const existingBuildFile = findSectionItem(
      buildFileSection,
      (item) => item?.productRef === productId,
    );
    const buildFileId = existingBuildFile?.[0] || SODIUM_BUILD_FILE_ID;
    if (!existingBuildFile) {
      buildFileSection[buildFileId] = {
        isa: "PBXBuildFile",
        productRef: productId,
        productRef_comment: "Clibsodium",
      };
      buildFileSection[`${buildFileId}_comment`] =
        "Clibsodium in Frameworks";
    }

    const root = project.getFirstProject().firstProject;
    root.packageReferences = appendUniqueReference(
      root.packageReferences,
      packageId,
      'XCRemoteSwiftPackageReference "swift-sodium"',
    );

    const target = project.getFirstTarget().firstTarget;
    target.packageProductDependencies = appendUniqueReference(
      target.packageProductDependencies,
      productId,
      "Clibsodium",
    );

    const frameworkSection = objects.PBXFrameworksBuildPhase || {};
    const frameworkEntry = findSectionItem(frameworkSection, () => true);
    if (!frameworkEntry) {
      throw new Error("无法找到 iOS Frameworks 构建阶段");
    }
    frameworkEntry[1].files = appendUniqueReference(
      frameworkEntry[1].files,
      buildFileId,
      "Clibsodium in Frameworks",
    );

    const existingSqlCipherPackage = findSectionItem(
      packageSection,
      (item) =>
        String(item?.repositoryURL || "").includes("sqlcipher/SQLCipher.swift"),
    );
    const sqlCipherPackageId =
      existingSqlCipherPackage?.[0] || SQLCIPHER_PACKAGE_ID;
    if (!existingSqlCipherPackage) {
      packageSection[sqlCipherPackageId] = {
        isa: "XCRemoteSwiftPackageReference",
        repositoryURL: '"https://github.com/sqlcipher/SQLCipher.swift.git"',
        requirement: { kind: "exactVersion", version: "4.17.0" },
      };
      packageSection[`${sqlCipherPackageId}_comment`] =
        'XCRemoteSwiftPackageReference "SQLCipher.swift"';
    }
    const existingSqlCipherProduct = findSectionItem(
      productSection,
      (item) => item?.productName === "SQLCipher",
    );
    const sqlCipherProductId =
      existingSqlCipherProduct?.[0] || SQLCIPHER_PRODUCT_ID;
    if (!existingSqlCipherProduct) {
      productSection[sqlCipherProductId] = {
        isa: "XCSwiftPackageProductDependency",
        package: sqlCipherPackageId,
        package_comment: 'XCRemoteSwiftPackageReference "SQLCipher.swift"',
        productName: "SQLCipher",
      };
      productSection[`${sqlCipherProductId}_comment`] = "SQLCipher";
    }
    const existingSqlCipherBuildFile = findSectionItem(
      buildFileSection,
      (item) => item?.productRef === sqlCipherProductId,
    );
    const sqlCipherBuildFileId =
      existingSqlCipherBuildFile?.[0] || SQLCIPHER_BUILD_FILE_ID;
    if (!existingSqlCipherBuildFile) {
      buildFileSection[sqlCipherBuildFileId] = {
        isa: "PBXBuildFile",
        productRef: sqlCipherProductId,
        productRef_comment: "SQLCipher",
      };
      buildFileSection[`${sqlCipherBuildFileId}_comment`] =
        "SQLCipher in Frameworks";
    }
    root.packageReferences = appendUniqueReference(
      root.packageReferences,
      sqlCipherPackageId,
      'XCRemoteSwiftPackageReference "SQLCipher.swift"',
    );
    target.packageProductDependencies = appendUniqueReference(
      target.packageProductDependencies,
      sqlCipherProductId,
      "SQLCipher",
    );
    frameworkEntry[1].files = appendUniqueReference(
      frameworkEntry[1].files,
      sqlCipherBuildFileId,
      "SQLCipher in Frameworks",
    );
    for (const [key, item] of Object.entries(
      objects.XCBuildConfiguration || {},
    )) {
      if (key.endsWith("_comment") || !item?.buildSettings) continue;
      appendBuildSetting(
        item.buildSettings,
        "GCC_PREPROCESSOR_DEFINITIONS",
        "SQLITE_HAS_CODEC=1",
      );
      appendBuildSetting(
        item.buildSettings,
        "OTHER_CFLAGS",
        "-DSQLITE_HAS_CODEC",
      );
    }
    return projectConfig;
  });
}

function withAndroidSodium(config) {
  const withAppDependencies = withAppBuildGradle(config, (gradleConfig) => {
    if (gradleConfig.modResults.language !== "groovy") {
      throw new Error("TliaoSecureCore 当前只支持 Groovy Android 构建文件");
    }
    const sodiumMarker = "// tliao-secure-core-libsodium";
    const cacheMarker = "// tliao-encrypted-cache-sqlcipher";
    let contents = gradleConfig.modResults.contents;
    if (!contents.includes(sodiumMarker)) {
      contents = AndroidConfig.CodeMod.appendContentsInsideDeclarationBlock(
        contents,
        "dependencies",
        `\n    ${sodiumMarker}\n    implementation 'com.goterl:lazysodium-android:5.2.0@aar'\n    implementation 'net.java.dev.jna:jna:5.19.1@aar'\n`,
      );
    }
    if (!contents.includes(cacheMarker)) {
      contents = AndroidConfig.CodeMod.appendContentsInsideDeclarationBlock(
        contents,
        "dependencies",
        `\n    ${cacheMarker}\n    implementation 'net.zetetic:sqlcipher-android:4.17.0@aar'\n    implementation 'androidx.sqlite:sqlite:2.6.2'\n`,
      );
    }
    gradleConfig.modResults.contents = contents;
    return gradleConfig;
  });
  const withInlineModuleDependencies = withProjectBuildGradle(
    withAppDependencies,
    (gradleConfig) => {
      if (gradleConfig.modResults.language !== "groovy") {
        throw new Error("TliaoSecureCore 当前只支持 Groovy Android 构建文件");
      }
      const marker = "// tliao-inline-module-native-dependencies";
      if (!gradleConfig.modResults.contents.includes(marker)) {
        gradleConfig.modResults.contents += `

${marker}
subprojects { subproject ->
  if (subproject.name == 'expo') {
    subproject.plugins.withId('com.android.library') {
      subproject.dependencies {
        implementation 'com.goterl:lazysodium-android:5.2.0@aar'
        implementation 'net.java.dev.jna:jna:5.19.1@aar'
        implementation 'net.zetetic:sqlcipher-android:4.17.0@aar'
        implementation 'androidx.sqlite:sqlite:2.6.2'
      }
    }
  }
}
`;
      }
      return gradleConfig;
    },
  );
  const withSecureManifest = withAndroidManifest(
    withInlineModuleDependencies,
    (manifestConfig) => {
    const manifest = manifestConfig.modResults.manifest;
    const application =
      manifestConfig.modResults.manifest.application?.[0]?.$;
    if (!application) throw new Error("无法找到 Android application 清单");
    application["android:allowBackup"] = "false";
    manifest["uses-permission"] = manifest["uses-permission"] || [];
    if (!manifest["uses-permission"].some(
      (item) => item?.$?.["android:name"] === "android.permission.REQUEST_INSTALL_PACKAGES",
    )) {
      manifest["uses-permission"].push({
        $: { "android:name": "android.permission.REQUEST_INSTALL_PACKAGES" },
      });
    }
    const appNode = manifestConfig.modResults.manifest.application[0];
    appNode.provider = appNode.provider || [];
    if (!appNode.provider.some(
      (item) => item?.$?.["android:authorities"] === "${applicationId}.updates",
    )) {
      appNode.provider.push({
        $: {
          "android:name": "androidx.core.content.FileProvider",
          "android:authorities": "${applicationId}.updates",
          "android:exported": "false",
          "android:grantUriPermissions": "true",
        },
        "meta-data": [{
          $: {
            "android:name": "android.support.FILE_PROVIDER_PATHS",
            "android:resource": "@xml/tliao_update_paths",
          },
        }],
      });
    }
    return manifestConfig;
    },
  );
  return withDangerousMod(withSecureManifest, [
    "android",
    async (modConfig) => {
      const proguardPath = path.join(
        modConfig.modRequest.platformProjectRoot,
        "app",
        "proguard-rules.pro",
      );
      const xmlDir = path.join(
        modConfig.modRequest.platformProjectRoot,
        "app",
        "src",
        "main",
        "res",
        "xml",
      );
      await fs.promises.mkdir(xmlDir, { recursive: true });
      await fs.promises.writeFile(
        path.join(xmlDir, "tliao_update_paths.xml"),
        '<?xml version="1.0" encoding="utf-8"?>\n<paths xmlns:android="http://schemas.android.com/apk/res/android">\n  <cache-path name="verified_updates" path="verified-updates/" />\n</paths>\n',
        "utf8",
      );
      const marker = "# tliao-jna-android-r8";
      const originalContents = await fs.promises.readFile(proguardPath, "utf8");
      let contents = originalContents;
      const rules = `

${marker}
# JNA's native dispatcher resolves Pointer.peer and other members by their
# original Java names. Renaming them makes the release APK compile and sign,
# but the first native call fails with UnsatisfiedLinkError on a real device.
-keep class com.sun.jna.** { *; }
-keep class com.goterl.lazysodium.** { *; }
-keepclasseswithmembernames class * {
    native <methods>;
}
# JNA exposes an optional desktop-only window helper. Android has no java.awt.
-dontwarn java.awt.**
`;
      if (!contents.includes(marker)) {
        contents += rules;
      } else if (!contents.includes("-keep class com.sun.jna.** { *; }")) {
        const markerIndex = contents.indexOf(marker);
        const blockEnd = contents.indexOf("\n\n", markerIndex);
        contents =
          contents.slice(0, markerIndex) +
          rules.trimStart() +
          (blockEnd === -1 ? "\n" : contents.slice(blockEnd));
      }
      if (contents !== originalContents) {
        await fs.promises.writeFile(proguardPath, contents, "utf8");
      }
      return modConfig;
    },
  ]);
}

function withTliaoSecureCore(config) {
  return withAndroidSodium(withSwiftSodium(config));
}

module.exports = createRunOncePlugin(
  withTliaoSecureCore,
  PLUGIN_NAME,
  PLUGIN_VERSION,
);
