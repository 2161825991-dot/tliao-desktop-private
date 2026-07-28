import { createHash } from "node:crypto";
import {
  chmod,
  copyFile,
  mkdir,
  readFile,
  stat,
  writeFile,
} from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const desktopDir = resolve(scriptDir, "..");
const projectDir = resolve(desktopDir, "..");
const targetDir = join(desktopDir, "src-tauri", "resources", "runtime");

const inputs = [
  {
    name: "AgentHubServer",
    path: join(projectDir, "build", "product", "pyinstaller", "dist", "AgentHubServer"),
  },
  {
    name: "AgentHubSecretStore",
    path: join(projectDir, "assets", "AgentHubSecretStore"),
  },
];

async function sha256(path) {
  const content = await readFile(path);
  return createHash("sha256").update(content).digest("hex");
}

for (const input of inputs) {
  const metadata = await stat(input.path).catch(() => null);
  if (!metadata?.isFile() || metadata.size === 0) {
    throw new Error(`缺少可发布运行时文件：${input.path}`);
  }
}

await mkdir(targetDir, { recursive: true, mode: 0o700 });

const files = {};
for (const input of inputs) {
  const destination = join(targetDir, input.name);
  await copyFile(input.path, destination);
  await chmod(destination, 0o700);
  files[input.name] = {
    sha256: await sha256(destination),
    size: (await stat(destination)).size,
  };
}

const shellPackage = JSON.parse(
  await readFile(join(desktopDir, "package.json"), "utf8"),
);
const manifest = {
  schemaVersion: 1,
  product: "t聊",
  shellVersion: shellPackage.version,
  hubVersion: "2.0.0",
  platform: process.platform,
  arch: process.arch,
  files,
};

await writeFile(
  join(targetDir, "runtime-manifest.json"),
  `${JSON.stringify(manifest, null, 2)}\n`,
  { mode: 0o600 },
);

console.log(
  `已准备应用内运行时：AgentHubServer ${files.AgentHubServer.sha256.slice(0, 12)}…`,
);
