import { createHash } from "node:crypto";
import { cp, mkdir, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

if (process.platform !== "win32" || process.arch !== "x64") throw new Error("Native Windows x64 is required");
const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const source = resolve(desktop, "../build/windows/dist/AgentHubServer");
const destination = join(desktop, "src-tauri/resources/runtime");
await readFile(join(source, "AgentHubServer.exe"));
// This exact directory contains generated runtime resources only.
await rm(destination, { force: true, recursive: true });
await mkdir(destination, { recursive: true });
await cp(source, destination, { recursive: true });
const files = {};
async function walk(directory) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) await walk(path);
    else if (entry.isFile()) {
      const content = await readFile(path);
      files[relative(destination, path).split("\\").join("/")] = {
        sha256: createHash("sha256").update(content).digest("hex"), size: content.length,
      };
    } else throw new Error("Runtime must contain only regular files");
  }
}
await walk(destination);
const pkg = JSON.parse(await readFile(join(desktop, "package.json"), "utf8"));
await writeFile(join(destination, "runtime-manifest.json"), JSON.stringify({
  schemaVersion: 1, product: "t聊", shellVersion: pkg.version, hubVersion: "2.0.0",
  platform: "win32", arch: "x64", signed: false, files,
}, null, 2) + "\n");
console.log(`Windows runtime prepared and hashed: ${Object.keys(files).length} files`);
