import assert from "node:assert/strict";
import test from "node:test";
import {
  TOKEN_HEADER_NAME,
  authFetch,
  consumeLaunchTokenFromHash,
  getAuthHeaders,
  getServerToken,
} from "../src/lib/auth";
import { clearWindow, installWindow, mockFetch } from "./helpers";

test("SSR without window returns null tokens and empty auth headers", () => {
  const restore = clearWindow();
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), null);
    assert.strictEqual(getServerToken(), null);
    const headers = getAuthHeaders({ "X-Custom": "yes" });
    assert.strictEqual(headers.get("X-Custom"), "yes");
    assert.strictEqual(headers.get(TOKEN_HEADER_NAME), null);
  } finally {
    restore();
  }
});

test("consumeLaunchTokenFromHash trims, persists, and strips only token from hash", () => {
  const env = installWindow({
    pathname: "/app",
    search: "?view=gear",
    hash: "#token=%20abc123%20&tab=skills",
  });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), "abc123");
    assert.strictEqual(env.storage.get("poa_server_token"), "abc123");
    assert.deepStrictEqual(env.replaceCalls, ["/app?view=gear#tab=skills"]);
    assert.strictEqual(env.location.hash, "#tab=skills");
    assert.strictEqual(getServerToken(), "abc123");
  } finally {
    env.restore();
  }
});

test("consumeLaunchTokenFromHash strips entire hash when token is the only parameter", () => {
  const env = installWindow({
    pathname: "/overlay",
    search: "?mode=compact",
    hash: "#token=onlytok",
  });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), "onlytok");
    assert.deepStrictEqual(env.replaceCalls, ["/overlay?mode=compact"]);
    assert.strictEqual(env.location.hash, "");
  } finally {
    env.restore();
  }
});

test("consumeLaunchTokenFromHash ignores blank or absent hash token and falls back to storage", () => {
  const blank = installWindow({
    hash: "#token=%20%20",
    initialToken: "  saved-tok  ",
  });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), "saved-tok");
    assert.deepStrictEqual(blank.replaceCalls, ["/overlay"]);
  } finally {
    blank.restore();
  }

  const absent = installWindow({
    hash: "#tab=build",
    initialToken: "stored",
  });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), "stored");
    assert.deepStrictEqual(absent.replaceCalls, []);
  } finally {
    absent.restore();
  }

  const emptyHash = installWindow({ hash: "" });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), null);
    assert.deepStrictEqual(emptyHash.replaceCalls, []);
  } finally {
    emptyHash.restore();
  }
});

test("storage errors fall back gracefully without throwing", () => {
  const blockedSet = installWindow({
    hash: "#token=ephemeral",
    throwOnSet: true,
    throwOnGet: true,
  });
  try {
    assert.strictEqual(consumeLaunchTokenFromHash(), "ephemeral");
    assert.deepStrictEqual(blockedSet.replaceCalls, ["/overlay"]);
    assert.strictEqual(getServerToken(), null);
  } finally {
    blockedSet.restore();
  }

  const whitespaceOnly = installWindow({ initialToken: "   " });
  try {
    assert.strictEqual(getServerToken(), null);
  } finally {
    whitespaceOnly.restore();
  }
});

test("getAuthHeaders merges extra headers and authFetch enforces credentials omit", async (t) => {
  const env = installWindow({ hash: "#token=fetch-tok" });
  t.after(() => {
    env.restore();
  });

  const merged = getAuthHeaders({ "X-Extra": "42" });
  assert.strictEqual(merged.get("X-Extra"), "42");
  assert.strictEqual(merged.get(TOKEN_HEADER_NAME), "fetch-tok");

  const { calls } = mockFetch(t, () => new Response("ok", { status: 200 }), { withDom: false });

  const res = await authFetch("http://127.0.0.1:8765/api/ping", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
  });
  assert.strictEqual(res.status, 200);
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].url, "http://127.0.0.1:8765/api/ping");
  assert.strictEqual(calls[0].init?.credentials, "omit");
  assert.strictEqual(calls[0].init?.method, "POST");
  const sentHeaders = new Headers(calls[0].init?.headers);
  assert.strictEqual(sentHeaders.get(TOKEN_HEADER_NAME), "fetch-tok");
  assert.strictEqual(sentHeaders.get("Content-Type"), "application/json");
});
