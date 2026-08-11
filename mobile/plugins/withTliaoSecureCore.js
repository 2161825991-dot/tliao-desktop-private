const {
  AndroidConfig,
  createRunOncePlugin,
  withAppBuildGradle,
  withAndroidManifest,
  withXcodeProject,
} = require("expo/config-plugins");

const PLUGIN_NAME = "with-tliao-secure-core";
const PLUGIN_VERSION = "1.0.0";

const SODIUM_PACKAGE_ID = "544C49414F53504D30303031";
const SODIUM_PRODUCT_ID = "544C49414F53504D30303032";
const SODIUM_BUILD_FILE_ID = "544C49414F53504D30303033";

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
    return projectConfig;
  });
}

function withAndroidSodium(config) {
  const withDependencies = withAppBuildGradle(config, (gradleConfig) => {
    if (gradleConfig.modResults.language !== "groovy") {
      throw new Error("TliaoSecureCore 当前只支持 Groovy Android 构建文件");
    }
    const marker = "// tliao-secure-core-libsodium";
    if (gradleConfig.modResults.contents.includes(marker)) return gradleConfig;
    gradleConfig.modResults.contents =
      AndroidConfig.CodeMod.appendContentsInsideDeclarationBlock(
      gradleConfig.modResults.contents,
      "dependencies",
      `\n    ${marker}\n    implementation 'com.goterl:lazysodium-android:5.2.0@aar'\n    implementation 'net.java.dev.jna:jna:5.19.1@aar'\n`,
    );
    return gradleConfig;
  });
  return withAndroidManifest(withDependencies, (manifestConfig) => {
    const application =
      manifestConfig.modResults.manifest.application?.[0]?.$;
    if (!application) throw new Error("无法找到 Android application 清单");
    application["android:allowBackup"] = "false";
    return manifestConfig;
  });
}

function withTliaoSecureCore(config) {
  return withAndroidSodium(withSwiftSodium(config));
}

module.exports = createRunOncePlugin(
  withTliaoSecureCore,
  PLUGIN_NAME,
  PLUGIN_VERSION,
);
