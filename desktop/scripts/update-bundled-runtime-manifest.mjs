import { createHash } from "node:crypto";
import { readFile, stat, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";

const appPath = process.argv[2];
if (!appPath) throw new Error("缺少 macOS App 路径");

const runtimeDir = join(
  resolve(appPath),
  "Contents",
  "Resources",
  "resources",
  "runtime",
);
const manifestPath = join(runtimeDir, "runtime-manifest.json");
const manifest = JSON.parse(await readFile(manifestPath, "utf8"));

for (const name of ["AgentHubServer", "AgentHubSecretStore"]) {
  const path = join(runtimeDir, name);
  const content = await readFile(path);
  manifest.files[name] = {
    sha256: createHash("sha256").update(content).digest("hex"),
    size: (await stat(path)).size,
  };
}

await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, {
  mode: 0o600,
});
