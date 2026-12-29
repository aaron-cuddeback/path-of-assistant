import assert from "node:assert/strict";
import test from "node:test";
import { streamChat } from "../src/lib/api";
import { consumeLaunchTokenFromHash } from "../src/lib/auth";
import { connectOverlayEvents } from "../src/lib/sse";
import { mockFetch } from "./helpers";

const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

function streamFromChunks(chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(enc.encode(chunk));
      }
      controller.close();
    },
  });
}

test("empty 200+EOF preserves exponential backoff while delivered frame resets it", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let mode: "empty200" | "frame200" | "stop" = "empty200";
  const { calls } = mockFetch(
    t,
    () => {
      if (mode === "stop") return new Response(null, { status: 401 });
      const chunks = mode === "frame200" ? ["data: hello\n\n"] : [];
      return new Response(streamFromChunks(chunks), { status: 200 });
    },
    { withDom: false }
  );
  const sub = connectOverlayEvents("http://127.0.0.1:8765/api/overlay/events", () => {}, () => {});
  await settle();
  assert.strictEqual(calls.length, 1);

  t.mock.timers.tick(500);
  await settle();
  assert.strictEqual(calls.length, 2);

  t.mock.timers.tick(999);
  await settle();
  assert.strictEqual(calls.length, 2);
  t.mock.timers.tick(1);
  await settle();
  assert.strictEqual(calls.length, 3);

  mode = "frame200";
  t.mock.timers.tick(2000);
  await settle();
  assert.strictEqual(calls.length, 4);

  mode = "stop";
  t.mock.timers.tick(499);
  await settle();
  assert.strictEqual(calls.length, 4);
  t.mock.timers.tick(1);
  await settle();
  assert.strictEqual(calls.length, 5);
  sub.close();
});

test("close() stops same-chunk delivery, flushes EOF/CR frames, and suppresses late onError", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const got: string[] = [];
  let subRef: { close: () => void } | undefined;
  mockFetch(
    t,
    () => new Response(streamFromChunks(["data: one\rdata: two\r\rdata: three\r\rdata: tail"]), { status: 200 }),
    { withDom: false }
  );
  subRef = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    (d) => {
      got.push(d);
      if (d.startsWith("one")) subRef?.close();
    },
    () => {}
  );
  await settle();
  assert.deepStrictEqual(got, ["one\ntwo"]);

  const tailGot: string[] = [];
  const subTail = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    (d) => tailGot.push(d),
    () => {}
  );
  await settle();
  subTail.close();
  assert.ok(tailGot.includes("tail"), JSON.stringify(tailGot));

  let lateErrors = 0;
  let resolveFetch: ((r: Response) => void) | undefined;
  mockFetch(
    t,
    () =>
      new Promise<Response>((resolve) => {
        resolveFetch = resolve;
      }),
    { withDom: false }
  );
  const subLate = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    () => {},
    () => {
      lateErrors += 1;
    }
  );
  await settle();
  subLate.close();
  resolveFetch?.(new Response("err", { status: 500 }));
  await settle();
  assert.strictEqual(lateErrors, 0);
});

test("auth.ts strips empty #token= from URL bar", () => {
  let replaced: string | null = null;
  const origWindow = globalThis.window;
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: {
      location: { hash: "#token=", pathname: "/", search: "" },
      history: {
        replaceState: (_s: unknown, _t: string, url: string) => {
          replaced = url;
        },
      },
      sessionStorage: { getItem: () => null, setItem: () => {} },
    },
  });
  try {
    consumeLaunchTokenFromHash();
    assert.strictEqual(replaced, "/");
  } finally {
    Object.defineProperty(globalThis, "window", { configurable: true, value: origWindow });
  }
});

test("streamChat parses data without space and CRLF delimiters", async (t) => {
  mockFetch(
    t,
    () =>
      new Response(
        streamFromChunks(['data:{"type":"token","text":"a"}\r\n\r\ndata: {"type":"token","text":"b"}\n\n']),
        { status: 200 }
      ),
    { withDom: false }
  );
  const events: string[] = [];
  const ac = new AbortController();
  await streamChat(
    [{ role: "user", content: "hi" }],
    "auto",
    "full",
    (e) => {
      if (e.type === "token" && typeof e.text === "string") events.push(e.text);
    },
    ac.signal,
    "s1"
  );
  assert.deepStrictEqual(events, ["a", "b"]);
});

test("SSE buffer drops remainders strictly exceeding 1 MiB and keeps exact limit", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const exactPayload = "a".repeat(1024 * 1024 - 6);
  const exactGot: string[] = [];
  mockFetch(
    t,
    () => new Response(streamFromChunks([`data: ${exactPayload}`, "\n\n"]), { status: 200 }),
    { withDom: false }
  );
  const subExact = connectOverlayEvents("http://127.0.0.1:8765/api/overlay/events", (d) => exactGot.push(d), () => {});
  await settle();
  subExact.close();
  assert.strictEqual(exactGot.length, 1);
  assert.strictEqual(exactGot[0].length, exactPayload.length);

  const overPayload = "b".repeat(1024 * 1024 - 5);
  const overGot: string[] = [];
  mockFetch(
    t,
    () => new Response(streamFromChunks([`data: ${overPayload}`, "\n\n"]), { status: 200 }),
    { withDom: false }
  );
  const subOver = connectOverlayEvents("http://127.0.0.1:8765/api/overlay/events", (d) => overGot.push(d), () => {});
  await settle();
  subOver.close();
  assert.deepStrictEqual(overGot, []);
});

test("SSE EOF skips comment or whitespace tails and aborted tails", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  for (const chunk of [": keepalive", "   "]) {
    const got: string[] = [];
    mockFetch(t, () => new Response(streamFromChunks([chunk]), { status: 200 }), { withDom: false });
    const sub = connectOverlayEvents("http://127.0.0.1:8765/api/overlay/events", (d) => got.push(d), () => {});
    await settle();
    sub.close();
    assert.deepStrictEqual(got, []);
  }

  const abortGot: string[] = [];
  let subRef: { close: () => void } | undefined;
  mockFetch(t, () => new Response(streamFromChunks(["data: one\n\ndata: tail"]), { status: 200 }), { withDom: false });
  subRef = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    (d) => {
      abortGot.push(d);
      if (d === "one") subRef?.close();
    },
    () => {}
  );
  await settle();
  assert.deepStrictEqual(abortGot, ["one"]);
});

test("close() clears active reconnect timer so no retry fires", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let clearedCount = 0;
  const origClear = globalThis.clearTimeout;
  globalThis.clearTimeout = ((id: ReturnType<typeof setTimeout> | undefined) => {
    clearedCount += 1;
    origClear(id);
  }) as typeof clearTimeout;
  try {
    const { calls } = mockFetch(t, () => new Response("err", { status: 500 }), { withDom: false });
    const sub = connectOverlayEvents("http://127.0.0.1:8765/api/overlay/events", () => {}, () => {});
    await settle();
    assert.strictEqual(calls.length, 1);
    sub.close();
    assert.strictEqual(clearedCount, 1);
    t.mock.timers.tick(500);
    await settle();
    assert.strictEqual(calls.length, 1);
  } finally {
    globalThis.clearTimeout = origClear;
  }
});
