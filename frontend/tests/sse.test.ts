import assert from "node:assert/strict";
import test from "node:test";
import { connectOverlayEvents } from "../src/lib/sse";
import { installDomToken, mockFetch } from "./helpers";

const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

function streamFromChunks(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
}

test("connectOverlayEvents parses chunked CRLF/LF frames, UTF-8 splits, multi-line data, and ignores non-data lines", async (t) => {
  const restoreWindow = installDomToken("sse-tok");
  t.after(() => {
    restoreWindow();
  });

  const enc = new TextEncoder();
  const utf8Split = enc.encode("café");
  const eAcuteFirst = utf8Split.slice(0, 4);
  const eAcuteSecond = utf8Split.slice(4);

  const chunks: Uint8Array[] = [
    enc.encode(": keepalive\r\nevent: ping\r\nid: 7\r\n\r\n"),
    enc.encode("data: first\r"),
    enc.encode("\ndata:  second\r\n\r\ndata:no-space\n\n"),
    enc.encode("data: "),
    eAcuteFirst,
    eAcuteSecond,
    enc.encode("\n\n"),
  ];

  const received: string[] = [];
  const errors: unknown[] = [];

  const { calls } = mockFetch(
    t,
    (_call, index) => {
      if (index === 0) {
        return new Response(streamFromChunks(chunks), {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      return new Response(null, { status: 401 });
    },
    { withDom: false }
  );

  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sub = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    (data) => received.push(data),
    (err) => errors.push(err)
  );
  await settle();
  assert.strictEqual(calls.length, 1);
  t.mock.timers.tick(500);
  await settle();
  sub.close();

  assert.strictEqual(calls[0].init?.method, "GET");
  assert.strictEqual(calls[0].init?.cache, "no-store");
  assert.strictEqual(calls[0].init?.credentials, "omit");
  const headers = new Headers(calls[0].init?.headers);
  assert.strictEqual(headers.get("Accept"), "text/event-stream");
  assert.strictEqual(headers.get("X-POA-Token"), "sse-tok");

  assert.deepStrictEqual(received, ["first\n second", "no-space", "café"]);
  assert.strictEqual(calls.length, 2);
  assert.strictEqual(errors.length, 1);
  assert.strictEqual(String(errors[0]), "Error: SSE HTTP 401");
});

test("connectOverlayEvents stops without retry on 401 and 403", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });

  for (const status of [401, 403]) {
    const errors: unknown[] = [];
    const { calls } = mockFetch(t, () => new Response(null, { status }), { withDom: false });
    const sub = connectOverlayEvents(
      "http://127.0.0.1:8765/api/overlay/events",
      () => {},
      (err) => errors.push(err)
    );
    await settle();
    t.mock.timers.tick(60000);
    await settle();
    sub.close();

    assert.strictEqual(calls.length, 1);
    assert.strictEqual(errors.length, 1);
    assert.strictEqual(String(errors[0]), `Error: SSE HTTP ${status}`);
  }
});

test("connectOverlayEvents treats missing body on 200 and non-OK with body as retryable errors", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });

  const errors: string[] = [];
  const { calls } = mockFetch(
    t,
    (_call, index) => {
      if (index === 0) {
        return new Response(null, { status: 200 });
      }
      if (index === 1) {
        return new Response("err", { status: 500 });
      }
      return new Response(null, { status: 403 });
    },
    { withDom: false }
  );

  const sub = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    () => {},
    (err) => errors.push(String(err))
  );
  await settle();
  assert.strictEqual(calls.length, 1);
  assert.deepStrictEqual(errors, ["Error: SSE HTTP 200", "Error: SSE HTTP 200"]);

  t.mock.timers.tick(500);
  await settle();
  assert.strictEqual(calls.length, 2);
  assert.deepStrictEqual(errors, [
    "Error: SSE HTTP 200",
    "Error: SSE HTTP 200",
    "Error: SSE HTTP 500",
    "Error: SSE HTTP 500",
  ]);

  t.mock.timers.tick(1000);
  await settle();
  assert.strictEqual(calls.length, 3);
  assert.strictEqual(errors[4], "Error: SSE HTTP 403");
  sub.close();
});

test("connectOverlayEvents applies exponential backoff capped at 10000ms and resets to 500ms on 200", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });

  let mode: "fail" | "ok_eof" | "stop" = "fail";
  const errors: string[] = [];

  const { calls } = mockFetch(
    t,
    (_call, index) => {
      if (mode === "ok_eof") {
        mode = "fail";
        return new Response(streamFromChunks([]), { status: 200 });
      }
      if (mode === "stop") {
        return new Response(null, { status: 401 });
      }
      throw new Error(`network fail ${index + 1}`);
    },
    { withDom: false }
  );

  const sub = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    () => {},
    (err) => errors.push(String(err))
  );
  await settle();
  assert.strictEqual(calls.length, 1);

  const delays = [500, 1000, 2000, 4000, 8000, 10000, 10000];
  for (let i = 0; i < delays.length; i += 1) {
    t.mock.timers.tick(delays[i] - 1);
    await settle();
    assert.strictEqual(calls.length, i + 1);
    t.mock.timers.tick(1);
    await settle();
    assert.strictEqual(calls.length, i + 2);
  }
  assert.strictEqual(errors.length, 8);

  mode = "ok_eof";
  t.mock.timers.tick(10000);
  await settle();
  assert.strictEqual(calls.length, 9);

  t.mock.timers.tick(499);
  await settle();
  assert.strictEqual(calls.length, 9);
  t.mock.timers.tick(1);
  await settle();
  assert.strictEqual(calls.length, 10);

  mode = "stop";
  t.mock.timers.tick(999);
  await settle();
  assert.strictEqual(calls.length, 10);
  t.mock.timers.tick(1);
  await settle();
  assert.strictEqual(calls.length, 11);

  t.mock.timers.tick(60000);
  await settle();
  assert.strictEqual(calls.length, 11);
  sub.close();
});

test("close() aborts in-flight fetch, cancels backoff retries, and halts mid-stream reads", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });

  let abortFired = false;
  let fetchErrors = 0;
  const inflight = mockFetch(
    t,
    (call) =>
      new Promise<Response>((_resolve, reject) => {
        call.init?.signal?.addEventListener("abort", () => {
          abortFired = true;
          reject(new DOMException("aborted", "AbortError"));
        });
      }),
    { withDom: false }
  );
  const sub1 = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    () => {},
    () => {
      fetchErrors += 1;
    }
  );
  await settle();
  sub1.close();
  await settle();
  t.mock.timers.tick(60000);
  await settle();
  assert.strictEqual(abortFired, true);
  assert.strictEqual(fetchErrors, 0);
  assert.strictEqual(inflight.calls.length, 1);

  const sleepErrors: string[] = [];
  const retrying = mockFetch(t, () => new Response(null, { status: 503 }), { withDom: false });
  const sub2 = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    () => {},
    (err) => {
      sleepErrors.push(String(err));
    }
  );
  await settle();
  assert.strictEqual(retrying.calls.length, 1);
  assert.deepStrictEqual(sleepErrors, ["Error: SSE HTTP 503", "Error: SSE HTTP 503"]);
  sub2.close();
  t.mock.timers.tick(60000);
  await settle();
  assert.strictEqual(retrying.calls.length, 1);
  assert.deepStrictEqual(sleepErrors, ["Error: SSE HTTP 503", "Error: SSE HTTP 503"]);

  const enc = new TextEncoder();
  const received: string[] = [];
  let streamRef: ReadableStreamDefaultController<Uint8Array> | undefined;
  const streaming = mockFetch(
    t,
    () =>
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            streamRef = controller;
            controller.enqueue(enc.encode("data: first\n\n"));
          },
        }),
        { status: 200 }
      ),
    { withDom: false }
  );
  let sub3: { close: () => void } | undefined;
  sub3 = connectOverlayEvents(
    "http://127.0.0.1:8765/api/overlay/events",
    (d) => {
      received.push(d);
      if (d === "first") {
        sub3?.close();
        streamRef?.enqueue(enc.encode("data: after-close\n\n"));
        streamRef?.close();
      }
    }
  );
  await settle();
  t.mock.timers.tick(60000);
  await settle();
  assert.deepStrictEqual(received, ["first"]);
  assert.strictEqual(streaming.calls.length, 1);
});
