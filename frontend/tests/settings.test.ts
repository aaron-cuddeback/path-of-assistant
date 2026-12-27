import assert from "node:assert/strict";
import test from "node:test";
import {
  GITHUB_REPO_URL,
  LOW_QUOTA,
  SUPPORT_URL,
  checkForUpdates,
  clearCliUsage,
  formatResetTime,
  getAppSettings,
  getCliQuota,
  getCliUsage,
  registerAutoUpdateOnClose,
  restartApp,
  runAppUpdate,
  setCliModel,
  setGeminiApiKey,
  setOpenInAppWindow,
  setPriceCheckEnabled,
  setUiLanguage,
  waitForServerRestart,
} from "../src/lib/settings";
import { clearWindow, jsonResponse, mockFetch, parseJsonBody } from "./helpers";

async function advanceTimers(t: test.TestContext, ms: number): Promise<void> {
  t.mock.timers.tick(ms);
  await new Promise<void>((resolve) => setImmediate(resolve));
}

test("getAppSettings and saveSettings helpers send expected payloads and surface error details", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ open_in_app_window: true });
    if (i === 1) return jsonResponse({ detail: "settings locked" }, 403);
    if (i === 2) return new Response("bad-json", { status: 500 });
    return jsonResponse({ open_in_app_window: false });
  });

  assert.strictEqual((await getAppSettings()).open_in_app_window, true);
  await assert.rejects(() => getAppSettings(), /settings locked/);
  await assert.rejects(() => setPriceCheckEnabled(true), /Could not save/);

  await setOpenInAppWindow(false);
  await setUiLanguage("tr");
  await setCliModel("claude", "sonnet");
  await setGeminiApiKey("key-1");
  assert.deepStrictEqual(parseJsonBody(calls[3]), { open_in_app_window: false });
  assert.deepStrictEqual(parseJsonBody(calls[4]), { ui_language: "tr" });
  assert.deepStrictEqual(parseJsonBody(calls[5]), { cli_model: { cli: "claude", model: "sonnet" } });
  assert.deepStrictEqual(parseJsonBody(calls[6]), { gemini_api_key: "key-1" });
});

test("CLI usage and quota helpers handle timestamps, query encoding, and error fallbacks", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ requests: [], cooldowns: [] });
    if (i === 1) return jsonResponse({ detail: 123 }, 500);
    if (i === 2) return new Response(null, { status: 204 });
    if (i === 3) return jsonResponse({ detail: "busy" }, 409);
    if (i === 4) return jsonResponse({ groups: [], unavailable: false });
    return new Response("err", { status: 503 });
  });

  assert.strictEqual(LOW_QUOTA, 0.2);
  assert.ok(formatResetTime("en-US", 1_700_000_000_000).length > 0);

  const usage = await getCliUsage();
  assert.ok(usage.loaded_at > 0);
  await assert.rejects(() => getCliUsage(), /Could not load the AI usage\./);

  await clearCliUsage();
  assert.strictEqual(calls[2].init?.method, "DELETE");
  await assert.rejects(() => clearCliUsage(), /busy/);

  assert.strictEqual((await getCliQuota("a b")).unavailable, false);
  assert.strictEqual(calls[4].url, "/api/usage/quota?cli=a%20b");
  await assert.rejects(() => getCliQuota("x"), /Could not load the quota\./);
});

test("checkForUpdates, runAppUpdate, and restartApp handle force query and structured errors", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ state: "up_to_date", current: "1.0", latest: "1.0", release_url: "u", message: null });
    if (i === 1) return jsonResponse({ detail: "rate limit" }, 429);
    if (i === 2) throw "non-error-throw";
    if (i === 3) return jsonResponse({ status: "updated", version: "1.1" });
    if (i === 4) return jsonResponse({ detail: "git dirty" }, 400);
    if (i === 5) return jsonResponse({ restarting: true, target_version: "1.1" });
    return new Response(null, { status: 500 });
  });

  assert.ok(SUPPORT_URL.startsWith("https://"));
  assert.strictEqual((await checkForUpdates()).state, "up_to_date");
  assert.strictEqual(calls[0].url, "/api/update/status");

  const failed = await checkForUpdates(true);
  assert.strictEqual(calls[1].url, "/api/update/status?force=true");
  assert.deepStrictEqual(failed, {
    state: "error",
    current: null,
    latest: null,
    release_url: `${GITHUB_REPO_URL}/releases`,
    message: "rate limit",
  });
  assert.strictEqual((await checkForUpdates()).message, "Could not check for updates.");

  assert.strictEqual((await runAppUpdate()).version, "1.1");
  await assert.rejects(() => runAppUpdate(), /git dirty/);
  assert.strictEqual((await restartApp()).restarting, true);
  await assert.rejects(() => restartApp(), /Could not restart/);
});

function installNavigatorAndCrypto(
  t: test.TestContext,
  opts: { beaconResult?: boolean | "none"; withoutCrypto?: boolean },
  beacons: string[]
): void {
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const prevCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  if (opts.beaconResult === "none") {
    Reflect.deleteProperty(globalThis, "navigator");
  } else if (opts.beaconResult !== undefined) {
    Object.defineProperty(globalThis, "navigator", {
      value: {
        sendBeacon(url: string) {
          beacons.push(url);
          return opts.beaconResult;
        },
      },
      configurable: true,
      writable: true,
    });
  }
  if (opts.withoutCrypto) {
    Reflect.deleteProperty(globalThis, "crypto");
  }
  t.after(() => {
    if (prevNav) Object.defineProperty(globalThis, "navigator", prevNav);
    else Reflect.deleteProperty(globalThis, "navigator");
    if (prevCrypto) Object.defineProperty(globalThis, "crypto", prevCrypto);
    else Reflect.deleteProperty(globalThis, "crypto");
  });
}

function installTabLifecycleDom(
  t: test.TestContext,
  opts: { beaconResult?: boolean | "none"; withoutCrypto?: boolean } = {}
) {
  const { calls } = mockFetch(t, () => new Response(null, { status: 204 }));
  const local = new Map<string, string>();
  const handlers = new Map<string, Set<() => void>>();
  const beacons: string[] = [];
  const intervals: number[] = [];
  let clearedIntervals = 0;

  Object.assign(globalThis.window, {
    localStorage: {
      getItem: (k: string) => local.get(k) ?? null,
      setItem: (k: string, v: string) => { local.set(k, v); },
    },
    setInterval: (_fn: () => void, ms: number) => {
      intervals.push(ms);
      return 77;
    },
    clearInterval: (id: number) => {
      if (id === 77) clearedIntervals += 1;
    },
    addEventListener: (type: string, cb: () => void) => {
      const set = handlers.get(type) ?? new Set<() => void>();
      set.add(cb);
      handlers.set(type, set);
    },
    removeEventListener: (type: string, cb: () => void) => {
      handlers.get(type)?.delete(cb);
    },
  });
  installNavigatorAndCrypto(t, opts, beacons);

  return {
    calls,
    local,
    beacons,
    intervals,
    clearedCount: () => clearedIntervals,
    emit(type: string) {
      for (const cb of Array.from(handlers.get(type) ?? [])) cb();
    },
  };
}

test("registerAutoUpdateOnClose prunes 60s stale tabs, uses 20s heartbeat, and notifies on last tab", (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: 100_000 });
  const restoreNoWin = clearWindow();
  registerAutoUpdateOnClose()();
  restoreNoWin();

  const env = installTabLifecycleDom(t, { beaconResult: true });
  env.local.set("poa_open_tabs_v1", JSON.stringify({ staleExact: 40_000, freshEdge: 40_001, bad: "x" }));

  const stop1 = registerAutoUpdateOnClose();
  assert.deepStrictEqual(env.intervals, [20_000]);
  const storedKeys = Object.keys(JSON.parse(env.local.get("poa_open_tabs_v1") ?? "{}"));
  assert.strictEqual(storedKeys.includes("staleExact"), false);
  assert.strictEqual(storedKeys.includes("freshEdge"), true);
  assert.strictEqual(storedKeys.length, 2);

  t.mock.timers.tick(60_000);
  env.emit("pagehide");
  env.emit("beforeunload");
  assert.deepStrictEqual(env.beacons, ["/api/update/on-close"]);
  assert.strictEqual(env.calls.length, 0);
  stop1();
  assert.strictEqual(env.clearedCount(), 1);
});

test("registerAutoUpdateOnClose falls back without crypto/navigator and handles null JSON storage", (t) => {
  const env = installTabLifecycleDom(t, { beaconResult: "none", withoutCrypto: true });
  env.local.set("poa_open_tabs_v1", "null");
  const stop = registerAutoUpdateOnClose();

  const ids = Object.keys(JSON.parse(env.local.get("poa_open_tabs_v1") ?? "{}"));
  assert.strictEqual(ids.length, 1);
  assert.match(ids[0], /^\d+-[a-z0-9]+$/);

  env.emit("beforeunload");
  assert.strictEqual(env.calls.length, 1);
  assert.strictEqual(env.calls[0].url, "/api/update/on-close");
  assert.strictEqual(env.calls[0].init?.keepalive, true);
  stop();
});

test("waitForServerRestart recovers after HTTP 503 or network throw on 1500ms/750ms cadence", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  let step = 0;
  const { calls } = mockFetch(t, () => {
    step += 1;
    if (step === 1) return jsonResponse(null);
    if (step === 2) return new Response(null, { status: 503 });
    if (step === 3) return jsonResponse({ version: "1.0.0" });
    if (step === 4) throw new Error("ECONNREFUSED");
    return jsonResponse({ version: "1.0.0" });
  });

  let firstDone: boolean | null = null;
  void waitForServerRestart("1.0.0", "1.0.0", 5000).then((v) => { firstDone = v; });

  await advanceTimers(t, 1499);
  const beforeInitial = calls.length;
  await advanceTimers(t, 1);
  assert.deepStrictEqual([beforeInitial, calls.length, calls[0].init?.cache, firstDone], [0, 1, "no-store", null]);

  await advanceTimers(t, 750);
  assert.strictEqual(firstDone, null);
  await advanceTimers(t, 750);
  assert.strictEqual(firstDone, true);

  let secondDone: boolean | null = null;
  void waitForServerRestart("1.0.0", "1.0.0", 5000).then((v) => { secondDone = v; });
  await advanceTimers(t, 1500);
  assert.strictEqual(secondDone, null);
  await advanceTimers(t, 750);
  assert.strictEqual(secondDone, true);
});

test("waitForServerRestart switches on targetVersion and enforces default 90s timeout", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  let phase: "switch" | "stuck" = "switch";
  mockFetch(t, () =>
    phase === "switch" ? jsonResponse({ version: "2.0.0" }) : jsonResponse({ version: "1.0.0" })
  );

  let switched: boolean | null = null;
  void waitForServerRestart("1.0.0", "2.0.0", 4000).then((v) => { switched = v; });
  await advanceTimers(t, 1500);
  assert.strictEqual(switched, true);

  phase = "stuck";
  let timedOut: boolean | null = null;
  void waitForServerRestart("1.0.0", "1.0.0").then((v) => { timedOut = v; });
  for (let elapsed = 0; elapsed < 89_250; elapsed += 750) {
    await advanceTimers(t, 750);
  }
  assert.strictEqual(timedOut, null);
  await advanceTimers(t, 750);
  assert.strictEqual(timedOut, false);
});
