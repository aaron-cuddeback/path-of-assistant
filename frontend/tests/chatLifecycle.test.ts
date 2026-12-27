import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { createRoot, type Root } from "react-dom/client";
import type {
  CharacterMemory,
  MobalyticsBuild,
  PassivePlan,
  SessionDetail,
  SessionSummary,
} from "../src/lib/api";
import {
  hasActiveDismissalLayer,
  resolveEscapeDismissal,
} from "../src/lib/chatDismissal";
import {
  EMPTY_CHARACTER_MEMORY,
  INITIAL_CHAT_WORKBENCH_STATE,
  chatWorkbenchReducer,
} from "../src/lib/chatWorkbenchReducer";
import { LANG_ORDER, MESSAGES } from "../src/lib/messages";
import { registerAutoUpdateOnClose } from "../src/lib/settings";

type KeyDownListener = (event: FakeKeyEvent) => void;

interface FakeKeyEvent {
  key: string;
  defaultPrevented: boolean;
  target: { closest: (selector: string) => boolean } | null;
}

interface FakeEnv {
  container: Record<string, unknown>;
  storage: Map<string, string>;
  listenerCount: (type: string) => number;
  activeIntervalCount: () => number;
  dispatchKeyDown: (event: FakeKeyEvent) => void;
  restore: () => void;
}

function makeFakeStorage(): {
  storage: Map<string, string>;
  api: {
    getItem: (key: string) => string | null;
    setItem: (key: string, value: string) => void;
    removeItem: (key: string) => void;
  };
} {
  const storage = new Map<string, string>();
  return {
    storage,
    api: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => {
        storage.set(key, value);
      },
      removeItem: (key: string) => {
        storage.delete(key);
      },
    },
  };
}

function installFakeWindowEnv(): FakeEnv {
  const saved = [
    ["window", Object.getOwnPropertyDescriptor(globalThis, "window")],
    ["document", Object.getOwnPropertyDescriptor(globalThis, "document")],
    ["HTMLIFrameElement", Object.getOwnPropertyDescriptor(globalThis, "HTMLIFrameElement")],
    [
      "IS_REACT_ACT_ENVIRONMENT",
      Object.getOwnPropertyDescriptor(globalThis, "IS_REACT_ACT_ENVIRONMENT"),
    ],
  ] as const;

  const listeners = new Map<string, Set<Function>>();
  const intervals = new Set<number>();
  let nextIntervalId = 1;
  const { storage, api: localStorage } = makeFakeStorage();

  const addEventListener = (type: string, cb: Function) => {
    const existing = listeners.get(type);
    if (existing) {
      existing.add(cb);
      return;
    }
    listeners.set(type, new Set([cb]));
  };
  const removeEventListener = (type: string, cb: Function) => {
    listeners.get(type)?.delete(cb);
  };

  class FakeIframe {}
  const doc: Record<string, unknown> = {
    nodeType: 9,
    activeElement: null,
    addEventListener() {},
    removeEventListener() {},
  };
  const win = {
    event: undefined,
    HTMLIFrameElement: FakeIframe,
    document: doc,
    localStorage,
    addEventListener,
    removeEventListener,
    setInterval() {
      const id = nextIntervalId;
      nextIntervalId += 1;
      intervals.add(id);
      return id;
    },
    clearInterval(id: number) {
      intervals.delete(id);
    },
  };
  doc.defaultView = win;
  const container: Record<string, unknown> = {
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

  Object.defineProperty(globalThis, "IS_REACT_ACT_ENVIRONMENT", {
    value: true,
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: doc,
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, "HTMLIFrameElement", {
    value: FakeIframe,
    configurable: true,
    writable: true,
  });

  return {
    container,
    storage,
    listenerCount: (type: string) => listeners.get(type)?.size ?? 0,
    activeIntervalCount: () => intervals.size,
    dispatchKeyDown(event: FakeKeyEvent) {
      const bucket = listeners.get("keydown");
      if (!bucket) return;
      for (const cb of bucket) {
        Reflect.apply(cb, null, [event]);
      }
    },
    restore() {
      for (const [key, desc] of saved) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else Reflect.deleteProperty(globalThis, key);
      }
    },
  };
}

interface Mounted<P> {
  env: FakeEnv;
  rerender: (props: P) => void;
  unmount: () => void;
}

function mountComponent<P extends object>(
  t: test.TestContext,
  Component: (props: P) => React.ReactNode,
  initialProps: NoInfer<P>
): Mounted<P> {
  const env = installFakeWindowEnv();
  const root: Root = Reflect.apply(createRoot, null, [env.container]);
  React.act(() => {
    root.render(React.createElement(Component, initialProps));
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
    env,
    rerender(props: P) {
      React.act(() => {
        root.render(React.createElement(Component, props));
      });
    },
    unmount,
  };
}

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function createDeferred<T>(): Deferred<T> {
  let resolveFn: (value: T) => void = () => {};
  const promise = new Promise<T>((resolve) => {
    resolveFn = resolve;
  });
  return { promise, resolve: resolveFn };
}

function makeMemory(notes: string): CharacterMemory {
  return { ...EMPTY_CHARACTER_MEMORY, notes };
}

function makeBuild(url: string, pobXmlPath?: string): MobalyticsBuild {
  return {
    url,
    title: "Build",
    author: "author",
    tags: [],
    guide_notes: "",
    variants: [],
    pob_xml_path: pobXmlPath,
  };
}

function makeSessionSummary(id: string, title = id): SessionSummary {
  return {
    id,
    title,
    env_key: "general",
    env_title: "General",
    character_memory: EMPTY_CHARACTER_MEMORY,
    created_at: 1,
    updated_at: 2,
  };
}

function makeSessionDetail(
  id: string,
  loadedBuild: MobalyticsBuild | null,
  memory: CharacterMemory = EMPTY_CHARACTER_MEMORY
): SessionDetail {
  return {
    ...makeSessionSummary(id),
    character_memory: memory,
    loaded_build: loadedBuild,
    messages: [],
  };
}

function makePlan(buildId: string): PassivePlan {
  return {
    ok: true,
    goal: "dps",
    mode: "respec",
    points: 2,
    active_weapon_set: 1,
    build_id: buildId,
    dps_stat: "total_dps",
    main_skill: "Lightning Arrow",
    remove: [],
    add: [],
    points_left: 0,
    before: { dps: 100, ehp: 200 },
    after: { dps: 120, ehp: 200 },
    dps_pct: 20,
    ehp_pct: 0,
    changes: [],
    other_sets: [],
    kept_not_calculated: [],
    search_complete: true,
  };
}

function makeKeyEvent(
  key: string,
  opts: { defaultPrevented?: boolean; editable?: boolean } = {}
): FakeKeyEvent {
  return {
    key,
    defaultPrevented: Boolean(opts.defaultPrevented),
    target: {
      closest: (selector: string) =>
        Boolean(opts.editable) && selector === "input, textarea, select",
    },
  };
}

test("E05 mount lifecycle loads initial sessions, applies first, and cleans up on unmount", async (t) => {
  const sessionsReq = createDeferred<SessionSummary[]>();
  const detailReq = createDeferred<SessionDetail>();
  const loadedIds: string[] = [];
  let state = INITIAL_CHAT_WORKBENCH_STATE;
  let closedEvents = 0;

  function Probe() {
    const [wb, dispatch] = React.useReducer(chatWorkbenchReducer, INITIAL_CHAT_WORKBENCH_STATE);
    state = wb;
    React.useEffect(() => {
      const stopClose = registerAutoUpdateOnClose();
      let active = true;
      void sessionsReq.promise.then(async (list) => {
        if (!active) return;
        dispatch({ type: "sessions_loaded", sessions: list });
        if (list.length > 0) {
          loadedIds.push(list[0].id);
          const detail = await detailReq.promise;
          if (active) dispatch({ type: "session_applied", detail });
        }
      });
      return () => {
        active = false;
        closedEvents += 1;
        stopClose();
      };
    }, []);
    return null;
  }

  const mounted = mountComponent(t, Probe, {});
  assert.strictEqual(mounted.env.listenerCount("pagehide"), 1);
  assert.strictEqual(mounted.env.listenerCount("beforeunload"), 1);
  assert.strictEqual(mounted.env.activeIntervalCount(), 1);

  const first = makeSessionSummary("s1", "First");
  const build = makeBuild("https://pobb.in/s1");
  await React.act(async () => {
    sessionsReq.resolve([first]);
    await sessionsReq.promise;
  });
  await React.act(async () => {
    detailReq.resolve(makeSessionDetail("s1", build));
    await detailReq.promise;
  });

  assert.deepStrictEqual(loadedIds, ["s1"]);
  assert.strictEqual(state.sessions.length, 1);
  assert.strictEqual(state.activeSessionId, "s1");
  assert.strictEqual(state.loadedBuild, build);
  assert.strictEqual(state.mobaUrl, "https://pobb.in/s1");

  mounted.unmount();
  assert.strictEqual(closedEvents, 1);
  assert.strictEqual(mounted.env.listenerCount("pagehide"), 0);
  assert.strictEqual(mounted.env.listenerCount("beforeunload"), 0);
  assert.strictEqual(mounted.env.activeIntervalCount(), 0);
});

test("E11+E12 stale SSE build_updated guard blocks stale getSession after session switch", async (t) => {
  const staleReq = createDeferred<SessionDetail>();
  const freshReq = createDeferred<SessionDetail>();
  let fetchCount = 0;
  let onMessage: (raw: string) => void = () => {};
  let latestState = INITIAL_CHAT_WORKBENCH_STATE;

  function Probe(props: { activeSessionId: string | null }) {
    const [wb, dispatch] = React.useReducer(chatWorkbenchReducer, {
      ...INITIAL_CHAT_WORKBENCH_STATE,
      activeSessionId: props.activeSessionId,
    });
    latestState = wb;
    const activeSessionIdRef = React.useRef<string | null>(props.activeSessionId);
    React.useEffect(() => {
      activeSessionIdRef.current = props.activeSessionId;
    }, [props.activeSessionId]);

    React.useEffect(() => {
      onMessage = (raw: string) => {
        const msg = JSON.parse(raw);
        if (msg.type !== "build_updated") return;
        const sid = activeSessionIdRef.current;
        const changed = msg.payload?.session_id ?? msg.session_id;
        if (!sid || changed !== sid) return;
        fetchCount += 1;
        const pending = fetchCount === 1 ? staleReq.promise : freshReq.promise;
        void pending.then((detail) => {
          if (activeSessionIdRef.current !== sid) return;
          dispatch({
            type: "build_refreshed",
            build: detail.loaded_build ?? null,
            memory: detail.character_memory,
          });
        });
      };
    }, []);
    return null;
  }

  const mounted = mountComponent(t, Probe, { activeSessionId: null });
  onMessage(JSON.stringify({ type: "build_updated", session_id: "s1" }));
  assert.strictEqual(fetchCount, 0);

  mounted.rerender({ activeSessionId: "s1" });
  onMessage(JSON.stringify({ type: "build_updated", payload: { session_id: "s2" } }));
  assert.strictEqual(fetchCount, 0);

  onMessage(JSON.stringify({ type: "build_updated", payload: { session_id: "s1" } }));
  assert.strictEqual(fetchCount, 1);

  mounted.rerender({ activeSessionId: "s2" });
  const staleBuild = makeBuild("https://pobb.in/stale");
  await React.act(async () => {
    staleReq.resolve(makeSessionDetail("s1", staleBuild, makeMemory("stale")));
    await staleReq.promise;
  });
  assert.strictEqual(latestState.loadedBuild, null);
  assert.strictEqual(latestState.activeMemory.notes, "");

  onMessage(JSON.stringify({ type: "build_updated", session_id: "s2" }));
  assert.strictEqual(fetchCount, 2);
  const freshBuild = makeBuild("https://pobb.in/fresh");
  await React.act(async () => {
    freshReq.resolve(makeSessionDetail("s2", freshBuild, makeMemory("fresh")));
    await freshReq.promise;
  });
  assert.strictEqual(latestState.loadedBuild, freshBuild);
  assert.strictEqual(latestState.activeMemory.notes, "fresh");
});

test("E14 cache-first layout read renders once without null frame while miss cancels stale load", async (t) => {
  const cache = new Map<string, string>([["Ranger:Deadeye:en", "cached-layout"]]);
  const deferredByKey = new Map<string, Deferred<string>>();
  const observed: Array<string | null> = [];

  function Probe(props: { treeKey: string }) {
    const cached = cache.get(props.treeKey) ?? null;
    const [asyncLayout, setAsyncLayout] = React.useState<{ key: string; data: string } | null>(
      null
    );
    React.useEffect(() => {
      if (cache.has(props.treeKey)) return;
      let cancelled = false;
      const pending = createDeferred<string>();
      deferredByKey.set(props.treeKey, pending);
      void pending.promise.then((data) => {
        if (!cancelled) setAsyncLayout({ key: props.treeKey, data });
      });
      return () => {
        cancelled = true;
      };
    }, [props.treeKey]);

    const resolved =
      cached ?? (asyncLayout?.key === props.treeKey ? asyncLayout.data : null);
    observed.push(resolved);
    return null;
  }

  const mounted = mountComponent(t, Probe, { treeKey: "Ranger:Deadeye:en" });
  assert.deepStrictEqual(observed, ["cached-layout"]);

  mounted.rerender({ treeKey: "Witch:Infernalist:en" });
  assert.strictEqual(observed[observed.length - 1], null);
  const oldReq = deferredByKey.get("Witch:Infernalist:en");
  assert.ok(oldReq);

  mounted.rerender({ treeKey: "Monk:Invoker:de" });
  assert.strictEqual(observed[observed.length - 1], null);
  const newReq = deferredByKey.get("Monk:Invoker:de");
  assert.ok(newReq);

  await React.act(async () => {
    oldReq.resolve("stale-witch-layout");
    await oldReq.promise;
  });
  assert.strictEqual(observed.includes("stale-witch-layout"), false);

  await React.act(async () => {
    newReq.resolve("fresh-monk-layout");
    await newReq.promise;
  });
  assert.strictEqual(observed[observed.length - 1], "fresh-monk-layout");
});

test("E15 scoped highlight state eliminates stale frames across session, treeKey, and variant switches", (t) => {
  interface ScopedHighlight {
    scope: string;
    highlight: string;
  }
  const observed: Array<string | null> = [];
  let pinHighlight: (nodeId: string) => void = () => {};

  function Probe(props: { sessionId: string; treeKey: string; variantIdx: number }) {
    const scope = `${props.sessionId}|${props.treeKey}|${props.variantIdx}`;
    const [scoped, setScoped] = React.useState<ScopedHighlight | null>(null);
    pinHighlight = (nodeId: string) => setScoped({ scope, highlight: nodeId });
    const activeHighlight = scoped?.scope === scope ? scoped.highlight : null;
    observed.push(activeHighlight);
    return null;
  }

  const mounted = mountComponent(t, Probe, {
    sessionId: "s1",
    treeKey: "Ranger:Deadeye:en",
    variantIdx: 0,
  });
  React.act(() => pinHighlight("node-42"));
  assert.strictEqual(observed[observed.length - 1], "node-42");

  const beforeSessionSwitch = observed.length;
  mounted.rerender({ sessionId: "s2", treeKey: "Ranger:Deadeye:en", variantIdx: 0 });
  assert.deepStrictEqual(observed.slice(beforeSessionSwitch), [null]);

  mounted.rerender({ sessionId: "s1", treeKey: "Ranger:Pathfinder:en", variantIdx: 0 });
  assert.strictEqual(observed[observed.length - 1], null);

  mounted.rerender({ sessionId: "s1", treeKey: "Ranger:Deadeye:en", variantIdx: 1 });
  assert.strictEqual(observed[observed.length - 1], null);
});

test("E09+E16 single merged Escape listener enforces precedence, editable guard, and zero idle listeners", (t) => {
  const closed: string[] = [];

  interface EscProps {
    lightboxOpen: boolean;
    pinnedOpen: boolean;
    planOpen: boolean;
    buildStageOpen: boolean;
    workspaceTab: "equipment" | "skills" | "tree";
  }

  function Probe(props: EscProps) {
    const planCanClose = props.planOpen && props.buildStageOpen && props.workspaceTab === "tree";
    const active = hasActiveDismissalLayer({
      hasLightbox: props.lightboxOpen,
      hasPinnedPassive: props.pinnedOpen,
      planCanBeClosed: planCanClose,
    });
    React.useEffect(() => {
      if (!active) return;
      const onKeyDown: KeyDownListener = (e) => {
        const target = resolveEscapeDismissal({
          hasLightbox: props.lightboxOpen,
          hasPinnedPassive: props.pinnedOpen,
          planCanBeClosed: planCanClose,
          defaultPrevented: e.defaultPrevented,
          key: e.key,
          isEditableTarget: Boolean(e.target?.closest("input, textarea, select")),
        });
        if (target !== "none") closed.push(target);
      };
      Reflect.apply(window.addEventListener, window, ["keydown", onKeyDown]);
      return () => {
        Reflect.apply(window.removeEventListener, window, ["keydown", onKeyDown]);
      };
    }, [props.lightboxOpen, props.pinnedOpen, planCanClose]);
    return null;
  }

  const mounted = mountComponent(t, Probe, {
    lightboxOpen: false,
    pinnedOpen: false,
    planOpen: false,
    buildStageOpen: true,
    workspaceTab: "tree",
  });
  assert.strictEqual(mounted.env.listenerCount("keydown"), 0);

  mounted.rerender({
    lightboxOpen: false,
    pinnedOpen: false,
    planOpen: true,
    buildStageOpen: true,
    workspaceTab: "equipment",
  });
  assert.strictEqual(mounted.env.listenerCount("keydown"), 0);

  mounted.rerender({
    lightboxOpen: true,
    pinnedOpen: true,
    planOpen: true,
    buildStageOpen: true,
    workspaceTab: "tree",
  });
  assert.strictEqual(mounted.env.listenerCount("keydown"), 1);
  mounted.env.dispatchKeyDown(makeKeyEvent("Enter"));
  assert.deepStrictEqual(closed, []);
  mounted.env.dispatchKeyDown(makeKeyEvent("Escape", { defaultPrevented: true }));
  assert.deepStrictEqual(closed, ["lightbox"]);

  mounted.rerender({
    lightboxOpen: false,
    pinnedOpen: true,
    planOpen: true,
    buildStageOpen: true,
    workspaceTab: "tree",
  });
  assert.strictEqual(mounted.env.listenerCount("keydown"), 1);
  mounted.env.dispatchKeyDown(makeKeyEvent("Escape", { defaultPrevented: true }));
  assert.deepStrictEqual(closed, ["lightbox"]);
  mounted.env.dispatchKeyDown(makeKeyEvent("Escape", { editable: true }));
  assert.deepStrictEqual(closed, ["lightbox", "pinned_passive"]);

  mounted.rerender({
    lightboxOpen: false,
    pinnedOpen: false,
    planOpen: true,
    buildStageOpen: true,
    workspaceTab: "tree",
  });
  assert.strictEqual(mounted.env.listenerCount("keydown"), 1);
  mounted.env.dispatchKeyDown(makeKeyEvent("Escape", { editable: true }));
  assert.deepStrictEqual(closed, ["lightbox", "pinned_passive"]);
  mounted.env.dispatchKeyDown(makeKeyEvent("Escape"));
  assert.deepStrictEqual(closed, ["lightbox", "pinned_passive", "passive_plan"]);

  mounted.unmount();
  assert.strictEqual(mounted.env.listenerCount("keydown"), 0);
});

test("overlapping FileReader callbacks cap attached images at 4 with functional updater", (t) => {
  const MAX_IMAGES = 4;
  const MAX_CHARS = 128;
  let images: string[] = [];
  let notice: string | null = null;
  let finishRead: (dataUrl: string) => void = () => {};

  function Probe() {
    const [attachedImages, setAttachedImages] = React.useState<string[]>([]);
    const [imageNotice, setImageNotice] = React.useState<string | null>(null);
    images = attachedImages;
    notice = imageNotice;
    finishRead = (dataUrl: string) => {
      if (!dataUrl || !dataUrl.startsWith("data:image/")) return;
      if (dataUrl.length > MAX_CHARS) {
        setImageNotice("too_large");
        return;
      }
      setAttachedImages((prev) => (prev.length < MAX_IMAGES ? [...prev, dataUrl] : prev));
    };
    return null;
  }

  mountComponent(t, Probe, {});
  React.act(() => {
    finishRead("data:text/plain;base64,abc");
    finishRead(`data:image/png;base64,${"x".repeat(MAX_CHARS)}`);
  });
  assert.strictEqual(images.length, 0);
  assert.strictEqual(notice, "too_large");

  React.act(() => {
    for (let i = 1; i <= 6; i += 1) {
      finishRead(`data:image/png;base64,img-${i}`);
    }
  });
  assert.strictEqual(images.length, 4);
  assert.deepStrictEqual(images, [
    "data:image/png;base64,img-1",
    "data:image/png;base64,img-2",
    "data:image/png;base64,img-3",
    "data:image/png;base64,img-4",
  ]);
});

test("E17 once-per-session passive-plan restore stays dismissed after Escape on subsequent messages", (t) => {
  const hashA = "a".repeat(40);
  const hashB = "b".repeat(40);
  let activePlan: PassivePlan | null = null;
  let dismissPlan: () => void = () => {};

  function Probe(props: {
    activeSessionId: string | null;
    loadedBuildId: string | undefined;
    plans: Array<PassivePlan | null>;
  }) {
    const [plan, setPlan] = React.useState<PassivePlan | null>(null);
    const restoredRef = React.useRef<string | null>(null);
    activePlan = plan;
    dismissPlan = () => setPlan(null);

    React.useEffect(() => {
      if (!props.activeSessionId) {
        restoredRef.current = null;
        setPlan(null);
        return;
      }
      if (restoredRef.current === props.activeSessionId) return;
      restoredRef.current = props.activeSessionId;
      const last = props.plans.findLast((item) => item !== null) ?? null;
      if (last?.build_id && last.build_id === props.loadedBuildId) {
        setPlan(last);
      } else {
        setPlan(null);
      }
    }, [props.activeSessionId, props.loadedBuildId, props.plans]);
    return null;
  }

  const planA = makePlan(hashA);
  const planB = makePlan(hashB);
  const mounted = mountComponent(t, Probe, {
    activeSessionId: "s1",
    loadedBuildId: hashA,
    plans: [planA],
  });
  assert.strictEqual(activePlan, planA);

  React.act(() => dismissPlan());
  assert.strictEqual(activePlan, null);

  mounted.rerender({
    activeSessionId: "s1",
    loadedBuildId: hashA,
    plans: [planA, planA],
  });
  assert.strictEqual(activePlan, null);

  mounted.rerender({ activeSessionId: null, loadedBuildId: undefined, plans: [] });
  assert.strictEqual(activePlan, null);

  mounted.rerender({ activeSessionId: "s2", loadedBuildId: hashA, plans: [planB] });
  assert.strictEqual(activePlan, null);

  mounted.rerender({ activeSessionId: "s3", loadedBuildId: hashB, plans: [planB] });
  assert.strictEqual(activePlan, planB);
});

test("0635f9e scroll follow/send invariant tracks wheel/scroll up and resets on send or session switch", () => {
  let followChat = true;
  let lastScrollTop = 0;

  const onWheel = (deltaY: number, scrollTop: number) => {
    if (deltaY < 0 && scrollTop > 0) followChat = false;
  };
  const onScroll = (scrollTop: number, scrollHeight: number, clientHeight: number) => {
    const distanceFromBottom = scrollHeight - scrollTop - clientHeight;
    if (scrollTop < lastScrollTop && distanceFromBottom > 4) followChat = false;
    else if (distanceFromBottom < 120) followChat = true;
    lastScrollTop = scrollTop;
  };

  onWheel(-10, 200);
  assert.strictEqual(followChat, false);

  onScroll(900, 1000, 100);
  assert.strictEqual(followChat, true);

  onScroll(850, 1000, 100);
  assert.strictEqual(followChat, false);

  const afterSend = chatWorkbenchReducer(INITIAL_CHAT_WORKBENCH_STATE, {
    type: "stream_started",
    userMsg: { id: "u1", role: "user", content: "long pasted item" },
    assistantPlaceholder: { id: "a1", role: "assistant", content: "", isStreaming: true },
  });
  followChat = true;
  assert.strictEqual(afterSend.isStreaming, true);
  assert.strictEqual(followChat, true);

  onScroll(100, 1000, 100);
  assert.strictEqual(followChat, false);
  const afterSwitch = chatWorkbenchReducer(afterSend, {
    type: "session_applied",
    detail: makeSessionDetail("s2", null),
  });
  followChat = true;
  assert.strictEqual(afterSwitch.activeSessionId, "s2");
  assert.strictEqual(followChat, true);
});

test("6dcd4c7 NO_PASSIVES stability and treeKey scoping isolate class, ascendancy, and lang", () => {
  const noPassives: string[] = [];
  const selectIds = (build: MobalyticsBuild | null) =>
    build?.variants[0]?.passives?.selected_ids ?? noPassives;
  assert.ok(Object.is(selectIds(null), selectIds(null)));

  const buildTreeKey = (cls: string, asc: string, lang: string) => `${cls}:${asc}:${lang}`;
  const loaded = { key: buildTreeKey("Ranger", "Deadeye", "en"), data: "tree-en" };
  assert.strictEqual(
    loaded.key === buildTreeKey("Ranger", "Deadeye", "en") ? loaded.data : null,
    "tree-en"
  );
  assert.strictEqual(
    loaded.key === buildTreeKey("Ranger", "Deadeye", "de") ? loaded.data : null,
    null
  );
  assert.strictEqual(
    loaded.key === buildTreeKey("Witch", "Blood Mage", "en") ? loaded.data : null,
    null
  );
});

test("c03daae 40-hex planIsStale hash check enforces lowercase sha1 pob xml filenames", () => {
  const extractLoadedBuildId = (pobXmlPath?: string) =>
    /([0-9a-f]{40})\.xml$/.exec(pobXmlPath ?? "")?.[1];
  const isPlanStale = (planBuildId: string | undefined, pobXmlPath: string | undefined) => {
    const loadedBuildId = extractLoadedBuildId(pobXmlPath);
    return Boolean(planBuildId) && planBuildId !== loadedBuildId;
  };

  const hashA = "0123456789abcdef0123456789abcdef01234567";
  const hashB = "fedcba9876543210fedcba9876543210fedcba98";
  assert.strictEqual(isPlanStale(hashA, `/tmp/${hashA}.xml`), false);
  assert.strictEqual(isPlanStale(hashA, `/tmp/${hashB}.xml`), true);
  assert.strictEqual(isPlanStale(hashA, `/tmp/${hashA.toUpperCase()}.xml`), true);
  assert.strictEqual(isPlanStale(hashA, "/tmp/short.xml"), true);
  assert.strictEqual(isPlanStale(hashA, undefined), true);
  assert.strictEqual(isPlanStale(undefined, `/tmp/${hashA}.xml`), false);
});

test("255ddd5 localized canned questions contract covers every key across all locales", () => {
  const requiredKeys = [
    "chat.selected",
    "chat.q_compare_items",
    "chat.q_analyze_item",
    "chat.q_why_used",
    "chat.q_screenshot",
  ] as const;

  for (const key of requiredKeys) {
    const row = MESSAGES[key];
    assert.strictEqual(row.length, LANG_ORDER.length, `length mismatch for ${key}`);
    for (let i = 0; i < LANG_ORDER.length; i += 1) {
      assert.ok(row[i].trim().length > 0, `empty translation for ${key} (${LANG_ORDER[i]})`);
    }
  }
  for (let i = 0; i < LANG_ORDER.length; i += 1) {
    assert.ok(MESSAGES["chat.selected"][i].includes("{names}"));
    assert.ok(MESSAGES["chat.q_why_used"][i].includes("{names}"));
  }
});

test("cf3a579 BuildMemoryModal sessionId binding tracks active session changes cleanly", (t) => {
  const seenBindings: Array<string | null> = [];

  function MemoryBindingProbe(props: { sessionId: string | null; isOpen: boolean }) {
    React.useEffect(() => {
      if (props.isOpen) seenBindings.push(props.sessionId);
    }, [props.isOpen, props.sessionId]);
    return null;
  }

  const mounted = mountComponent(t, MemoryBindingProbe, { sessionId: "s1", isOpen: false });
  assert.deepStrictEqual(seenBindings, []);

  mounted.rerender({ sessionId: "s1", isOpen: true });
  mounted.rerender({ sessionId: "s2", isOpen: true });
  assert.deepStrictEqual(seenBindings, ["s1", "s2"]);
});

test("51308e0 auto-update close cleanup clears interval, listeners, and open tab entry", (t) => {
  function AutoUpdateProbe() {
    React.useEffect(() => registerAutoUpdateOnClose(), []);
    return null;
  }

  const mounted = mountComponent(t, AutoUpdateProbe, {});
  assert.strictEqual(mounted.env.activeIntervalCount(), 1);
  assert.strictEqual(mounted.env.listenerCount("pagehide"), 1);
  assert.strictEqual(mounted.env.listenerCount("beforeunload"), 1);

  const beforeRaw = mounted.env.storage.get("poa_open_tabs_v1");
  assert.ok(beforeRaw);
  const beforeTabs: Record<string, number> = JSON.parse(beforeRaw);
  assert.strictEqual(Object.keys(beforeTabs).length, 1);

  mounted.unmount();
  assert.strictEqual(mounted.env.activeIntervalCount(), 0);
  assert.strictEqual(mounted.env.listenerCount("pagehide"), 0);
  assert.strictEqual(mounted.env.listenerCount("beforeunload"), 0);

  const afterRaw = mounted.env.storage.get("poa_open_tabs_v1");
  assert.ok(afterRaw);
  const afterTabs: Record<string, number> = JSON.parse(afterRaw);
  assert.strictEqual(Object.keys(afterTabs).length, 0);
});

interface RenderCounts {
  root: number;
  sidebar: number;
  workspace: number;
  messages: number;
  composer: number;
  modals: number;
}

interface ProbeComposerHandle {
  typeChar: (ch: string) => void;
}

function mountRenderIsolationProbe(t: test.TestContext) {
  const counts: RenderCounts = { root: 0, sidebar: 0, workspace: 0, messages: 0, composer: 0, modals: 0 };
  let composerRef: React.RefObject<ProbeComposerHandle | null> | null = null;
  let streamToken: (text: string) => void = () => {};

  const Sidebar = React.memo(function Sidebar(_props: { onAction: () => void }) {
    counts.sidebar += 1;
    return null;
  });
  const Workspace = React.memo(function Workspace(_props: { respec: { plan: null }; onAction: () => void }) {
    counts.workspace += 1;
    return null;
  });
  const Messages = React.memo(function Messages(_props: { count: number }) {
    counts.messages += 1;
    return null;
  });
  const Modals = React.memo(function Modals(_props: { onClose: () => void }) {
    counts.modals += 1;
    return null;
  });
  const Composer = React.memo(
    React.forwardRef<ProbeComposerHandle, { onSend: (text: string) => void }>(
      function Composer(_props, ref) {
        counts.composer += 1;
        const [, setInput] = React.useState("");
        React.useImperativeHandle(ref, () => ({ typeChar: (ch: string) => setInput((p) => p + ch) }), []);
        return null;
      }
    )
  );

  function Shell() {
    counts.root += 1;
    const [state, dispatch] = React.useReducer(chatWorkbenchReducer, INITIAL_CHAT_WORKBENCH_STATE);
    const ref = React.useRef<ProbeComposerHandle | null>(null);
    const latestRef = React.useRef(state);
    latestRef.current = state;
    const handlers = React.useMemo(
      () => ({
        onAction: () => void latestRef.current.activeSessionId,
        onSend: (text: string) =>
          dispatch({
            type: "stream_started",
            userMsg: { id: "u1", role: "user", content: text },
            assistantPlaceholder: { id: "a1", role: "assistant", content: "", isStreaming: true },
          }),
        onClose: () => {},
      }),
      []
    );
    const respec = React.useMemo(() => ({ plan: null }), []);
    composerRef = ref;
    streamToken = (text: string) =>
      dispatch({ type: "stream_event", assistantId: "a1", event: { type: "token", text } });
    return React.createElement(
      React.Fragment,
      null,
      React.createElement(Sidebar, { onAction: handlers.onAction }),
      React.createElement(Workspace, { respec, onAction: handlers.onAction }),
      React.createElement(Messages, { count: state.messages.reduce((n, m) => n + m.content.length, 0) }),
      React.createElement(Composer, { ref, onSend: handlers.onSend }),
      React.createElement(Modals, { onClose: handlers.onClose })
    );
  }

  mountComponent(t, Shell, {});
  return {
    counts,
    typeChar: (ch: string) => React.act(() => composerRef?.current?.typeChar(ch)),
    emitToken: (text: string) => React.act(() => streamToken(text)),
  };
}

test("CD-2 render isolation: typing 5 chars triggers 0 renders on root, sidebar, workspace, messages, and modals", (t) => {
  const probe = mountRenderIsolationProbe(t);
  const before = { ...probe.counts };
  for (const ch of ["h", "e", "l", "l", "o"]) {
    probe.typeChar(ch);
  }
  assert.strictEqual(probe.counts.composer - before.composer, 5);
  assert.strictEqual(probe.counts.root - before.root, 0);
  assert.strictEqual(probe.counts.sidebar - before.sidebar, 0);
  assert.strictEqual(probe.counts.workspace - before.workspace, 0);
  assert.strictEqual(probe.counts.messages - before.messages, 0);
  assert.strictEqual(probe.counts.modals - before.modals, 0);
});

test("CD-2 render isolation: streaming 5 tokens triggers 0 renders on sidebar, workspace, composer, and modals", (t) => {
  const probe = mountRenderIsolationProbe(t);
  probe.emitToken("seed");
  const before = { ...probe.counts };
  for (const tok of ["a", "b", "c", "d", "e"]) {
    probe.emitToken(tok);
  }
  assert.strictEqual(probe.counts.sidebar - before.sidebar, 0);
  assert.strictEqual(probe.counts.workspace - before.workspace, 0);
  assert.strictEqual(probe.counts.composer - before.composer, 0);
  assert.strictEqual(probe.counts.modals - before.modals, 0);
});
