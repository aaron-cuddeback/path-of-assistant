import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(scriptDir, "..");
const require = createRequire(import.meta.url);
const ts = require("typescript");
const tscBin = require.resolve("typescript/bin/tsc");

const LIB_FILES = [
  "src/lib/auth.ts",
  "src/lib/sse.ts",
  "src/lib/api.ts",
];

const compilerOptions = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10,
  esModuleInterop: true,
  strict: true,
};

function failOnDiagnostics(filePath, diagnostics) {
  if (!diagnostics || diagnostics.length === 0) return;
  const msg = ts.formatDiagnosticsWithColorAndContext(diagnostics, {
    getCurrentDirectory: () => frontendDir,
    getCanonicalFileName: (f) => f,
    getNewLine: () => "\n",
  });
  throw new Error(`Transpile diagnostics in ${filePath}:\n${msg}`);
}

const typecheck = spawnSync(
  process.execPath,
  [tscBin, "-p", "tsconfig.test.json", "--noEmit"],
  { cwd: frontendDir, stdio: "inherit" }
);
if (typecheck.status !== 0) {
  process.exit(typecheck.status ?? 1);
}

const testsDir = path.join(frontendDir, "tests");
const allTestSources = fs
  .readdirSync(testsDir)
  .filter((name) => name.endsWith(".ts"))
  .sort()
  .map((name) => path.posix.join("tests", name));
const testFiles = allTestSources.filter((rel) => rel.endsWith(".test.ts"));

if (testFiles.length === 0) {
  throw new Error(`No *.test.ts files found in ${testsDir}`);
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "poa-fe-test-"));
try {
  fs.writeFileSync(
    path.join(tmpDir, "package.json"),
    JSON.stringify({ type: "commonjs" }),
    "utf8"
  );

  const compiledTests = [];
  for (const rel of [...LIB_FILES, ...allTestSources]) {
    const absSrc = path.join(frontendDir, rel);
    const src = fs.readFileSync(absSrc, "utf8");
    const result = ts.transpileModule(src, {
      fileName: absSrc,
      compilerOptions,
      reportDiagnostics: true,
    });
    failOnDiagnostics(rel, result.diagnostics);

    const outRel = rel.replace(/\.ts$/, ".js");
    const outAbs = path.join(tmpDir, outRel);
    fs.mkdirSync(path.dirname(outAbs), { recursive: true });
    fs.writeFileSync(outAbs, result.outputText, "utf8");
    if (testFiles.includes(rel)) {
      compiledTests.push(outAbs);
    }
  }

  const run = spawnSync(process.execPath, ["--test", ...compiledTests], {
    cwd: tmpDir,
    stdio: "inherit",
  });
  process.exitCode = run.status ?? 1;
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
