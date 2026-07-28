import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import {
  mkdir,
  readFile,
  readdir,
  stat,
  writeFile,
} from "node:fs/promises";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const desktopDir = resolve(scriptDir, "..");
const packageInfo = JSON.parse(
  await readFile(join(desktopDir, "package.json"), "utf8"),
);
const appPath = join(
  desktopDir,
  "src-tauri",
  "target",
  "release",
  "bundle",
  "macos",
  "t聊.app",
);
const dmgPath = join(
  desktopDir,
  "src-tauri",
  "target",
  "release",
  "bundle",
  "dmg",
  `t聊_${packageInfo.version}_aarch64.dmg`,
);

async function walk(path) {
  const output = [];
  for (const entry of await readdir(path, { withFileTypes: true })) {
    const child = join(path, entry.name);
    if (entry.isDirectory()) output.push(...(await walk(child)));
    else if (entry.isFile()) output.push(child);
  }
  return output;
}

const files = await walk(appPath);
const forbiddenExtensions = new Set([".ts", ".tsx", ".py", ".map", ".db", ".sqlite"]);
const forbiddenNames = [
  ".agent_hub_token",
  ".agent_hub_device_secret",
  ".agent_hub_backup_secret",
  "id_rsa",
  "id_ed25519",
];
const violations = files
  .filter(
    (path) =>
      forbiddenExtensions.has(extname(path).toLowerCase()) ||
      forbiddenNames.some((name) => path.endsWith(name)),
  )
  .map((path) => path.slice(appPath.length + 1));
if (violations.length) {
  throw new Error(`App 含禁止发布的文件：${violations.join(", ")}`);
}

const runtimeDir = join(
  appPath,
  "Contents",
  "Resources",
  "resources",
  "runtime",
);
const manifest = JSON.parse(
  await readFile(join(runtimeDir, "runtime-manifest.json"), "utf8"),
);
for (const name of ["AgentHubServer", "AgentHubSecretStore"]) {
  const content = await readFile(join(runtimeDir, name));
  const sha256 = createHash("sha256").update(content).digest("hex");
  if (
    sha256 !== manifest.files[name]?.sha256 ||
    content.length !== manifest.files[name]?.size
  ) {
    throw new Error(`${name} 与运行时清单不一致`);
  }
}

const frontendFiles = files.filter((path) =>
  /Contents\/Resources\/.*\.(?:html|js|css)$/.test(path),
);
for (const path of frontendFiles) {
  const content = await readFile(path, "utf8");
  if (
    content.includes("localhost:1420") ||
    content.includes("/Users/mhc/Documents/Codex") ||
    content.includes("CARGO_MANIFEST_DIR") ||
    content.includes("runtime-venv")
  ) {
    throw new Error(`前端产物含开发地址或源码路径：${path}`);
  }
}

execFileSync("/usr/bin/codesign", [
  "--verify",
  "--deep",
  "--strict",
  appPath,
]);
execFileSync("/usr/bin/hdiutil", ["verify", dmgPath], { stdio: "ignore" });

const dmg = await readFile(dmgPath);
const report = {
  verifiedAt: new Date().toISOString(),
  shellVersion: packageInfo.version,
  hubVersion: manifest.hubVersion,
  platform: manifest.platform,
  arch: manifest.arch,
  appFiles: files.length,
  forbiddenFiles: violations,
  runtimeHashesVerified: true,
  codeSignatureVerified: true,
  dmgVerified: true,
  dmgSha256: createHash("sha256").update(dmg).digest("hex"),
  notarized: false,
  note: "当前为固定身份的内部 ad-hoc 签名包；未提供 Developer ID，因此未公证。",
};
const reportDir = join(desktopDir, "reports");
await mkdir(reportDir, { recursive: true });
await writeFile(
  join(reportDir, "package-verification.json"),
  `${JSON.stringify(report, null, 2)}\n`,
);
console.log(
  `macOS package verified: ${files.length} files, DMG ${report.dmgSha256.slice(0, 12)}…`,
);
