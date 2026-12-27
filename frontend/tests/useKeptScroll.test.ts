import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { createRoot, type Root } from "react-dom/client";
import { useKeptScroll } from "../src/lib/useKeptScroll";

interface ScrollBox {
  scrollTop: number;
  scrollHeight: number;
  clientWidth: number;
  clientHeight: number;
  removedListeners: number;
  addEventListener: (type: string, cb: () => void) => void;
  removeEventListener: (type: string, cb: () => void) => void;
  emitScroll: () => void;
}

function makeScrollBox(init: {
  scrollTop?: number;
  scrollHeight?: number;
  clientWidth?: number;
  clientHeight?: number;
} = {}): ScrollBox {
  const listeners = new Set<() => void>();
  const box: ScrollBox = {
    scrollTop: init.scrollTop ?? 0,
    scrollHeight: init.scrollHeight ?? 500,
    clientWidth: init.clientWidth ?? 300,
    clientHeight: init.clientHeight ?? 100,
    removedListeners: 0,
    addEventListener(type: string, cb: () => void) {
      if (type === "scroll") listeners.add(cb);
    },
    removeEventListener(type: string, cb: () => void) {
      if (type === "scroll" && listeners.delete(cb)) {
        box.removedListeners += 1;
      }
    },
    emitScroll() {
      for (const cb of listeners) cb();
    },
  };
  return box;
}

function attachScrollBox(
  hook: ReturnType<typeof useKeptScroll>,
  box: ScrollBox | null
): (() => void) | undefined {
  return Reflect.apply(hook.attach, null, [box]);
}

interface MountedHook {
  latest: () => ReturnType<typeof useKeptScroll>;
  rerender: (content: unknown) => void;
  triggerResize: () => void;
  disconnectedCount: () => number;
  unmount: () => void;
}

function installFakeReactDom(resizeCallbacks: Set<() => void>, onDisconnect: () => void) {
  const saved = [
    ["window", Object.getOwnPropertyDescriptor(globalThis, "window")],
    ["document", Object.getOwnPropertyDescriptor(globalThis, "document")],
    ["HTMLIFrameElement", Object.getOwnPropertyDescriptor(globalThis, "HTMLIFrameElement")],
    ["ResizeObserver", Object.getOwnPropertyDescriptor(globalThis, "ResizeObserver")],
    ["IS_REACT_ACT_ENVIRONMENT", Object.getOwnPropertyDescriptor(globalThis, "IS_REACT_ACT_ENVIRONMENT")],
  ] as const;

  class FakeResizeObserver {
    private readonly cb: () => void;
    constructor(cb: () => void) {
      this.cb = cb;
    }
    observe() {
      resizeCallbacks.add(this.cb);
    }
    disconnect() {
      if (resizeCallbacks.delete(this.cb)) onDisconnect();
    }
  }
  class FakeIframe {}
  const doc: Record<string, unknown> = {
    nodeType: 9,
    activeElement: null,
    addEventListener() {},
    removeEventListener() {},
  };
  const win = { event: undefined, HTMLIFrameElement: FakeIframe, document: doc };
  doc.defaultView = win;
  const container = {
    nodeType: 1,
    tagName: "DIV",
    namespaceURI: "http://www.w3.org/1999/xhtml",
    ownerDocument: doc,
    firstChild: null,
    appendChild() {},
    removeChild() {},
    addEventListener() {},
    removeEventListener() {},
  };
  doc.documentElement = container;

  Object.defineProperty(globalThis, "IS_REACT_ACT_ENVIRONMENT", { value: true, configurable: true, writable: true });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "HTMLIFrameElement", { value: FakeIframe, configurable: true, writable: true });
  Object.defineProperty(globalThis, "ResizeObserver", { value: FakeResizeObserver, configurable: true, writable: true });

  return {
    container,
    restore() {
      for (const [key, desc] of saved) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else Reflect.deleteProperty(globalThis, key);
      }
    },
  };
}

function mountKeptScroll(t: test.TestContext, initialContent: unknown): MountedHook {
  const resizeCallbacks = new Set<() => void>();
  let disconnected = 0;
  const env = installFakeReactDom(resizeCallbacks, () => {
    disconnected += 1;
  });

  let current: ReturnType<typeof useKeptScroll> | null = null;
  function Probe(props: { content: unknown }) {
    current = useKeptScroll(props.content);
    return null;
  }

  const root: Root = Reflect.apply(createRoot, null, [env.container]);
  React.act(() => {
    root.render(React.createElement(Probe, { content: initialContent }));
  });

  let unmounted = false;
  const unmount = () => {
    if (unmounted) return;
    unmounted = true;
    React.act(() => {
      root.unmount();
    });
    env.restore();
  };
  t.after(unmount);

  return {
    latest() {
      if (!current) throw new Error("hook not mounted");
      return current;
    },
    rerender(content: unknown) {
      React.act(() => {
        root.render(React.createElement(Probe, { content }));
      });
    },
    triggerResize() {
      for (const cb of resizeCallbacks) cb();
    },
    disconnectedCount: () => disconnected,
    unmount,
  };
}

test("useKeptScroll jumps to end on initial attach and follows content updates within 2px tolerance", (t) => {
  const h = mountKeptScroll(t, "v1");
  assert.strictEqual(attachScrollBox(h.latest(), null), undefined);

  const box = makeScrollBox({ scrollHeight: 500, clientHeight: 100 });
  const detach = attachScrollBox(h.latest(), box);
  assert.strictEqual(box.scrollTop, 500);

  box.scrollTop = 498;
  box.scrollHeight = 720;
  h.rerender("v2");
  assert.strictEqual(box.scrollTop, 720);

  box.scrollTop = 717;
  box.scrollHeight = 900;
  h.rerender("v3");
  assert.strictEqual(box.scrollTop, 717);

  detach?.();
  assert.strictEqual(box.removedListeners, 1);
  assert.strictEqual(h.disconnectedCount(), 1);
});

test("useKeptScroll preserves mid-scroll offset across detach/reattach and respects 40px end gap", (t) => {
  const h = mountKeptScroll(t, 1);
  const first = makeScrollBox({ scrollHeight: 500, clientHeight: 100 });
  const detachFirst = attachScrollBox(h.latest(), first);

  first.scrollTop = 359;
  first.emitScroll();
  detachFirst?.();

  const second = makeScrollBox({ scrollHeight: 800, clientHeight: 100 });
  const detachSecond = attachScrollBox(h.latest(), second);
  assert.strictEqual(second.scrollTop, 359);

  second.scrollHeight = 950;
  h.rerender(2);
  assert.strictEqual(second.scrollTop, 359);

  second.scrollTop = 810;
  second.emitScroll();
  second.scrollHeight = 1100;
  h.rerender(3);
  assert.strictEqual(second.scrollTop, 1100);
  detachSecond?.();
});

test("useKeptScroll ignores resize-induced scroll jitter and follow() jumps back to the end", (t) => {
  const h = mountKeptScroll(t, "a");
  const box = makeScrollBox({ scrollHeight: 600, clientWidth: 300, clientHeight: 100 });
  attachScrollBox(h.latest(), box);

  box.scrollTop = 180;
  box.emitScroll();

  box.clientHeight = 220;
  box.scrollTop = 40;
  box.emitScroll();
  h.triggerResize();
  assert.strictEqual(box.scrollTop, 180);

  box.clientWidth = 420;
  box.scrollTop = 10;
  box.emitScroll();
  h.triggerResize();
  assert.strictEqual(box.scrollTop, 180);

  h.latest().follow();
  box.scrollHeight = 750;
  h.rerender("b");
  assert.strictEqual(box.scrollTop, 750);
});
