import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(scriptDir, "..");
const require = createRequire(import.meta.url);
const ts = require("typescript");

const LIB_FILES = [
  "src/lib/auth.ts",
  "src/lib/sse.ts",
  "src/lib/api.ts",
];

const TEST_TARGETS = {
  "src/lib/auth.ts": ["tests/auth.test.js", "tests/sse.test.js", "tests/api.test.js"],
  "src/lib/sse.ts": ["tests/sse.test.js"],
  "src/lib/api.ts": ["tests/api.test.js"],
};

const CORE_THRESHOLD_PCT = 85;
const API_THRESHOLD_PCT = 80;
const MUTANT_TIMEOUT_MS = 5000;

const COMPILER_OPTIONS = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10,
  esModuleInterop: true,
  strict: true,
};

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

function parseArgs(argv) {
  let jsonOut = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--json") {
      if (!argv[i + 1]) throw new Error("Missing path after --json");
      jsonOut = path.resolve(argv[i + 1]);
      i += 1;
    } else {
      throw new Error(`Unknown argument: ${argv[i]}`);
    }
  }
  return { jsonOut };
}

function isInTypeOrImportContext(node) {
  let cur = node.parent;
  while (cur) {
    if (
      ts.isTypeNode(cur) ||
      ts.isInterfaceDeclaration(cur) ||
      ts.isTypeAliasDeclaration(cur) ||
      ts.isImportDeclaration(cur) ||
      ts.isExportDeclaration(cur)
    ) {
      return true;
    }
    cur = cur.parent;
  }
  return false;
}

function isLikelyStringExpr(node) {
  if (
    ts.isStringLiteral(node) ||
    ts.isNoSubstitutionTemplateLiteral(node) ||
    ts.isTemplateExpression(node)
  ) {
    return true;
  }
  if (ts.isParenthesizedExpression(node)) {
    return isLikelyStringExpr(node.expression);
  }
  if (ts.isConditionalExpression(node)) {
    return isLikelyStringExpr(node.whenTrue) || isLikelyStringExpr(node.whenFalse);
  }
  if (ts.isPropertyAccessExpression(node)) {
    return node.name.text === "pathname" || node.name.text === "search" || node.name.text === "hash";
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
    return isLikelyStringExpr(node.left) || isLikelyStringExpr(node.right);
  }
  return false;
}

function collectMutants(relFile, src) {
  const sf = ts.createSourceFile(relFile, src, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TS);
  const mutants = [];

  function push(node, kind, orig, repl, start = node.getStart(sf), end = node.getEnd()) {
    const line = sf.getLineAndCharacterOfPosition(start).line + 1;
    mutants.push({ file: relFile, line, kind, orig, repl, start, end });
  }

  function visit(node) {
    if (isInTypeOrImportContext(node)) return;

    if (ts.isBinaryExpression(node)) {
      const opKind = node.operatorToken.kind;
      const opText = node.operatorToken.getText(sf);
      const swaps = BIN_SWAPS[opKind];
      if (swaps) {
        for (const repl of swaps) {
          push(
            node.operatorToken,
            "BinaryExpression",
            opText,
            repl,
            node.operatorToken.getStart(sf),
            node.operatorToken.getEnd()
          );
        }
      } else if (opKind in ARITH_SWAPS) {
        const isStringConcat =
          opKind === ts.SyntaxKind.PlusToken &&
          (isLikelyStringExpr(node.left) || isLikelyStringExpr(node.right));
        if (!isStringConcat) {
          push(
            node.operatorToken,
            "Arithmetic",
            opText,
            ARITH_SWAPS[opKind],
            node.operatorToken.getStart(sf),
            node.operatorToken.getEnd()
          );
        }
      }
    } else if (
      node.kind === ts.SyntaxKind.TrueKeyword ||
      node.kind === ts.SyntaxKind.FalseKeyword
    ) {
      const orig = node.getText(sf);
      push(node, "BooleanLiteral", orig, orig === "true" ? "false" : "true");
    } else if (
      ts.isPrefixUnaryExpression(node) &&
      node.operator === ts.SyntaxKind.ExclamationToken
    ) {
      const start = node.getStart(sf);
      push(node, "LogicalNot", "!", "", start, start + 1);
    } else if (ts.isNumericLiteral(node)) {
      const parsed = Number(node.text);
      if (Number.isFinite(parsed)) {
        push(node, "NumericBoundary", node.getText(sf), String(parsed + 1));
      }
    } else if (ts.isStringLiteral(node) && node.text in STRING_LITERAL_SWAPS) {
      const orig = node.getText(sf);
      const quote = orig[0];
      push(node, "SecurityLiteral", orig, `${quote}${STRING_LITERAL_SWAPS[node.text]}${quote}`);
    }

    ts.forEachChild(node, visit);
  }

  visit(sf);
  return mutants;
}

function transpile(absPath, src) {
  return ts.transpileModule(src, {
    fileName: absPath,
    compilerOptions: COMPILER_OPTIONS,
    reportDiagnostics: true,
  });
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
    if (!(err && typeof err === "object" && "code" in err && err.code === "ESRCH")) {
      child.kill("SIGKILL");
    }
  }
}

const activeChildren = new Set();
let aborting = false;

function terminateActiveChildren() {
  aborting = true;
  for (const child of Array.from(activeChildren)) {
    killProcessTree(child);
    activeChildren.delete(child);
  }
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
    const child = spawn(process.execPath, ["--test", ...testFiles], {
      cwd,
      detached: process.platform !== "win32",
      stdio: captureOutput ? ["ignore", "pipe", "pipe"] : ["ignore", "ignore", "ignore"],
    });
    activeChildren.add(child);
    let stdout = "";
    let stderr = "";
    if (captureOutput) {
      child.stdout?.on("data", (chunk) => {
        if (stdout.length < 16384) stdout += String(chunk);
      });
      child.stderr?.on("data", (chunk) => {
        if (stderr.length < 16384) stderr += String(chunk);
      });
    }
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
        stdout,
        stderr,
      });
    };
    const timer = setTimeout(() => {
      timedOut = true;
      killProcessTree(child);
    }, MUTANT_TIMEOUT_MS);
    child.on("close", (code) => {
      finish(code);
    });
    child.on("error", (err) => {
      spawnError = err;
      finish(null);
    });
  });
}

function writeBaselineWorkspace(workspaceDir, compiledLibs, compiledTests) {
  fs.mkdirSync(path.join(workspaceDir, "src", "lib"), { recursive: true });
  fs.mkdirSync(path.join(workspaceDir, "tests"), { recursive: true });
  fs.writeFileSync(
    path.join(workspaceDir, "package.json"),
    JSON.stringify({ type: "commonjs" }),
    "utf8"
  );
  for (const [rel, code] of Object.entries(compiledLibs)) {
    fs.writeFileSync(path.join(workspaceDir, rel.replace(/\.ts$/, ".js")), code, "utf8");
  }
  for (const [rel, code] of Object.entries(compiledTests)) {
    fs.writeFileSync(path.join(workspaceDir, rel.replace(/\.ts$/, ".js")), code, "utf8");
  }
}

async function main() {
  const { jsonOut } = parseArgs(process.argv.slice(2));
  const startedAt = Date.now();

  const libSources = {};
  const compiledLibs = {};
  const allMutants = [];
  for (const rel of LIB_FILES) {
    const abs = path.join(frontendDir, rel);
    const src = fs.readFileSync(abs, "utf8");
    libSources[rel] = src;
    const res = transpile(abs, src);
    if (res.diagnostics && res.diagnostics.length > 0) {
      throw new Error(`Baseline transpile error in ${rel}`);
    }
    compiledLibs[rel] = res.outputText;
    allMutants.push(...collectMutants(rel, src));
  }

  const testsDir = path.join(frontendDir, "tests");
  const allTestSources = fs
    .readdirSync(testsDir)
    .filter((name) => name.endsWith(".ts"))
    .sort()
    .map((name) => path.posix.join("tests", name));
  const testFiles = allTestSources.filter((rel) => rel.endsWith(".test.ts"));
  const compiledTests = {};
  for (const rel of allTestSources) {
    const abs = path.join(frontendDir, rel);
    const res = transpile(abs, fs.readFileSync(abs, "utf8"));
    if (res.diagnostics && res.diagnostics.length > 0) {
      throw new Error(`Baseline transpile error in ${rel}`);
    }
    compiledTests[rel] = res.outputText;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "poa-fe-mut-"));
  const results = new Array(allMutants.length);
  const cleanupTmpDir = () => {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  };
  const onSigInt = () => {
    terminateActiveChildren();
    cleanupTmpDir();
    process.exit(130);
  };
  const onSigTerm = () => {
    terminateActiveChildren();
    cleanupTmpDir();
    process.exit(143);
  };
  process.once("SIGINT", onSigInt);
  process.once("SIGTERM", onSigTerm);
  try {
    const baseDir = path.join(tmpDir, "baseline");
    writeBaselineWorkspace(baseDir, compiledLibs, compiledTests);
    const baseline = await runNodeTest(
      baseDir,
      testFiles.map((f) => f.replace(/\.ts$/, ".js")),
      true
    );
    if (baseline.error || baseline.code !== 0 || baseline.timedOut) {
      const detail = baseline.error
        ? baseline.error.message
        : [baseline.stdout.trim(), baseline.stderr.trim()].filter(Boolean).join("\n");
      throw new Error(
        `Baseline test suite failed (code=${baseline.code}, timedOut=${baseline.timedOut})${detail ? `:\n${detail}` : ""}`
      );
    }

    const available =
      typeof os.availableParallelism === "function"
        ? os.availableParallelism()
        : os.cpus().length;
    const workers = Math.max(1, Math.min(4, available));
    const workerDirs = [];
    for (let w = 0; w < workers; w += 1) {
      const wDir = path.join(tmpDir, `w-${w}`);
      writeBaselineWorkspace(wDir, compiledLibs, compiledTests);
      workerDirs.push(wDir);
    }

    let nextIdx = 0;
    async function worker(workerDir) {
      while (!aborting) {
        const idx = nextIdx;
        nextIdx += 1;
        if (idx >= allMutants.length) return;
        const m = allMutants[idx];
        const targets = TEST_TARGETS[m.file];
        if (!targets || targets.length === 0) {
          terminateActiveChildren();
          throw new Error(`Missing TEST_TARGETS entry for ${m.file}`);
        }
        const origSrc = libSources[m.file];
        const mutatedSrc = origSrc.slice(0, m.start) + m.repl + origSrc.slice(m.end);
        const absSrc = path.join(frontendDir, m.file);
        const jsOut = path.join(workerDir, m.file.replace(/\.ts$/, ".js"));

        const tr = transpile(absSrc, mutatedSrc);
        if (tr.diagnostics && tr.diagnostics.length > 0) {
          results[idx] = {
            file: m.file,
            line: m.line,
            kind: m.kind,
            orig: m.orig,
            repl: m.repl || "(removed)",
            status: "killed_syntax",
          };
          continue;
        }

        fs.writeFileSync(jsOut, tr.outputText, "utf8");
        try {
          const run = await runNodeTest(workerDir, targets);
          if (run.aborted || aborting) return;
          if (run.error) {
            throw new Error(`Failed spawning test runner for ${m.file}:${m.line}: ${run.error.message}`);
          }
          if (run.code === null && !run.timedOut) {
            throw new Error(`Test runner exited without code for ${m.file}:${m.line}`);
          }
          const status = run.timedOut
            ? "killed_timeout"
            : run.code !== 0
              ? "killed"
              : "survived";
          results[idx] = {
            file: m.file,
            line: m.line,
            kind: m.kind,
            orig: m.orig,
            repl: m.repl || "(removed)",
            status,
          };
        } catch (err) {
          terminateActiveChildren();
          throw err;
        } finally {
          if (!aborting) {
            fs.writeFileSync(jsOut, compiledLibs[m.file], "utf8");
          }
        }
      }
    }

    const workerOutcomes = await Promise.allSettled(workerDirs.map((dir) => worker(dir)));
    const firstRejection = workerOutcomes.find((o) => o.status === "rejected");
    if (firstRejection) {
      throw firstRejection.reason;
    }
  } finally {
    process.removeListener("SIGINT", onSigInt);
    process.removeListener("SIGTERM", onSigTerm);
    terminateActiveChildren();
    cleanupTmpDir();
  }

  const perFile = {};
  for (const rel of LIB_FILES) {
    const fileResults = results.filter((r) => r.file === rel);
    const total = fileResults.length;
    if (total === 0) {
      throw new Error(`Zero mutants collected for ${rel}`);
    }
    const killed = fileResults.filter((r) => r.status === "killed").length;
    const syntaxKills = fileResults.filter((r) => r.status === "killed_syntax").length;
    const timeoutKills = fileResults.filter((r) => r.status === "killed_timeout").length;
    const pct = Number(((killed / total) * 100).toFixed(1));
    const survivors = fileResults.filter((r) => r.status === "survived");
    perFile[rel] = { killed, syntax_kills: syntaxKills, timeout_kills: timeoutKills, total, pct, survivors };
    const extra = syntaxKills || timeoutKills ? ` [syntax=${syntaxKills}, timeout=${timeoutKills}]` : "";
    console.log(`${rel}: ${killed}/${total} killed (${pct}%)${extra}`);
    for (const s of survivors) {
      console.log(`  SURVIVED ${s.file}:${s.line} [${s.kind}] ${s.orig} -> ${s.repl}`);
    }
  }

  const coreKilled = perFile["src/lib/auth.ts"].killed + perFile["src/lib/sse.ts"].killed;
  const coreTotal = perFile["src/lib/auth.ts"].total + perFile["src/lib/sse.ts"].total;
  if (coreTotal === 0) {
    throw new Error("Zero mutants collected for core (auth+sse)");
  }
  const corePct = Number(((coreKilled / coreTotal) * 100).toFixed(1));
  const apiFile = perFile["src/lib/api.ts"];
  const corePassed = coreKilled * 100 >= coreTotal * CORE_THRESHOLD_PCT;
  const apiPassed = apiFile.killed * 100 >= apiFile.total * API_THRESHOLD_PCT;
  const elapsedS = Number(((Date.now() - startedAt) / 1000).toFixed(2));

  console.log(`core (auth+sse): ${coreKilled}/${coreTotal} killed (${corePct}%, threshold >= ${CORE_THRESHOLD_PCT}%)`);
  console.log(`api: ${apiFile.killed}/${apiFile.total} killed (${apiFile.pct}%, threshold >= ${API_THRESHOLD_PCT}%)`);
  console.log(`elapsed: ${elapsedS}s`);

  const report = {
    typescript_version: ts.version,
    node_version: process.version,
    elapsed_s: elapsedS,
    thresholds: { core_pct: CORE_THRESHOLD_PCT, api_pct: API_THRESHOLD_PCT },
    core: { killed: coreKilled, total: coreTotal, pct: corePct, passed: corePassed },
    api_passed: apiPassed,
    per_file: perFile,
    results,
  };

  if (jsonOut) {
    fs.mkdirSync(path.dirname(jsonOut), { recursive: true });
    fs.writeFileSync(jsonOut, JSON.stringify(report, null, 2) + "\n", "utf8");
  }

  if (!corePassed || !apiPassed) {
    console.error("MUTATION_GATE_FAILED");
    process.exit(1);
  }
  console.log("MUTATION_GATE_PASSED");
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : String(err));
  process.exit(1);
});
