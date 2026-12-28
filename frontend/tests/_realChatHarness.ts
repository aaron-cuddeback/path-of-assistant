import fs from "node:fs";
import NodeModule from "node:module";
import path from "node:path";
import React from "react";
import { createRoot } from "react-dom/client";
import ts from "typescript";

interface CompilableModule {
  exports: Record<string, unknown>;
  filename: string;
  require: (id: string) => unknown;
  _compile: (code: string, filename: string) => void;
}

export interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (err: unknown) => void;
}

export function createDeferred<T>(): Deferred<T> {
  let resolve: (value: T) => void = () => {};
  let reject: (err: unknown) => void = () => {};
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export interface FakeFileReaderHandle {
  result: string | null;
  onload: ((ev: { target: FakeFileReaderHandle }) => void) | null;
  onerror: ((ev: { target: FakeFileReaderHandle }) => void) | null;
  aborted: boolean;
  fileName: string;
  emitLoad: (dataUrl: string) => void;
  emitError: () => void;
}

export interface FakeFileReaderController {
  readonly instances: FakeFileReaderHandle[];
  reset: () => void;
  ctor: new () => FakeFileReaderHandle;
}

export function createFakeFileReaderController(): FakeFileReaderController {
  const instances: FakeFileReaderHandle[] = [];
  class FakeReader implements FakeFileReaderHandle {
    result: string | null = null;
    onload: ((ev: { target: FakeFileReaderHandle }) => void) | null = null;
    onerror: ((ev: { target: FakeFileReaderHandle }) => void) | null = null;
    aborted = false;
    fileName = "";

    readAsDataURL(file: { name?: string }): void {
      this.fileName = file.name ?? "";
    }

    abort(): void {
      this.aborted = true;
    }

    emitLoad(dataUrl: string): void {
      this.result = dataUrl;
      this.onload?.({ target: this });
    }

    emitError(): void {
      this.onerror?.({ target: this });
    }
  }
  return {
    instances,
    reset() {
      instances.length = 0;
    },
    ctor: class TrackedFakeReader extends FakeReader {
      constructor() {
        super();
        instances.push(this);
      }
    },
  };
}

export interface FakeElementNode {
  nodeType: number;
  tagName: string;
  style: Record<string, string>;
  children: FakeElementNode[];
  parentNode: FakeElementNode | null;
  firstChild: FakeElementNode | null;
  scrollHeight: number;
  scrollTop: number;
  clientHeight: number;
  ownerDocument?: FakeDocumentNode;
  [key: string]: unknown;
}

interface FakeDocumentNode {
  nodeType: number;
  activeElement: FakeElementNode | null;
  body: FakeElementNode;
  documentElement: FakeElementNode;
  defaultView?: Record<string, unknown>;
  createElement: (tag: string) => FakeElementNode;
  createElementNS: (_ns: string, tag: string) => FakeElementNode;
  createTextNode: (text: string) => { nodeType: number; nodeValue: string; parentNode: null };
  addEventListener: () => void;
  removeEventListener: () => void;
}

export interface RealDomEnv {
  container: FakeElementNode;
  restore: () => void;
  defineGlobal: (key: string, value: unknown) => void;
}

function makeFakeElement(tagName: string): FakeElementNode {
  const el: FakeElementNode = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    style: {},
    children: [],
    parentNode: null,
    firstChild: null,
    scrollHeight: 100,
    scrollTop: 0,
    clientHeight: 100,
    setAttribute() {},
    removeAttribute() {},
    getAttribute() {
      return null;
    },
    appendChild(child: FakeElementNode) {
      child.parentNode = el;
      el.children.push(child);
      el.firstChild = el.children[0] ?? null;
      return child;
    },
    removeChild(child: FakeElementNode) {
      el.children = el.children.filter((c) => c !== child);
      child.parentNode = null;
      el.firstChild = el.children[0] ?? null;
      return child;
    },
    insertBefore(child: FakeElementNode, ref: FakeElementNode | null) {
      const idx = ref ? el.children.indexOf(ref) : -1;
      child.parentNode = el;
      if (idx === -1) el.children.push(child);
      else el.children.splice(idx, 0, child);
      el.firstChild = el.children[0] ?? null;
      return child;
    },
    addEventListener() {},
    removeEventListener() {},
    focus() {},
    closest() {
      return null;
    },
    scrollIntoView() {},
  };
  return el;
}

function makeFakeDoc(): { doc: FakeDocumentNode; win: Record<string, unknown> } {
  const storage = new Map<string, string>();
  const doc: FakeDocumentNode = {
    nodeType: 9,
    activeElement: null,
    body: makeFakeElement("BODY"),
    documentElement: makeFakeElement("HTML"),
    createElement(tag: string) {
      const el = makeFakeElement(tag);
      el.ownerDocument = doc;
      return el;
    },
    createElementNS(_ns: string, tag: string) {
      const el = makeFakeElement(tag);
      el.ownerDocument = doc;
      return el;
    },
    createTextNode(text: string) {
      return { nodeType: 3, nodeValue: String(text), parentNode: null };
    },
    addEventListener() {},
    removeEventListener() {},
  };
  const win: Record<string, unknown> = {
    innerWidth: 1280,
    innerHeight: 800,
    event: undefined,
    document: doc,
    localStorage: {
      getItem: (k: string) => storage.get(k) ?? null,
      setItem: (k: string, v: string) => {
        storage.set(k, String(v));
      },
      removeItem: (k: string) => {
        storage.delete(k);
      },
    },
    addEventListener() {},
    removeEventListener() {},
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
  };
  doc.defaultView = win;
  return { doc, win };
}

export function installRealDomEnv(): RealDomEnv {
  const keys = [
    "window",
    "document",
    "Element",
    "HTMLElement",
    "HTMLIFrameElement",
    "ResizeObserver",
    "IS_REACT_ACT_ENVIRONMENT",
    "FileReader",
  ];
  const saved = new Map<string, PropertyDescriptor | undefined>();
  for (const key of keys) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  }
  const { doc, win } = makeFakeDoc();
  const container = doc.createElement("div");
  (doc.body.appendChild as (child: FakeElementNode) => FakeElementNode)(container);
  class FakeElement {}
  class FakeIframe {}
  class FakeResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  const defineGlobal = (key: string, value: unknown) => {
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  };
  defineGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  defineGlobal("window", win);
  defineGlobal("document", doc);
  defineGlobal("Element", FakeElement);
  defineGlobal("HTMLElement", FakeElement);
  defineGlobal("HTMLIFrameElement", FakeIframe);
  defineGlobal("ResizeObserver", FakeResizeObserver);
  win.Element = FakeElement;
  win.HTMLElement = FakeElement;
  win.HTMLIFrameElement = FakeIframe;
  return {
    container,
    defineGlobal,
    restore() {
      for (const [key, desc] of saved.entries()) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else Reflect.deleteProperty(globalThis, key);
      }
    },
  };
}

export function resolveFrontendRoot(): string {
  const envDir = process.env.POA_FRONTEND_DIR;
  if (envDir && fs.existsSync(path.join(envDir, "src"))) return envDir;
  return path.resolve(__dirname, "..");
}

function findSourceFile(base: string): string | null {
  const candidates = [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    path.join(base, "index.ts"),
    path.join(base, "index.tsx"),
  ];
  for (const cand of candidates) {
    if (fs.existsSync(cand) && fs.statSync(cand).isFile()) return cand;
  }
  return null;
}

export interface RepoLoader {
  load: (relFromFrontend: string) => Record<string, unknown>;
}

const COMPILER_OPTIONS: ts.CompilerOptions = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10,
  jsx: ts.JsxEmit.ReactJSX,
  esModuleInterop: true,
};

function makeEmptyProxy(): Record<string, unknown> {
  return new Proxy({}, { get: () => () => null });
}

export function createRepoLoader(mocks: Record<string, unknown>): RepoLoader {
  const frontendDir = resolveFrontendRoot();
  const srcDir = path.join(frontendDir, "src");
  const cache = new Map<string, { exports: Record<string, unknown> }>();

  function resolveMockKey(spec: string, fromDir: string): string | null {
    if (Object.hasOwn(mocks, spec)) return spec;
    const base = spec.startsWith("@/")
      ? path.join(srcDir, spec.slice(2))
      : spec.startsWith(".")
        ? path.resolve(fromDir, spec)
        : null;
    if (!base) return null;
    const relFromSrc = path.relative(srcDir, base).split(path.sep).join("/");
    const aliasKey = `@/${relFromSrc}`;
    return Object.hasOwn(mocks, aliasKey) ? aliasKey : null;
  }

  function loadAbs(absPath: string): Record<string, unknown> {
    const norm = path.resolve(absPath);
    const cached = cache.get(norm);
    if (cached) return cached.exports;
    const source = fs.readFileSync(norm, "utf8");
    const { outputText } = ts.transpileModule(source, {
      fileName: norm,
      compilerOptions: COMPILER_OPTIONS,
      reportDiagnostics: false,
    });
    const mod = new NodeModule(norm) as unknown as CompilableModule;
    mod.filename = norm;
    cache.set(norm, mod);
    const fromDir = path.dirname(norm);
    const localRequire = (spec: string): unknown => {
      if (spec === "react") return React;
      if (spec === "react-dom/client") return { createRoot };
      if (spec === "lucide-react") return mocks["lucide-react"] ?? makeEmptyProxy();
      const mockKey = resolveMockKey(spec, fromDir);
      if (mockKey !== null) return mocks[mockKey];
      if (spec.startsWith("@/") || spec.startsWith(".")) {
        const base = spec.startsWith("@/")
          ? path.join(srcDir, spec.slice(2))
          : path.resolve(fromDir, spec);
        const target = findSourceFile(base);
        if (!target) throw new Error(`Cannot resolve ${spec} from ${fromDir}`);
        return loadAbs(target);
      }
      return require(spec);
    };
    mod.require = localRequire;
    mod._compile(outputText, norm);
    return mod.exports;
  }

  return {
    load: (relFromFrontend: string) => loadAbs(path.join(frontendDir, relFromFrontend)),
  };
}

export function findTextareaNode(node: FakeElementNode | null): FakeElementNode | null {
  if (!node) return null;
  if (node.tagName === "TEXTAREA") return node;
  if (!Array.isArray(node.children)) return null;
  for (const child of node.children) {
    const hit = findTextareaNode(child);
    if (hit) return hit;
  }
  return null;
}

export function readReactProps(node: FakeElementNode): Record<string, unknown> | null {
  const key = Object.keys(node).find((k) => k.startsWith("__reactProps$"));
  if (!key) return null;
  const val = node[key];
  return typeof val === "object" && val !== null ? (val as Record<string, unknown>) : null;
}

export function makeDefaultTranslateMock(): Record<string, unknown> {
  return {
    errorText: (k: string) => k,
    isMessageKey: () => false,
    translate: (k: string) => k,
    fill: (s: string | undefined) => s ?? "",
  };
}
