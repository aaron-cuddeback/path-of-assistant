import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { performance } from "node:perf_hooks";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const defaultRoot = path.resolve(scriptDir, "..", "..");
const require = createRequire(import.meta.url);

function loadTypeScript() {
  try {
    return require("typescript");
  } catch {
    const nodePath = process.env.NODE_PATH ?? "";
    for (const dir of nodePath.split(path.delimiter).filter(Boolean)) {
      const candidate = path.join(dir, "typescript");
      if (fs.existsSync(candidate)) return require(candidate);
    }
    throw new Error("Could not resolve typescript module locally or via NODE_PATH");
  }
}

function parseArgs(argv) {
  let root = defaultRoot;
  let maxCcn = 8;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--root" && argv[i + 1]) {
      root = path.resolve(argv[i + 1]);
      i += 1;
    } else if (argv[i] === "--max-ccn" && argv[i + 1]) {
      maxCcn = Number.parseInt(argv[i + 1], 10);
      i += 1;
    } else {
      throw new Error(`Unknown or incomplete argument: ${argv[i]}`);
    }
  }
  return { root, maxCcn };
}

function walkSourceFiles(dir, out = []) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (ent.isSymbolicLink()) continue;
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) walkSourceFiles(full, out);
    else if (ent.isFile() && /\.(ts|tsx)$/.test(ent.name)) out.push(full);
  }
  return out;
}

function makeSyntaxSets(ts) {
  const K = ts.SyntaxKind;
  return {
    functions: new Set([
      K.FunctionDeclaration,
      K.FunctionExpression,
      K.ArrowFunction,
      K.MethodDeclaration,
    ]),
    branches: new Set([
      K.IfStatement,
      K.ForStatement,
      K.ForInStatement,
      K.ForOfStatement,
      K.WhileStatement,
      K.DoStatement,
      K.CatchClause,
      K.CaseClause,
      K.ConditionalExpression,
    ]),
    logicalOps: new Set([
      K.AmpersandAmpersandToken,
      K.BarBarToken,
      K.QuestionQuestionToken,
    ]),
  };
}

function isBranchNode(ts, sets, node) {
  if (sets.branches.has(node.kind)) return true;
  return (
    node.kind === ts.SyntaxKind.BinaryExpression &&
    sets.logicalOps.has(node.operatorToken.kind)
  );
}

function measureFunctionCcn(ts, sets, body) {
  let ccn = 1;
  function visit(node) {
    if (sets.functions.has(node.kind)) return;
    if (isBranchNode(ts, sets, node)) ccn += 1;
    ts.forEachChild(node, visit);
  }
  visit(body);
  return ccn;
}

function functionLabel(ts, node) {
  if (node.name && ts.isIdentifier(node.name)) return node.name.text;
  if (ts.isVariableDeclaration(node.parent) && ts.isIdentifier(node.parent.name)) {
    return node.parent.name.text;
  }
  return "<anon>";
}

function findDirectiveLines(text) {
  const hits = [];
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    if (/@ts-ignore|@ts-expect-error/.test(lines[i])) hits.push(i + 1);
  }
  return hits;
}

function scanFile(ts, sets, root, absFile, maxCcn) {
  const rel = path.relative(root, absFile).split(path.sep).join("/");
  const text = fs.readFileSync(absFile, "utf8");
  const failures = [];
  let fnCount = 0;
  let peakCcn = 0;

  for (const line of findDirectiveLines(text)) {
    failures.push(`${rel}:${line} forbidden @ts-ignore/@ts-expect-error`);
  }

  const kind = absFile.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(absFile, text, ts.ScriptTarget.ES2022, true, kind);
  function scan(node) {
    if (sets.functions.has(node.kind) && node.body) {
      fnCount += 1;
      const ccn = measureFunctionCcn(ts, sets, node.body);
      if (ccn > peakCcn) peakCcn = ccn;
      if (ccn > maxCcn) {
        const line = sf.getLineAndCharacterOfPosition(node.body.getStart(sf)).line + 1;
        failures.push(`${rel}:${line} ${functionLabel(ts, node)} ccn=${ccn} (> ${maxCcn})`);
      }
    }
    ts.forEachChild(node, scan);
  }
  scan(sf);
  return { fnCount, peakCcn, failures };
}

function main() {
  const { root, maxCcn } = parseArgs(process.argv.slice(2));
  const ts = loadTypeScript();
  const sets = makeSyntaxSets(ts);
  const srcRoot = path.join(root, "frontend", "src");
  const t0 = performance.now();
  const files = walkSourceFiles(srcRoot).sort();
  let functions = 0;
  let peakCcn = 0;
  const failures = [];

  for (const absFile of files) {
    const res = scanFile(ts, sets, root, absFile, maxCcn);
    functions += res.fnCount;
    if (res.peakCcn > peakCcn) peakCcn = res.peakCcn;
    failures.push(...res.failures);
  }
  const elapsed = ((performance.now() - t0) / 1000).toFixed(3);
  if (failures.length > 0) {
    console.log(failures.join("\n"));
    console.log(`TS_SHAPE_FAILED count=${failures.length} files=${files.length} elapsed=${elapsed}s`);
    process.exit(1);
  }
  console.log(`TS_SHAPE_PASSED files=${files.length} functions=${functions} max_ccn=${peakCcn} elapsed=${elapsed}s`);
}

main();
