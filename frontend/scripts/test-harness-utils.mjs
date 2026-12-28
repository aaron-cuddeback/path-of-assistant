import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
export const ts = require("typescript");

export const LIB_FILES = [
  "src/lib/auth.ts",
  "src/lib/sse.ts",
  "src/lib/api.ts",
  "src/lib/settings.ts",
  "src/lib/passiveTreeLookup.ts",
  "src/lib/hotkey.ts",
  "src/lib/translate.ts",
  "src/lib/useKeptScroll.ts",
  "src/lib/chatScroll.ts",
  "src/lib/chatAttachments.ts",
  "src/lib/chatDropPaste.ts",
  "src/lib/chatDismissal.ts",
  "src/lib/chatWorkbenchReducer.ts",
];

export const SUPPORT_LIB_FILES = [
  "src/lib/messages.ts",
];

export const COMPILER_OPTIONS = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10,
  esModuleInterop: true,
  strict: true,
};

export function buildNodePathEnv(frontendDir) {
  const nodeModules = path.join(frontendDir, "node_modules");
  const current = process.env.NODE_PATH;
  return {
    ...process.env,
    NODE_PATH: current ? `${nodeModules}${path.delimiter}${current}` : nodeModules,
    POA_FRONTEND_DIR: frontendDir,
  };
}

export function failOnDiagnostics(rootDir, filePath, diagnostics) {
  if (!diagnostics || diagnostics.length === 0) return;
  const msg = ts.formatDiagnosticsWithColorAndContext(diagnostics, {
    getCurrentDirectory: () => rootDir,
    getCanonicalFileName: (f) => f,
    getNewLine: () => "\n",
  });
  throw new Error(`Transpile diagnostics in ${filePath}:\n${msg}`);
}

export function transpileTs(absPath, src) {
  const result = ts.transpileModule(src, {
    fileName: absPath,
    compilerOptions: COMPILER_OPTIONS,
    reportDiagnostics: true,
  });
  return {
    outputText: result.outputText,
    diagnostics: result.diagnostics ?? [],
  };
}

export function discoverTestSources(frontendDir) {
  const testsDir = path.join(frontendDir, "tests");
  const allTestSources = fs
    .readdirSync(testsDir)
    .filter((name) => name.endsWith(".ts"))
    .sort()
    .map((name) => path.posix.join("tests", name));
  const testFiles = allTestSources.filter((rel) => rel.endsWith(".test.ts"));
  return { testsDir, allTestSources, testFiles };
}

export function writeCommonJsManifest(dir) {
  fs.writeFileSync(
    path.join(dir, "package.json"),
    JSON.stringify({ type: "commonjs" }),
    "utf8"
  );
}

export function writeJsEntry(outDir, rel, code) {
  const outAbs = path.join(outDir, rel.replace(/\.ts$/, ".js"));
  fs.mkdirSync(path.dirname(outAbs), { recursive: true });
  fs.writeFileSync(outAbs, code, "utf8");
  return outAbs;
}

export function compileEntryToDir(frontendDir, outDir, rel) {
  const absSrc = path.join(frontendDir, rel);
  const src = fs.readFileSync(absSrc, "utf8");
  const result = transpileTs(absSrc, src);
  failOnDiagnostics(frontendDir, rel, result.diagnostics);
  const outAbs = writeJsEntry(outDir, rel, result.outputText);
  return { rel, outAbs, src, code: result.outputText };
}
