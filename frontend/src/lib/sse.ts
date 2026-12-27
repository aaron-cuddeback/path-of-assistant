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

function extractFrameData(frame: string): string | null {
  const dataLines: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).replace(/^ /, ""));
    }
  }
  return dataLines.length > 0 ? dataLines.join("\n") : null;
}

function flushFrames(buffer: string, onData: (rawData: string) => void): string {
  const frames = buffer.split(/\r?\n\r?\n/);
  const remainder = frames.pop() ?? "";
  for (const frame of frames) {
    const payload = extractFrameData(frame);
    if (payload !== null) {
      onData(payload);
    }
  }
  return remainder;
}

async function consumeEventStream(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  onData: (rawData: string) => void
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (!signal.aborted) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = flushFrames(buffer, onData);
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

  const scheduleReconnect = () => {
    const delay = retryMs;
    retryMs = Math.min(retryMs * 2, MAX_RETRY_MS);
    setTimeout(() => {
      if (!controller.signal.aborted) {
        void connectOnce();
      }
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
      const httpErr = new Error(`SSE HTTP ${res.status}`);
      onError?.(httpErr);
      if (isTerminalAuthStatus(res.status)) return false;
      throw httpErr;
    }
    retryMs = INITIAL_RETRY_MS;
    await consumeEventStream(res.body, controller.signal, onData);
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
      controller.abort();
    },
  };
}
