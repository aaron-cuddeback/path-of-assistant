import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import {
  LIB_FILES,
  SUPPORT_LIB_FILES,
  buildNodePathEnv,
  discoverTestSources,
  transpileTs,
  ts,
  writeCommonJsManifest,
  writeJsEntry,
} from "./test-harness-utils.mjs";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(scriptDir, "..");
const testRunnerEnv = buildNodePathEnv(frontendDir);

const TEST_TARGETS = {
  "src/lib/auth.ts": ["tests/auth.test.js", "tests/sse.test.js", "tests/sseHardening.test.js", "tests/api.test.js"],
  "src/lib/sse.ts": ["tests/sse.test.js", "tests/sseHardening.test.js"],
  "src/lib/api.ts": ["tests/api.test.js", "tests/sseHardening.test.js"],
  "src/lib/settings.ts": ["tests/settings.test.js"],
  "src/lib/passiveTreeLookup.ts": ["tests/passiveTreeLookup.test.js"],
  "src/lib/hotkey.ts": ["tests/hotkey.test.js"],
  "src/lib/translate.ts": ["tests/translate.test.js", "tests/api.test.js", "tests/settings.test.js"],
  "src/lib/useKeptScroll.ts": ["tests/useKeptScroll.test.js"],
  "src/lib/chatScroll.ts": ["tests/chatScroll.test.js"],
  "src/lib/chatAttachments.ts": ["tests/chatAttachments.test.js"],
  "src/lib/chatDropPaste.ts": ["tests/chatDropPaste.test.js"],
  "src/lib/chatDismissal.ts": ["tests/chatDismissal.test.js"],
  "src/lib/chatWorkbenchReducer.ts": ["tests/chatWorkbenchReducer.test.js"],
};

const CORE_FILES = ["src/lib/auth.ts", "src/lib/sse.ts"];
const EXTENDED_LIB_FILES = [
  "src/lib/settings.ts",
  "src/lib/passiveTreeLookup.ts",
  "src/lib/hotkey.ts",
  "src/lib/translate.ts",
  "src/lib/useKeptScroll.ts",
];
const CHAT_CORE_FILES = [
  "src/lib/chatScroll.ts",
  "src/lib/chatAttachments.ts",
  "src/lib/chatDropPaste.ts",
  "src/lib/chatDismissal.ts",
  "src/lib/chatWorkbenchReducer.ts",
];

const CORE_THRESHOLD_PCT = 85;
const API_THRESHOLD_PCT = 80;
const EXTENDED_THRESHOLD_PCT = 80;
const CHAT_CORE_THRESHOLD_PCT = 85;
const MUTANT_TIMEOUT_MS = 5000;

const BIN_SWAPS = {
  [ts.SyntaxKind.EqualsEqualsEqualsToken]: ["!=="],
  [ts.SyntaxKind.ExclamationEqualsEqualsToken]: ["==="],
  [ts.SyntaxKind.EqualsEqualsToken]: ["!="],
  [ts.SyntaxKind.ExclamationEqualsToken]: ["=="],
  [ts.SyntaxKind.AmpersandAmpersandToken]: ["||"],
  [ts.SyntaxKind.BarBarToken]: ["&&"],
  [ts.SyntaxKind.LessThanToken]: [">=", "<="],
  [ts.SyntaxKind.GreaterThanToken]: ["<=", ">="],
  [ts.SyntaxKind.LessThanEqualsToken]: [">", "<"],
  [ts.SyntaxKind.GreaterThanEqualsToken]: ["<", ">"],
};

const ARITH_SWAPS = {
  [ts.SyntaxKind.AsteriskToken]: "+",
  [ts.SyntaxKind.PlusToken]: "-",
  [ts.SyntaxKind.MinusToken]: "+",
};

const STRING_LITERAL_SWAPS = {
  omit: "include",
  include: "omit",
  "no-store": "default",
};

const SKIP_CONTEXT_KINDS = new Set([
  ts.SyntaxKind.InterfaceDeclaration,
  ts.SyntaxKind.TypeAliasDeclaration,
  ts.SyntaxKind.ImportDeclaration,
  ts.SyntaxKind.ExportDeclaration,
]);

const STRING_LITERAL_KINDS = new Set([
  ts.SyntaxKind.StringLiteral,
  ts.SyntaxKind.NoSubstitutionTemplateLiteral,
  ts.SyntaxKind.TemplateExpression,
]);

const URL_STRING_PROPS = new Set(["pathname", "search", "hash"]);

function parseCliArgs(argv) {
  let jsonOut = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] !== "--json") {
      throw new Error(`Unknown argument: ${argv[i]}`);
    }
    if (!argv[i + 1]) throw new Error("Missing path after --json");
    jsonOut = path.resolve(argv[i + 1]);
    i += 1;
  }
  return { jsonOut };
}

function isInTypeOrImportContext(node) {
  let cur = node.parent;
  while (cur) {
    if (ts.isTypeNode(cur) || SKIP_CONTEXT_KINDS.has(cur.kind)) {
      return true;
    }
    cur = cur.parent;
  }
  return false;
}

function isPlusBinaryExpr(node) {
  return ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken;
}

function hasStringBranch(a, b) {
  return isLikelyStringExpr(a) || isLikelyStringExpr(b);
}

function isLikelyStringExpr(node) {
  if (STRING_LITERAL_KINDS.has(node.kind)) return true;
  if (ts.isParenthesizedExpression(node)) return isLikelyStringExpr(node.expression);
  if (ts.isPropertyAccessExpression(node)) return URL_STRING_PROPS.has(node.name.text);
  if (ts.isConditionalExpression(node)) return hasStringBranch(node.whenTrue, node.whenFalse);
  if (isPlusBinaryExpr(node)) return hasStringBranch(node.left, node.right);
  return false;
}

function pushMutant(ctx, spec) {
  const start = spec.start ?? spec.node.getStart(ctx.sf);
  const end = spec.end ?? spec.node.getEnd();
  const line = ctx.sf.getLineAndCharacterOfPosition(start).line + 1;
  ctx.mutants.push({
    file: ctx.relFile,
    line,
    kind: spec.kind,
    orig: spec.orig,
    repl: spec.repl,
    start,
    end,
  });
}

function isStringConcatPlus(node, opKind) {
  return opKind === ts.SyntaxKind.PlusToken && hasStringBranch(node.left, node.right);
}

function collectBinaryMutants(ctx, node) {
  if (!ts.isBinaryExpression(node)) return false;
  const op = node.operatorToken;
  const opKind = op.kind;
  const opText = op.getText(ctx.sf);
  const start = op.getStart(ctx.sf);
  const end = op.getEnd();
  const swaps = BIN_SWAPS[opKind];
  if (swaps) {
    swaps.forEach((repl) => {
      pushMutant(ctx, { node: op, kind: "BinaryExpression", orig: opText, repl, start, end });
    });
    return true;
  }
  if (!(opKind in ARITH_SWAPS)) return true;
  if (isStringConcatPlus(node, opKind)) return true;
  pushMutant(ctx, { node: op, kind: "Arithmetic", orig: opText, repl: ARITH_SWAPS[opKind], start, end });
  return true;
}

function collectBooleanMutants(ctx, node) {
  if (node.kind !== ts.SyntaxKind.TrueKeyword && node.kind !== ts.SyntaxKind.FalseKeyword) {
    return false;
  }
  const orig = node.getText(ctx.sf);
  pushMutant(ctx, { node, kind: "BooleanLiteral", orig, repl: orig === "true" ? "false" : "true" });
  return true;
}

function collectPrefixUnaryMutants(ctx, node) {
  if (!ts.isPrefixUnaryExpression(node) || node.operator !== ts.SyntaxKind.ExclamationToken) {
    return false;
  }
  const start = node.getStart(ctx.sf);
  pushMutant(ctx, { node, kind: "LogicalNot", orig: "!", repl: "", start, end: start + 1 });
  return true;
}

function collectLiteralMutants(ctx, node) {
  if (ts.isNumericLiteral(node)) {
    const parsed = Number(node.text);
    if (Number.isFinite(parsed)) {
      pushMutant(ctx, { node, kind: "NumericBoundary", orig: node.getText(ctx.sf), repl: String(parsed + 1) });
    }
    return true;
  }
  if (ts.isStringLiteral(node) && node.text in STRING_LITERAL_SWAPS) {
    const orig = node.getText(ctx.sf);
    const quote = orig[0];
    pushMutant(ctx, { node, kind: "SecurityLiteral", orig, repl: `${quote}${STRING_LITERAL_SWAPS[node.text]}${quote}` });
    return true;
  }
  return false;
}

const NODE_COLLECTORS = [
  collectBinaryMutants,
  collectBooleanMutants,
  collectPrefixUnaryMutants,
  collectLiteralMutants,
];

function visitNode(ctx, node) {
  if (isInTypeOrImportContext(node)) return;
  for (const collect of NODE_COLLECTORS) {
    if (collect(ctx, node)) break;
  }
  ts.forEachChild(node, (child) => visitNode(ctx, child));
}

function collectMutants(relFile, src) {
  const sf = ts.createSourceFile(relFile, src, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TS);
  const ctx = { sf, relFile, mutants: [] };
  visitNode(ctx, sf);
  return ctx.mutants;
}

const activeChildren = new Set();
let aborting = false;

function isEsrchError(err) {
  return err !== null && typeof err === "object" && "code" in err && err.code === "ESRCH";
}

function killProcessTree(child) {
  if (child.pid == null) return;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/T", "/F", "/PID", String(child.pid)], { stdio: "ignore" });
    return;
  }
  try {
    process.kill(-child.pid, "SIGKILL");
  } catch (err) {
    if (!isEsrchError(err)) {
      child.kill("SIGKILL");
    }
  }
}

function terminateActiveChildren() {
  aborting = true;
  Array.from(activeChildren).forEach((child) => {
    killProcessTree(child);
    activeChildren.delete(child);
  });
}

function bindStreamLimit(stream, onChunk) {
  if (!stream) return;
  let size = 0;
  stream.on("data", (chunk) => {
    if (size >= 16384) return;
    const text = String(chunk);
    size += text.length;
    onChunk(text);
  });
}

function watchChildProcess(child, out, resolve) {
  let timedOut = false;
  let spawnError = null;
  let settled = false;
  const finish = (code) => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    activeChildren.delete(child);
    resolve({
      code,
      timedOut,
      aborted: aborting && !timedOut,
      error: spawnError,
      stdout: out.stdout,
      stderr: out.stderr,
    });
  };
  const timer = setTimeout(() => {
    timedOut = true;
    killProcessTree(child);
  }, MUTANT_TIMEOUT_MS);
  child.on("close", (code) => finish(code));
  child.on("error", (err) => {
    spawnError = err;
    finish(null);
  });
}

function runNodeTest(cwd, testFiles, captureOutput = false) {
  if (aborting) {
    return Promise.resolve({
      code: null,
      timedOut: false,
      aborted: true,
      error: null,
      stdout: "",
      stderr: "",
    });
  }
  return new Promise((resolve) => {
    const stdio = captureOutput ? ["ignore", "pipe", "pipe"] : ["ignore", "ignore", "ignore"];
    const child = spawn(process.execPath, ["--test", ...testFiles], {
      cwd,
      detached: process.platform !== "win32",
      stdio,
      env: testRunnerEnv,
    });
    activeChildren.add(child);
    const out = { stdout: "", stderr: "" };
    if (captureOutput) {
      bindStreamLimit(child.stdout, (text) => { out.stdout += text; });
      bindStreamLimit(child.stderr, (text) => { out.stderr += text; });
    }
    watchChildProcess(child, out, resolve);
  });
}

function prepareWorkerWorkspace(workspaceDir, compiledLibs, compiledTests) {
  fs.mkdirSync(path.join(workspaceDir, "src", "lib"), { recursive: true });
  fs.mkdirSync(path.join(workspaceDir, "tests"), { recursive: true });
  writeCommonJsManifest(workspaceDir);
  Object.entries(compiledLibs).map(([rel, code]) => writeJsEntry(workspaceDir, rel, code));
  Object.entries(compiledTests).map(([rel, code]) => writeJsEntry(workspaceDir, rel, code));
}

function initWorkerSlot(tmpDir, slotIndex, compiledLibs, compiledTests) {
  const wDir = path.join(tmpDir, `w-${slotIndex}`);
  prepareWorkerWorkspace(wDir, compiledLibs, compiledTests);
  return wDir;
}

function compileSourceFile(rel) {
  const abs = path.join(frontendDir, rel);
  const src = fs.readFileSync(abs, "utf8");
  const res = transpileTs(abs, src);
  if (res.diagnostics.length > 0) {
    throw new Error(`Baseline transpile error in ${rel}`);
  }
  return { rel, src, code: res.outputText };
}

function collectTargetMutants() {
  const libEntries = LIB_FILES.map(compileSourceFile);
  const supportEntries = SUPPORT_LIB_FILES.map(compileSourceFile);
  const libSources = Object.fromEntries(libEntries.map((e) => [e.rel, e.src]));
  const compiledLibs = Object.fromEntries([...libEntries, ...supportEntries].map((e) => [e.rel, e.code]));
  const allMutants = libEntries.flatMap((e) => collectMutants(e.rel, e.src));

  const { allTestSources, testFiles } = discoverTestSources(frontendDir);
  const testEntries = allTestSources.map(compileSourceFile);
  const compiledTests = Object.fromEntries(testEntries.map((e) => [e.rel, e.code]));

  return { libSources, compiledLibs, allMutants, testFiles, compiledTests };
}

function formatBaselineFailure(baseline) {
  if (baseline.error) return baseline.error.message;
  return [baseline.stdout.trim(), baseline.stderr.trim()].filter(Boolean).join("\n");
}

async function runBaselineSuite(baseDir, bundle) {
  prepareWorkerWorkspace(baseDir, bundle.compiledLibs, bundle.compiledTests);
  const testBins = bundle.testFiles.map((f) => f.replace(/\.ts$/, ".js"));
  const baseline = await runNodeTest(baseDir, testBins, true);
  if (!baseline.error && baseline.code === 0 && !baseline.timedOut) return;
  const detail = formatBaselineFailure(baseline);
  const suffix = detail ? `:\n${detail}` : "";
  throw new Error(`Baseline test suite failed (code=${baseline.code}, timedOut=${baseline.timedOut})${suffix}`);
}

function assertValidRun(run, mutant) {
  if (run.error) {
    throw new Error(`Failed spawning test runner for ${mutant.file}:${mutant.line}: ${run.error.message}`);
  }
  if (run.code === null && !run.timedOut) {
    throw new Error(`Test runner exited without code for ${mutant.file}:${mutant.line}`);
  }
}

function resolveMutantRunStatus(run, mutant) {
  if (run.aborted || aborting) return null;
  assertValidRun(run, mutant);
  if (run.timedOut) return "killed_timeout";
  return run.code !== 0 ? "killed" : "survived";
}

async function runMutantTestProcess(workerDir, targets, mutant) {
  try {
    const run = await runNodeTest(workerDir, targets);
    return resolveMutantRunStatus(run, mutant);
  } catch (err) {
    terminateActiveChildren();
    throw err;
  }
}

function applyMutantSource(jsOut, code) {
  fs.writeFileSync(jsOut, code, "utf8");
}

function makeMutantResult(mutant, status) {
  return {
    file: mutant.file,
    line: mutant.line,
    kind: mutant.kind,
    orig: mutant.orig,
    repl: mutant.repl || "(removed)",
    status,
  };
}

function getTargetsForFile(file) {
  const targets = TEST_TARGETS[file];
  if (!targets || targets.length === 0) {
    terminateActiveChildren();
    throw new Error(`Missing TEST_TARGETS entry for ${file}`);
  }
  return targets;
}

async function evaluateSingleMutant(ctx, workerDir, idx) {
  const m = ctx.allMutants[idx];
  const targets = getTargetsForFile(m.file);
  const origSrc = ctx.libSources[m.file];
  const mutatedSrc = origSrc.slice(0, m.start) + m.repl + origSrc.slice(m.end);
  const tr = transpileTs(path.join(frontendDir, m.file), mutatedSrc);
  if (tr.diagnostics.length > 0) {
    ctx.results[idx] = makeMutantResult(m, "killed_syntax");
    return;
  }
  const jsOut = path.join(workerDir, m.file.replace(/\.ts$/, ".js"));
  applyMutantSource(jsOut, tr.outputText);
  try {
    const status = await runMutantTestProcess(workerDir, targets, m);
    if (status !== null) ctx.results[idx] = makeMutantResult(m, status);
  } finally {
    if (!aborting) applyMutantSource(jsOut, ctx.compiledLibs[m.file]);
  }
}

async function worker(ctx, workerDir) {
  if (aborting || ctx.nextIdx >= ctx.allMutants.length) return;
  const idx = ctx.nextIdx;
  ctx.nextIdx += 1;
  await evaluateSingleMutant(ctx, workerDir, idx);
  await worker(ctx, workerDir);
}

function getWorkerCount() {
  const available =
    typeof os.availableParallelism === "function"
      ? os.availableParallelism()
      : os.cpus().length;
  return Math.max(1, Math.min(4, available));
}

async function runWorkerPool(tmpDir, bundle) {
  const workers = getWorkerCount();
  const workerDirs = Array.from({ length: workers }, (_, idx) =>
    initWorkerSlot(tmpDir, idx, bundle.compiledLibs, bundle.compiledTests)
  );
  const results = new Array(bundle.allMutants.length);
  const ctx = {
    allMutants: bundle.allMutants,
    libSources: bundle.libSources,
    compiledLibs: bundle.compiledLibs,
    results,
    nextIdx: 0,
  };
  const outcomes = await Promise.allSettled(workerDirs.map((dir) => worker(ctx, dir)));
  const firstRejection = outcomes.find((o) => o.status === "rejected");
  if (firstRejection) throw firstRejection.reason;
  return results;
}

function summarizeFileResults(rel, results) {
  const fileResults = results.filter((r) => r.file === rel);
  const total = fileResults.length;
  if (total === 0) throw new Error(`Zero mutants collected for ${rel}`);
  const killed = fileResults.filter((r) => r.status === "killed").length;
  const syntaxKills = fileResults.filter((r) => r.status === "killed_syntax").length;
  const timeoutKills = fileResults.filter((r) => r.status === "killed_timeout").length;
  const pct = Number(((killed / total) * 100).toFixed(1));
  const survivors = fileResults.filter((r) => r.status === "survived");
  const extra = syntaxKills || timeoutKills ? ` [syntax=${syntaxKills}, timeout=${timeoutKills}]` : "";
  console.log(`${rel}: ${killed}/${total} killed (${pct}%)${extra}`);
  survivors.forEach((s) => {
    console.log(`  SURVIVED ${s.file}:${s.line} [${s.kind}] ${s.orig} -> ${s.repl}`);
  });
  return [rel, { killed, syntax_kills: syntaxKills, timeout_kills: timeoutKills, total, pct, survivors }];
}

function summarizeGroup(perFile, files, label, thresholdPct) {
  const killed = files.reduce((sum, f) => sum + perFile[f].killed, 0);
  const total = files.reduce((sum, f) => sum + perFile[f].total, 0);
  if (total === 0) throw new Error(`Zero mutants collected for ${label}`);
  const pct = Number(((killed / total) * 100).toFixed(1));
  const passed = killed * 100 >= total * thresholdPct;
  console.log(`${label}: ${killed}/${total} killed (${pct}%, threshold >= ${thresholdPct}%)`);
  return { killed, total, pct, passed };
}

function writeJsonReport(jsonOut, report) {
  if (!jsonOut) return;
  fs.mkdirSync(path.dirname(jsonOut), { recursive: true });
  fs.writeFileSync(jsonOut, JSON.stringify(report, null, 2) + "\n", "utf8");
}

function summarizeAndEnforceThresholds(results, startedAt, jsonOut) {
  const perFile = Object.fromEntries(LIB_FILES.map((rel) => summarizeFileResults(rel, results)));
  const core = summarizeGroup(perFile, CORE_FILES, "core (auth+sse)", CORE_THRESHOLD_PCT);
  const api = summarizeGroup(perFile, ["src/lib/api.ts"], "api", API_THRESHOLD_PCT);
  const extended = summarizeGroup(perFile, EXTENDED_LIB_FILES, "extended-lib", EXTENDED_THRESHOLD_PCT);
  const chatCores = summarizeGroup(perFile, CHAT_CORE_FILES, "chat-cores", CHAT_CORE_THRESHOLD_PCT);
  const chatCoresPerFilePassed = CHAT_CORE_FILES.every(
    (f) => perFile[f].killed * 100 >= perFile[f].total * CHAT_CORE_THRESHOLD_PCT
  );
  const elapsedS = Number(((Date.now() - startedAt) / 1000).toFixed(2));
  console.log(`elapsed: ${elapsedS}s`);

  writeJsonReport(jsonOut, {
    typescript_version: ts.version,
    node_version: process.version,
    elapsed_s: elapsedS,
    thresholds: {
      core_pct: CORE_THRESHOLD_PCT,
      api_pct: API_THRESHOLD_PCT,
      extended_pct: EXTENDED_THRESHOLD_PCT,
      chat_cores_pct: CHAT_CORE_THRESHOLD_PCT,
    },
    core,
    api_passed: api.passed,
    extended_lib: extended,
    chat_cores: chatCores,
    chat_cores_per_file_passed: chatCoresPerFilePassed,
    per_file: perFile,
    results,
  });

  const allPassed = core.passed && api.passed && extended.passed && chatCores.passed && chatCoresPerFilePassed;
  if (!allPassed) {
    console.error("MUTATION_GATE_FAILED");
    process.exit(1);
  }
  console.log("MUTATION_GATE_PASSED");
}

function registerCleanupHandlers(cleanup) {
  const onSignal = (exitCode) => () => {
    terminateActiveChildren();
    cleanup();
    process.exit(exitCode);
  };
  const onSigInt = onSignal(130);
  const onSigTerm = onSignal(143);
  process.once("SIGINT", onSigInt);
  process.once("SIGTERM", onSigTerm);
  return () => {
    process.removeListener("SIGINT", onSigInt);
    process.removeListener("SIGTERM", onSigTerm);
  };
}

async function main() {
  const { jsonOut } = parseCliArgs(process.argv.slice(2));
  const startedAt = Date.now();
  const bundle = collectTargetMutants();

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "poa-fe-mut-"));
  const cleanupTmpDir = () => fs.rmSync(tmpDir, { recursive: true, force: true });
  const unregisterSignals = registerCleanupHandlers(cleanupTmpDir);
  let results;
  try {
    await runBaselineSuite(path.join(tmpDir, "baseline"), bundle);
    results = await runWorkerPool(tmpDir, bundle);
  } finally {
    unregisterSignals();
    terminateActiveChildren();
    cleanupTmpDir();
  }
  summarizeAndEnforceThresholds(results, startedAt, jsonOut);
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : String(err));
  process.exit(1);
});
