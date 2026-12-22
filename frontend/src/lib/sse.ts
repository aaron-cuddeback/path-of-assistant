/**
 * Authenticated fetch-based SSE client replacing native EventSource so
 * X-POA-Token can be sent in headers with exponential backoff reconnect.
 */

import { authFetch } from "./auth";

export interface SseSubscription {
  close: () => void;
}

export function connectOverlayEvents(
  url: string,
  onData: (rawData: string) => void,
  onError?: (err: unknown) => void
): SseSubscription {
  const controller = new AbortController();
  let stopped = false;
  let retryMs = 500;

  const loop = async () => {
    while (!stopped && !controller.signal.aborted) {
      try {
        const res = await authFetch(url, {
          method: "GET",
          headers: { Accept: "text/event-stream" },
          signal: controller.signal,
          cache: "no-store",
        });
        if (!res.ok || !res.body) {
          onError?.(new Error(`SSE HTTP ${res.status}`));
          if (res.status === 401 || res.status === 403) {
            return;
          }
          throw new Error(`SSE HTTP ${res.status}`);
        }
        retryMs = 500;
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (!stopped && !controller.signal.aborted) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split(/\r?\n\r?\n/);
          buffer = frames.pop() ?? "";
          for (const frame of frames) {
            const dataLines: string[] = [];
            for (const line of frame.split(/\r?\n/)) {
              if (line.startsWith("data:")) {
                dataLines.push(line.slice(5).replace(/^ /, ""));
              }
            }
            if (dataLines.length > 0) {
              onData(dataLines.join("\n"));
            }
          }
        }
      } catch (err) {
        if (stopped || controller.signal.aborted) return;
        onError?.(err);
      }
      if (stopped || controller.signal.aborted) return;
      await new Promise((resolve) => setTimeout(resolve, retryMs));
      retryMs = Math.min(retryMs * 2, 10000);
    }
  };

  void loop();
  return {
    close: () => {
      stopped = true;
      controller.abort();
    },
  };
}
