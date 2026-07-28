import { readFile, readdir } from "node:fs/promises";
import { extname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../dist/", import.meta.url));
const forbiddenExtensions = new Set([".map", ".ts", ".tsx", ".jsx"]);
const sourceMapMarker = /(?:sourceMappingURL|sourcesContent)/;

async function walk(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) files.push(...(await walk(path)));
    else files.push(path);
  }
  return files;
}

const directory = root;
const files = await walk(directory);
const failures = [];

for (const file of files) {
  const name = relative(directory, file);
  if (forbiddenExtensions.has(extname(file))) {
    failures.push(`${name}: forbidden source or source-map extension`);
    continue;
  }
  if (/\.(?:js|css|html)$/.test(file)) {
    const content = await readFile(file, "utf8");
    if (sourceMapMarker.test(content)) {
      failures.push(`${name}: contains a source-map marker`);
    }
  }
}

if (failures.length > 0) {
  process.stderr.write(`Production bundle verification failed:\n${failures.join("\n")}\n`);
  process.exit(1);
}

process.stdout.write(`Production bundle verified: ${files.length} files, no source maps or source files.\n`);
