import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import {
  LIB_FILES,
  SUPPORT_LIB_FILES,
  buildNodePathEnv,
  compileEntryToDir,
  discoverTestSources,
  writeCommonJsManifest,
} from "./test-harness-utils.mjs";

function runTypecheck(frontendDir, tscBin) {
  const res = spawnSync(
    process.execPath,
    [tscBin, "-p", "tsconfig.test.json", "--noEmit"],
    { cwd: frontendDir, stdio: "inherit" }
  );
  return res.status ?? 1;
}

function main() {
  const scriptDir = path.dirname(fileURLToPath(import.meta.url));
  const frontendDir = path.resolve(scriptDir, "..");
  const require = createRequire(import.meta.url);
  const tscBin = require.resolve("typescript/bin/tsc");

  const tcStatus = runTypecheck(frontendDir, tscBin);
  if (tcStatus !== 0) process.exit(tcStatus);

  const { testsDir, allTestSources, testFiles } = discoverTestSources(frontendDir);
  if (testFiles.length === 0) {
    throw new Error(`No *.test.ts files found in ${testsDir}`);
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "poa-fe-test-"));
  try {
    writeCommonJsManifest(tmpDir);
    const testSet = new Set(testFiles);
    const compiled = [...LIB_FILES, ...SUPPORT_LIB_FILES, ...allTestSources].map((rel) =>
      compileEntryToDir(frontendDir, tmpDir, rel)
    );
    const testBins = compiled.filter((item) => testSet.has(item.rel)).map((item) => item.outAbs);
    const run = spawnSync(process.execPath, ["--test", ...testBins], {
      cwd: tmpDir,
      stdio: "inherit",
      env: buildNodePathEnv(frontendDir),
    });
    process.exitCode = run.status ?? 1;
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main();
