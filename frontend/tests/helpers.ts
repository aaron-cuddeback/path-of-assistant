import type test from "node:test";

export interface FakeWindowOptions {
  pathname?: string;
  search?: string;
  hash?: string;
  initialToken?: string | null;
  throwOnGet?: boolean;
  throwOnSet?: boolean;
}

export interface OpenedPopup {
  url: string;
  target: string;
  features: string;
}

export interface InstalledWindow {
  storage: Map<string, string>;
  location: { pathname: string; search: string; hash: string };
  replaceCalls: string[];
  opened: OpenedPopup[];
  restore: () => void;
}

export interface RecordedCall {
  url: string;
  init: RequestInit | undefined;
}

function restoreWindowDescriptor(previous: PropertyDescriptor | undefined): void {
  if (previous) {
    Object.defineProperty(globalThis, "window", previous);
  } else {
    Reflect.deleteProperty(globalThis, "window");
  }
}

export function installWindow(opts: FakeWindowOptions = {}): InstalledWindow {
  const previous = Object.getOwnPropertyDescriptor(globalThis, "window");
  const storage = new Map<string, string>();
  if (opts.initialToken !== undefined && opts.initialToken !== null) {
    storage.set("poa_server_token", opts.initialToken);
  }
  const replaceCalls: string[] = [];
  const opened: OpenedPopup[] = [];
  const location = {
    pathname: opts.pathname ?? "/overlay",
    search: opts.search ?? "",
    hash: opts.hash ?? "",
  };
  const fakeWindow = {
    location,
    sessionStorage: {
      getItem(key: string): string | null {
        if (opts.throwOnGet) throw new Error("storage blocked");
        return storage.get(key) ?? null;
      },
      setItem(key: string, value: string): void {
        if (opts.throwOnSet) throw new Error("storage blocked");
        storage.set(key, value);
      },
    },
    history: {
      replaceState(_state: unknown, _title: string, url: string): void {
        replaceCalls.push(url);
        const hashIdx = url.indexOf("#");
        location.hash = hashIdx >= 0 ? url.slice(hashIdx) : "";
      },
    },
    open(url: string, target: string, features: string): void {
      opened.push({ url, target, features });
    },
  };
  Object.defineProperty(globalThis, "window", {
    value: fakeWindow,
    configurable: true,
    writable: true,
  });
  return {
    storage,
    location,
    replaceCalls,
    opened,
    restore() {
      restoreWindowDescriptor(previous);
    },
  };
}

export function clearWindow(): () => void {
  const previous = Object.getOwnPropertyDescriptor(globalThis, "window");
  Reflect.deleteProperty(globalThis, "window");
  return () => {
    restoreWindowDescriptor(previous);
  };
}

export function installDomToken(token: string, pathname = "/overlay"): () => void {
  return installWindow({ pathname, initialToken: token }).restore;
}

export function installDom(token = "api-tok", pathname = "/"): InstalledWindow {
  return installWindow({ pathname, initialToken: token });
}

export function mockFetch(
  t: test.TestContext,
  handler: (call: RecordedCall, index: number) => Promise<Response> | Response,
  opts: { withDom?: boolean; token?: string; pathname?: string } = {}
): { calls: RecordedCall[]; dom: InstalledWindow | null } {
  const realFetch = globalThis.fetch;
  const dom = opts.withDom === false ? null : installDom(opts.token ?? "api-tok", opts.pathname ?? "/");
  const calls: RecordedCall[] = [];
  globalThis.fetch = async (input, init) => {
    const call: RecordedCall = { url: String(input), init };
    calls.push(call);
    return handler(call, calls.length - 1);
  };
  t.after(() => {
    globalThis.fetch = realFetch;
    dom?.restore();
  });
  return { calls, dom };
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function parseJsonBody(call: RecordedCall): Record<string, unknown> {
  return JSON.parse(String(call.init?.body));
}
