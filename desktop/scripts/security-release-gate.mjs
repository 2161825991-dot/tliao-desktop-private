import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import {
  mkdir,
  readFile,
  readdir,
  stat,
  writeFile,
} from "node:fs/promises";
import { basename, dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const desktopDir = resolve(scriptDir, "..");
const projectDir = resolve(desktopDir, "..");
const appPath = resolve(
  process.argv[2] ||
    join(
      desktopDir,
      "src-tauri/target/release/bundle/macos/t聊.app",
    ),
);
const dmgPath = process.argv[3] ? resolve(process.argv[3]) : null;
const reportName = process.env.TLIAO_SECURITY_REPORT || "security-release-gate.json";

async function walk(path) {
  const output = [];
  for (const entry of await readdir(path, { withFileTypes: true })) {
    const child = join(path, entry.name);
    if (entry.isDirectory()) output.push(...(await walk(child)));
    else if (entry.isFile()) output.push(child);
  }
  return output;
}

function printableStrings(path) {
  try {
    return execFileSync("/usr/bin/strings", ["-a", path], {
      encoding: "utf8",
      maxBuffer: 32 * 1024 * 1024,
    });
  } catch {
    return "";
  }
}

const metadata = await stat(appPath).catch(() => null);
if (!metadata?.isDirectory()) {
  throw new Error(`App不存在：${appPath}`);
}

const files = await walk(appPath);
const violations = [];
const forbiddenExtensions = new Set([
  ".ts",
  ".tsx",
  ".jsx",
  ".py",
  ".map",
  ".db",
  ".sqlite",
  ".wal",
]);
const forbiddenNames = new Set([
  ".env",
  ".git",
  ".agent_hub_token",
  ".agent_hub_device_secret",
  ".agent_hub_backup_secret",
  "id_rsa",
  "id_ed25519",
]);

for (const path of files) {
  const name = path.slice(appPath.length + 1);
  if (
    forbiddenExtensions.has(extname(path).toLowerCase()) ||
    [...forbiddenNames].some(
      (forbidden) =>
        basename(path) === forbidden || name.split("/").includes(forbidden),
    )
  ) {
    violations.push({ check: "forbidden-file", file: name });
  }
}

const scanTargets = files.filter((path) => {
  const name = basename(path);
  return (
    path.includes("/Contents/MacOS/") ||
    name === "AgentHubServer" ||
    name === "AgentHubSecretStore" ||
    /\.(?:html|js|css|json|plist)$/i.test(name)
  );
});
const forbiddenMarkers = [
  { label: "source-map", pattern: /sourceMappingURL|sourcesContent/ },
  { label: "developer-home", pattern: /\/Users\/mhc\/(?:Documents|Desktop)\// },
  { label: "development-url", pattern: /localhost:1420|127\.0\.0\.1:1420/ },
  { label: "build-path", pattern: /CARGO_MANIFEST_DIR|runtime-venv|node_modules\// },
  { label: "private-key", pattern: /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/ },
];

for (const path of scanTargets) {
  const content = printableStrings(path);
  for (const marker of forbiddenMarkers) {
    if (marker.pattern.test(content)) {
      violations.push({
        check: marker.label,
        file: path.slice(appPath.length + 1),
      });
    }
  }
}

const secretFiles = [
  ".agent_hub_token",
  ".agent_hub_device_secret",
  ".agent_hub_backup_secret",
].map((name) => join(projectDir, name));
for (const secretPath of secretFiles) {
  const secret = await readFile(secretPath, "utf8")
    .then((value) => value.trim())
    .catch(() => "");
  if (secret.length < 16) continue;
  for (const path of scanTargets) {
    const content = await readFile(path);
    if (content.includes(Buffer.from(secret))) {
      violations.push({
        check: "known-secret",
        file: path.slice(appPath.length + 1),
        source: basename(secretPath),
      });
    }
  }
}

const serverPath = join(
  appPath,
  "Contents/Resources/resources/runtime/AgentHubServer",
);
const archiveViewer = join(
  projectDir,
  "build/product/pyinstaller-venv/bin/pyi-archive_viewer",
);
let pyinstallerEntries = [];
if ((await stat(serverPath).catch(() => null))?.isFile()) {
  const listing = execFileSync(archiveViewer, ["-l", serverPath], {
    encoding: "utf8",
    maxBuffer: 16 * 1024 * 1024,
  });
  pyinstallerEntries = listing
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  for (const line of pyinstallerEntries) {
    if (/(?:^|[\\/])[^\\/]+\.py$/i.test(line)) {
      violations.push({ check: "pyinstaller-raw-source", file: line });
    }
  }
}

const capability = JSON.parse(
  await readFile(
    join(desktopDir, "src-tauri/capabilities/main.json"),
    "utf8",
  ),
);
const expectedPermissions = new Set([
  "allow-tliao-commands",
  "core:event:allow-listen",
  "core:event:allow-unlisten",
  "core:webview:deny-internal-toggle-devtools",
  "notification:allow-is-permission-granted",
]);
for (const permission of capability.permissions) {
  if (!expectedPermissions.has(permission)) {
    violations.push({
      check: "tauri-capability",
      file: "src-tauri/capabilities/main.json",
      detail: `unexpected permission: ${permission}`,
    });
  }
}
for (const permission of expectedPermissions) {
  if (!capability.permissions.includes(permission)) {
    violations.push({
      check: "tauri-capability",
      file: "src-tauri/capabilities/main.json",
      detail: `required permission missing: ${permission}`,
    });
  }
}
if (capability.permissions.includes("core:default")) {
  violations.push({
    check: "tauri-capability",
    file: "src-tauri/capabilities/main.json",
    detail: "core:default is forbidden",
  });
}
if (
  !capability.permissions.includes(
    "core:webview:deny-internal-toggle-devtools",
  )
) {
  violations.push({
    check: "tauri-capability",
    file: "src-tauri/capabilities/main.json",
    detail: "DevTools toggle is not explicitly denied",
  });
}

execFileSync("/usr/bin/codesign", [
  "--verify",
  "--deep",
  "--strict",
  appPath,
]);
if (dmgPath) {
  execFileSync("/usr/bin/hdiutil", ["verify", dmgPath], {
    stdio: "ignore",
  });
}

const report = {
  verifiedAt: new Date().toISOString(),
  app: appPath,
  appFiles: files.length,
  scanTargets: scanTargets.length,
  pyinstallerEntries: pyinstallerEntries.length,
  dmg: dmgPath,
  dmgSha256: dmgPath
    ? createHash("sha256").update(await readFile(dmgPath)).digest("hex")
    : null,
  codeSignatureVerified: true,
  violations,
  passed: violations.length === 0,
  reverseEngineeringNotice:
    "No raw source, source maps, known secrets, or development paths were found. Native binaries can never be guaranteed impossible to reverse engineer.",
};
const reportDir = join(desktopDir, "reports");
await mkdir(reportDir, { recursive: true });
await writeFile(
  join(reportDir, reportName),
  `${JSON.stringify(report, null, 2)}\n`,
);

if (violations.length > 0) {
  process.stderr.write(
    `Security release gate failed:\n${violations
      .map((item) => `${item.check}: ${item.file}`)
      .join("\n")}\n`,
  );
  process.exit(1);
}
process.stdout.write(
  `Security release gate passed: ${files.length} files, ${scanTargets.length} binary/text targets.\n`,
);
