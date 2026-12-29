/**
 * Authenticated fetch-based SSE client replacing native EventSource so
 * X-POA-Token can be sent in headers with exponential backoff reconnect.
 */

import { authFetch } from "./auth";

export interface SseSubscription {
  close: () => void;
}

const INITIAL_RETRY_MS = 500;
const MAX_RETRY_MS = 10000;
const MAX_SSE_BUFFER_CHARS = 1024 * 1024;

function extractFrameData(frame: string): string | null {
  const dataLines: string[] = [];
  for (const line of frame.split(/\r\n|\r|\n/)) {
    if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).replace(/^ /, ""));
    }
  }
  return dataLines.length > 0 ? dataLines.join("\n") : null;
}

function splitFramesWithTrailingCr(buffer: string): { frames: string[]; remainder: string } {
  // Hold back a trailing \r in case the next chunk starts with \n (chunked CRLF).
  let pending = "";
  let work = buffer;
  if (work.endsWith("\r")) {
    pending = "\r";
    work = work.slice(0, -1);
  }
  const normalized = work.replace(/\r\n|\r/g, "\n");
  const frames = normalized.split("\n\n");
  const remainder = (frames.pop() ?? "") + pending;
  return { frames, remainder };
}

function flushFrames(
  buffer: string,
  signal: AbortSignal,
  onData: (rawData: string) => void,
  onFrame: () => void
): string {
  const { frames, remainder } = splitFramesWithTrailingCr(buffer);
  for (const frame of frames) {
    if (signal.aborted) break;
    const payload = extractFrameData(frame);
    if (payload !== null) {
      onFrame();
      onData(payload);
    }
  }
  return remainder.length > MAX_SSE_BUFFER_CHARS ? "" : remainder;
}

function flushTail(buffer: string, signal: AbortSignal, onData: (rawData: string) => void, onFrame: () => void): void {
  if (signal.aborted || !buffer.trim()) return;
  const payload = extractFrameData(buffer);
  if (payload !== null) {
    onFrame();
    onData(payload);
  }
}

async function consumeEventStream(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  onData: (rawData: string) => void,
  onFrame: () => void
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const onAbort = () => {
    void reader.cancel().catch(() => {});
  };
  signal.addEventListener("abort", onAbort, { once: true });
  let buffer = "";
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        const finalBuf = buffer.replace(/\r\n|\r/g, "\n");
        flushTail(flushFrames(finalBuf, signal, onData, onFrame), signal, onData, onFrame);
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      buffer = flushFrames(buffer, signal, onData, onFrame);
    }
  } finally {
    signal.removeEventListener("abort", onAbort);
    reader.releaseLock();
  }
}

function isTerminalAuthStatus(status: number): boolean {
  return status === 401 || status === 403;
}

export function connectOverlayEvents(
  url: string,
  onData: (rawData: string) => void,
  onError?: (err: unknown) => void
): SseSubscription {
  const controller = new AbortController();
  let retryMs = INITIAL_RETRY_MS;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;

  const scheduleReconnect = () => {
    if (controller.signal.aborted) return;
    const delay = retryMs;
    retryMs = Math.min(retryMs * 2, MAX_RETRY_MS);
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (!controller.signal.aborted) void connectOnce();
    }, delay);
  };

  const openStreamOnce = async (): Promise<boolean> => {
    const res = await authFetch(url, {
      method: "GET",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal,
      cache: "no-store",
    });
    if (!res.ok || !res.body) {
      if (controller.signal.aborted) return false;
      const httpErr = new Error(`SSE HTTP ${res.status}`);
      onError?.(httpErr);
      return !isTerminalAuthStatus(res.status);
    }
    await consumeEventStream(res.body, controller.signal, onData, () => {
      retryMs = INITIAL_RETRY_MS;
    });
    return true;
  };

  const connectOnce = async () => {
    try {
      const shouldRetry = await openStreamOnce();
      if (!shouldRetry) return;
    } catch (err) {
      if (controller.signal.aborted) return;
      onError?.(err);
    }
    scheduleReconnect();
  };

  void connectOnce();
  return {
    close: () => {
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      controller.abort();
    },
  };
}
