import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { performance } from "node:perf_hooks";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const defaultRoot = path.resolve(scriptDir, "..", "..");
const require = createRequire(import.meta.url);
const MAX_NESTING = 3;
const DIRECTIVE_RE = /@ts-(?:ignore|expect-error|nocheck)|eslint-disable|biome-ignore|oxlint-disable/i;
const SOURCE_EXT_RE = /\.(ts|tsx|mts|cts)$/i;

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

function parseMaxCcn(raw) {
  if (!/^\d+$/.test(raw)) {
    throw new Error(`Invalid --max-ccn value: ${raw}`);
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) {
    throw new Error(`--max-ccn must be a positive integer, got: ${raw}`);
  }
  return parsed;
}

function parseArgs(argv) {
  let root = defaultRoot;
  let maxCcn = 8;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--root" && argv[i + 1]) {
      root = path.resolve(argv[i + 1]);
      i += 1;
    } else if (argv[i] === "--max-ccn" && argv[i + 1]) {
      maxCcn = parseMaxCcn(argv[i + 1]);
      i += 1;
    } else {
      throw new Error(`Unknown or incomplete argument: ${argv[i]}`);
    }
  }
  return { root, maxCcn };
}

function walkSourceFiles(root, dir, out = [], failures = []) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    const rel = path.relative(root, full).split(path.sep).join("/");
    if (ent.isSymbolicLink()) {
      failures.push(`${rel}:1 forbidden symlink in frontend/src`);
      continue;
    }
    if (ent.isDirectory()) walkSourceFiles(root, full, out, failures);
    else if (ent.isFile() && SOURCE_EXT_RE.test(ent.name)) out.push(full);
  }
  return { files: out, failures };
}

function makeSyntaxSets(ts) {
  const K = ts.SyntaxKind;
  return {
    functions: new Set([
      K.FunctionDeclaration,
      K.FunctionExpression,
      K.ArrowFunction,
      K.MethodDeclaration,
      K.GetAccessor,
      K.SetAccessor,
      K.Constructor,
      K.ClassStaticBlockDeclaration,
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
    nestingNodes: new Set([
      K.IfStatement,
      K.ForStatement,
      K.ForInStatement,
      K.ForOfStatement,
      K.WhileStatement,
      K.DoStatement,
      K.SwitchStatement,
      K.TryStatement,
      K.ConditionalExpression,
    ]),
    logicalOps: new Set([
      K.AmpersandAmpersandToken,
      K.BarBarToken,
      K.QuestionQuestionToken,
      K.AmpersandAmpersandEqualsToken,
      K.BarBarEqualsToken,
      K.QuestionQuestionEqualsToken,
    ]),
  };
}

function isBranchNode(ts, sets, node) {
  if (sets.branches.has(node.kind)) return true;
  return node.kind === ts.SyntaxKind.BinaryExpression && sets.logicalOps.has(node.operatorToken.kind);
}

function isElseIfNode(ts, node) {
  return (
    node.kind === ts.SyntaxKind.IfStatement &&
    Boolean(node.parent) &&
    node.parent.kind === ts.SyntaxKind.IfStatement &&
    node.parent.elseStatement === node
  );
}

function measureTarget(ts, sets, rootNode) {
  let ccn = 1;
  let maxDepth = 0;
  function visit(node, depth, isRoot) {
    if (!isRoot && sets.functions.has(node.kind)) return;
    if (isBranchNode(ts, sets, node)) ccn += 1;
    const nextDepth = sets.nestingNodes.has(node.kind) && !isElseIfNode(ts, node) ? depth + 1 : depth;
    if (nextDepth > maxDepth) maxDepth = nextDepth;
    ts.forEachChild(node, (child) => visit(child, nextDepth, false));
  }
  visit(rootNode, 0, true);
  return { ccn, maxDepth };
}

function unwrapParens(ts, node) {
  let cur = node;
  while (cur && cur.kind === ts.SyntaxKind.ParenthesizedExpression) cur = cur.expression;
  return cur;
}

function isDoubleUnknownCast(ts, node) {
  if (node.kind !== ts.SyntaxKind.AsExpression) return false;
  const inner = unwrapParens(ts, node.expression);
  return (
    inner &&
    inner.kind === ts.SyntaxKind.AsExpression &&
    inner.type &&
    inner.type.kind === ts.SyntaxKind.UnknownKeyword
  );
}

function functionLabel(ts, node) {
  if (node.name && ts.isIdentifier(node.name)) return node.name.text;
  if (node.parent && ts.isVariableDeclaration(node.parent) && ts.isIdentifier(node.parent.name)) {
    return node.parent.name.text;
  }
  if (node.kind === ts.SyntaxKind.Constructor) return "constructor";
  if (node.kind === ts.SyntaxKind.ClassStaticBlockDeclaration) return "<static>";
  return "<anon>";
}

function lineOf(sf, node) {
  return sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
}

function checkEscapeNode(ts, sf, rel, node, failures) {
  const K = ts.SyntaxKind;
  if (node.kind === K.AnyKeyword) failures.push(`${rel}:${lineOf(sf, node)} forbidden 'any' type`);
  else if (node.kind === K.TypeAssertionExpression) failures.push(`${rel}:${lineOf(sf, node)} forbidden angle-bracket assertion`);
  else if (isDoubleUnknownCast(ts, node)) failures.push(`${rel}:${lineOf(sf, node)} forbidden 'as unknown as' cast`);
  else if (node.kind === K.NonNullExpression) failures.push(`${rel}:${lineOf(sf, node)} forbidden non-null assertion '!'`);
}

function checkTargetShape(ctx, label, target) {
  ctx.state.fnCount += 1;
  const { ccn, maxDepth } = measureTarget(ctx.ts, ctx.sets, target);
  if (ccn > ctx.state.peakCcn) ctx.state.peakCcn = ccn;
  if (ccn > ctx.maxCcn) ctx.failures.push(`${ctx.rel}:${lineOf(ctx.sf, target)} ${label} ccn=${ccn} (> ${ctx.maxCcn})`);
  if (maxDepth > MAX_NESTING) ctx.failures.push(`${ctx.rel}:${lineOf(ctx.sf, target)} ${label} nesting=${maxDepth} (> ${MAX_NESTING})`);
}

function checkFunctionNode(ctx, node) {
  const label = functionLabel(ctx.ts, node);
  for (const param of node.parameters ?? []) {
    if (param.initializer) checkTargetShape(ctx, `${label}:default`, param.initializer);
  }
  if (node.body) checkTargetShape(ctx, label, node.body);
}

function scanNode(ctx, node) {
  checkEscapeNode(ctx.ts, ctx.sf, ctx.rel, node, ctx.failures);
  if (ctx.sets.functions.has(node.kind)) checkFunctionNode(ctx, node);
  else if (node.kind === ctx.ts.SyntaxKind.PropertyDeclaration && node.initializer) {
    checkTargetShape(ctx, functionLabel(ctx.ts, node), node.initializer);
  }
  ctx.ts.forEachChild(node, (child) => scanNode(ctx, child));
}

function scanFile(ts, sets, root, absFile, maxCcn) {
  const rel = path.relative(root, absFile).split(path.sep).join("/");
  const text = fs.readFileSync(absFile, "utf8");
  const failures = [];
  const state = { fnCount: 0, peakCcn: 0 };
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const match = DIRECTIVE_RE.exec(lines[i]);
    if (match) failures.push(`${rel}:${i + 1} forbidden suppression directive (${match[0]})`);
  }
  const kind = absFile.toLowerCase().endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(absFile, text, ts.ScriptTarget.ES2022, true, kind);
  scanNode({ ts, sets, sf, rel, maxCcn, failures, state }, sf);
  return { fnCount: state.fnCount, peakCcn: state.peakCcn, failures };
}

function main() {
  const { root, maxCcn } = parseArgs(process.argv.slice(2));
  const ts = loadTypeScript();
  const sets = makeSyntaxSets(ts);
  const srcRoot = path.join(root, "frontend", "src");
  const t0 = performance.now();
  const walked = walkSourceFiles(root, srcRoot);
  const files = walked.files.sort();
  let functions = 0;
  let peakCcn = 0;
  const failures = [...walked.failures];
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
