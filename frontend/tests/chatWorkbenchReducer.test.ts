import assert from "node:assert/strict";
import test from "node:test";
import type {
  CharacterMemory,
  ChatComparison,
  MobalyticsBuild,
  PassivePlan,
  SessionDetail,
  SessionSummary,
  StoredMessage,
} from "../src/lib/api";
import {
  CHAT_MESSAGE_WINDOW_SIZE,
  type ChatUIMessage,
  type ChatWorkbenchState,
  EMPTY_CHARACTER_MEMORY,
  INITIAL_CHAT_WORKBENCH_STATE,
  applyStreamEventToChatMessage,
  chatWorkbenchReducer,
  normalizeChatEnvTitle,
  storedMessageToChatUIMessage,
} from "../src/lib/chatWorkbenchReducer";

function makeMemory(overrides: Partial<CharacterMemory> = {}): CharacterMemory {
  return {
    ...EMPTY_CHARACTER_MEMORY,
    class_name: "Ranger",
    ascendancy: "Deadeye",
    level_or_stage: "92",
    main_skills: ["Lightning Arrow"],
    notes: "cap cold res",
    ...overrides,
  };
}

function makeSessionSummary(overrides: Partial<SessionSummary> = {}): SessionSummary {
  return {
    id: "s1",
    title: "Session 1",
    env_key: "env-1",
    env_title: "Deadeye LA",
    character_memory: makeMemory(),
    created_at: 100,
    updated_at: 200,
    ...overrides,
  };
}

function makeStoredMessage(overrides: Partial<StoredMessage> = {}): StoredMessage {
  return {
    id: "m1",
    role: "assistant",
    content: "hello",
    sources: [],
    created_at: 1,
    ...overrides,
  };
}

function makeSessionDetail(overrides: Partial<SessionDetail> = {}): SessionDetail {
  return {
    ...makeSessionSummary(),
    messages: [makeStoredMessage()],
    loaded_build: null,
    ...overrides,
  };
}

function makeBuild(overrides: Partial<MobalyticsBuild> = {}): MobalyticsBuild {
  return {
    url: "https://pobb.in/abc",
    title: "LA Deadeye",
    author: "tester",
    tags: ["bow"],
    guide_notes: "notes",
    variants: [],
    ...overrides,
  };
}

function makePlan(buildId = "a".repeat(40)): PassivePlan {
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

function makeComparison(): ChatComparison {
  return {
    raw_text: "Rarity: Rare\nBow",
    comparison: {
      verdict: "upgrade",
      matched_slot: "Weapon 1",
      matched_slot_label: "Weapon 1",
      available_slots: [{ slot: "Weapon 1", label: "Weapon 1" }],
      candidate: { name: "Bow B", rarity: "Rare" },
      equipped: null,
      deltas: {},
      resistance_impact: [],
      warnings: [],
      summary: "Bow B is better",
    },
  };
}

function makeState(overrides: Partial<ChatWorkbenchState> = {}): ChatWorkbenchState {
  return { ...INITIAL_CHAT_WORKBENCH_STATE, ...overrides };
}

function makeMessage(overrides: Partial<ChatUIMessage> = {}): ChatUIMessage {
  return {
    id: "a1",
    role: "assistant",
    content: "",
    ...overrides,
  };
}

function withoutProps<T extends object>(value: T, keys: readonly (keyof T)[]): T {
  const copy: T = { ...value };
  for (const key of keys) {
    Reflect.deleteProperty(copy, key);
  }
  return copy;
}

test("constants and initial state match workbench defaults", () => {
  assert.strictEqual(CHAT_MESSAGE_WINDOW_SIZE, 60);
  assert.deepStrictEqual(EMPTY_CHARACTER_MEMORY, {
    class_name: "",
    ascendancy: "",
    level_or_stage: "",
    main_skills: [],
    equipped_items: [],
    passive_nodes: [],
    notes: "",
  });
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeSessionId, null);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeEnvKey, "general");
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeEnvTitle, "General");
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeTitle, "New Build Session");
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeMemory, EMPTY_CHARACTER_MEMORY);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.loadedBuild, null);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.activeVariantIdx, 0);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.mobaUrl, "");
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.mobaError, null);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.overlayStatus, null);
  assert.deepStrictEqual(INITIAL_CHAT_WORKBENCH_STATE.sessions, []);
  assert.deepStrictEqual(INITIAL_CHAT_WORKBENCH_STATE.messages, []);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.visibleCount, 60);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.isStreaming, false);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.mobaLoading, false);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.overlayLaunching, false);
  assert.strictEqual(INITIAL_CHAT_WORKBENCH_STATE.undoingLocal, false);
});

test("normalizeChatEnvTitle maps missing and legacy Turkish label to General", () => {
  assert.strictEqual(normalizeChatEnvTitle(), "General");
  assert.strictEqual(normalizeChatEnvTitle(""), "General");
  assert.strictEqual(normalizeChatEnvTitle("Genel / Serbest"), "General");
  assert.strictEqual(normalizeChatEnvTitle("Deadeye LA"), "Deadeye LA");
});

test("storedMessageToChatUIMessage converts fields and defaults optional arrays", () => {
  const plan = makePlan();
  const cmp = makeComparison();
  const source = { title: "Wiki", url: "https://poe2wiki.net", domain: "poe2wiki.net" };

  const minimalInput: StoredMessage = withoutProps(
    {
      id: "m0",
      role: "user",
      content: "hi",
      sources: [],
      created_at: 1,
    },
    ["sources"]
  );
  const minimal = storedMessageToChatUIMessage(minimalInput);
  assert.deepStrictEqual(minimal, {
    id: "m0",
    role: "user",
    content: "hi",
    sources: [],
    comparisons: [],
    passivePlan: undefined,
    statuses: [],
  });

  const full = storedMessageToChatUIMessage(
    makeStoredMessage({
      id: "m2",
      sources: [source],
      comparisons: [cmp],
      passive_plan: plan,
      statuses: ["Searching"],
    })
  );
  assert.deepStrictEqual(full.sources, [source]);
  assert.deepStrictEqual(full.comparisons, [cmp]);
  assert.strictEqual(full.passivePlan, plan);
  assert.deepStrictEqual(full.statuses, ["Searching"]);
});

test("applyStreamEventToChatMessage deduplicates trailing status and applies payloads", () => {
  const base = makeMessage({ content: "Hel", isStreaming: true });
  const s1 = applyStreamEventToChatMessage(base, {
    type: "status",
    tool: "search",
    label: "Searching",
  });
  assert.deepStrictEqual(s1.statuses, ["Searching"]);

  const dup1 = applyStreamEventToChatMessage(s1, {
    type: "status",
    tool: "search",
    label: "Searching",
  });
  assert.strictEqual(dup1, s1);

  const s2 = applyStreamEventToChatMessage(s1, {
    type: "status",
    tool: "read",
    label: "Reading",
  });
  assert.deepStrictEqual(s2.statuses, ["Searching", "Reading"]);

  const dup2 = applyStreamEventToChatMessage(s2, {
    type: "status",
    tool: "read",
    label: "Reading",
  });
  assert.strictEqual(dup2, s2);

  const nonTrailing = applyStreamEventToChatMessage(s2, {
    type: "status",
    tool: "search",
    label: "Searching",
  });
  assert.deepStrictEqual(nonTrailing.statuses, ["Searching", "Reading", "Searching"]);

  const tok = applyStreamEventToChatMessage(base, { type: "token", text: "lo" });
  assert.strictEqual(tok.content, "Hello");

  const cmp = makeComparison();
  const withCmp = applyStreamEventToChatMessage(base, {
    type: "comparisons",
    comparisons: [cmp],
  });
  assert.deepStrictEqual(withCmp.comparisons, [cmp]);

  const plan = makePlan();
  const withPlan = applyStreamEventToChatMessage(base, { type: "passive_plan", plan });
  assert.strictEqual(withPlan.passivePlan, plan);

  const cites = [{ title: "T", url: "https://example.com", domain: "example.com" }];
  const withCites = applyStreamEventToChatMessage(base, { type: "citations", sources: cites });
  assert.deepStrictEqual(withCites.sources, cites);

  const done = applyStreamEventToChatMessage(base, {
    type: "done",
    usage: {
      input_tokens: 1,
      output_tokens: 2,
      cache_read_input_tokens: 0,
      cache_creation_input_tokens: 0,
    },
  });
  assert.strictEqual(done.isStreaming, false);

  const err = applyStreamEventToChatMessage(base, { type: "error", message: "boom" });
  assert.strictEqual(err.isStreaming, false);
  assert.strictEqual(err.error, "boom");

  const meta = applyStreamEventToChatMessage(base, {
    type: "meta",
    model: "test",
    route_reason: "auto",
  });
  assert.strictEqual(meta, base);
});

test("session list actions load, prepend-dedupe, and update sessions", () => {
  const s1 = makeSessionSummary({ id: "s1", title: "One" });
  const s2 = makeSessionSummary({ id: "s2", title: "Two" });
  const loaded = chatWorkbenchReducer(INITIAL_CHAT_WORKBENCH_STATE, {
    type: "sessions_loaded",
    sessions: [s1, s2],
  });
  assert.deepStrictEqual(loaded.sessions, [s1, s2]);

  const s2Renamed = makeSessionSummary({ id: "s2", title: "Two Updated" });
  const prepended = chatWorkbenchReducer(loaded, {
    type: "session_prepended",
    session: s2Renamed,
  });
  assert.deepStrictEqual(
    prepended.sessions.map((s) => [s.id, s.title]),
    [
      ["s2", "Two Updated"],
      ["s1", "One"],
    ]
  );

  const activeState = makeState({
    sessions: [s1, s2],
    activeSessionId: "s1",
    activeTitle: "One",
    activeMemory: EMPTY_CHARACTER_MEMORY,
  });
  const nextMem = makeMemory({ notes: "updated" });
  const updatedActive = chatWorkbenchReducer(activeState, {
    type: "session_updated",
    session: makeSessionSummary({
      id: "s1",
      title: "One New",
      env_key: "other-env",
      env_title: "Other",
      character_memory: nextMem,
      created_at: 999,
      updated_at: 300,
    }),
  });
  assert.strictEqual(updatedActive.activeTitle, "One New");
  assert.strictEqual(updatedActive.activeMemory, nextMem);
  assert.strictEqual(updatedActive.sessions[0].title, "One New");
  assert.strictEqual(updatedActive.sessions[0].env_key, "env-1");
  assert.strictEqual(updatedActive.sessions[0].created_at, 100);
  assert.strictEqual(updatedActive.sessions[0].updated_at, 300);
  assert.strictEqual(updatedActive.sessions[1], s2);

  const updatedOther = chatWorkbenchReducer(updatedActive, {
    type: "session_updated",
    session: makeSessionSummary({ id: "s2", title: "Two New", updated_at: 400 }),
  });
  assert.strictEqual(updatedOther.activeTitle, "One New");
  assert.strictEqual(updatedOther.sessions[1].title, "Two New");

  const missingMem: SessionSummary = withoutProps(
    makeSessionSummary({ id: "s1", title: "No Mem" }),
    ["character_memory"]
  );
  const updatedNoMem = chatWorkbenchReducer(activeState, {
    type: "session_updated",
    session: missingMem,
  });
  assert.strictEqual(updatedNoMem.activeMemory, EMPTY_CHARACTER_MEMORY);
});

test("session_applied and session_reset_empty match action semantics", () => {
  const build = makeBuild({ url: "https://pobb.in/build-1" });
  const mem = makeMemory();
  const applied = chatWorkbenchReducer(
    makeState({ activeVariantIdx: 2, visibleCount: 180, mobaUrl: "old" }),
    {
      type: "session_applied",
      detail: makeSessionDetail({
        id: "s9",
        env_key: "env-9",
        env_title: "Genel / Serbest",
        title: "Nine",
        character_memory: mem,
        loaded_build: build,
        messages: [makeStoredMessage({ id: "sm1", content: "hi" })],
      }),
    }
  );
  assert.strictEqual(applied.activeSessionId, "s9");
  assert.strictEqual(applied.activeEnvKey, "env-9");
  assert.strictEqual(applied.activeEnvTitle, "General");
  assert.strictEqual(applied.activeTitle, "Nine");
  assert.strictEqual(applied.activeMemory, mem);
  assert.strictEqual(applied.loadedBuild, build);
  assert.strictEqual(applied.mobaUrl, "https://pobb.in/build-1");
  assert.strictEqual(applied.activeVariantIdx, 0);
  assert.strictEqual(applied.visibleCount, 60);
  assert.strictEqual(applied.messages.length, 1);
  assert.strictEqual(applied.messages[0].id, "sm1");

  const fallbackDetail: SessionDetail = withoutProps(
    makeSessionDetail({ id: "s10", env_key: "", env_title: "Custom", loaded_build: null }),
    ["character_memory", "messages"]
  );
  const appliedFallback = chatWorkbenchReducer(applied, {
    type: "session_applied",
    detail: fallbackDetail,
    fallbackEnvKey: "fb-key",
    fallbackEnvTitle: "fb-title",
  });
  assert.strictEqual(appliedFallback.activeEnvKey, "fb-key");
  assert.strictEqual(appliedFallback.activeEnvTitle, "fb-title");
  assert.strictEqual(appliedFallback.activeMemory, EMPTY_CHARACTER_MEMORY);
  assert.strictEqual(appliedFallback.loadedBuild, null);
  assert.strictEqual(appliedFallback.mobaUrl, "");
  assert.deepStrictEqual(appliedFallback.messages, []);

  const defaultKeyApplied = chatWorkbenchReducer(applied, {
    type: "session_applied",
    detail: { ...fallbackDetail, env_key: "" },
  });
  assert.strictEqual(defaultKeyApplied.activeEnvKey, "general");

  const reset = chatWorkbenchReducer(
    makeState({
      sessions: [makeSessionSummary()],
      activeSessionId: "s9",
      activeEnvKey: "env-9",
      activeEnvTitle: "Env 9",
      activeTitle: "Nine",
      activeMemory: mem,
      loadedBuild: build,
      messages: [makeMessage()],
      mobaUrl: "keep",
    }),
    { type: "session_reset_empty" }
  );
  assert.strictEqual(reset.activeSessionId, null);
  assert.strictEqual(reset.activeEnvKey, "general");
  assert.strictEqual(reset.activeEnvTitle, "General");
  assert.strictEqual(reset.activeTitle, "New Build Session");
  assert.strictEqual(reset.activeMemory, EMPTY_CHARACTER_MEMORY);
  assert.strictEqual(reset.loadedBuild, null);
  assert.deepStrictEqual(reset.messages, []);
  assert.strictEqual(reset.sessions.length, 1);
  assert.strictEqual(reset.mobaUrl, "keep");
});

test("build actions handle import with and without session, refresh, and equip", () => {
  const existing = makeSessionSummary({ id: "s1", title: "Existing" });
  const other = makeSessionSummary({ id: "s2", title: "Other" });
  const buildNoSession = makeBuild({ url: "https://pobb.in/no-session" });

  const importedNoSession = chatWorkbenchReducer(
    makeState({
      sessions: [existing],
      activeSessionId: "s1",
      activeVariantIdx: 3,
      messages: [makeMessage({ id: "keep" })],
    }),
    { type: "build_imported", build: buildNoSession }
  );
  assert.strictEqual(importedNoSession.loadedBuild, buildNoSession);
  assert.strictEqual(importedNoSession.activeVariantIdx, 0);
  assert.strictEqual(importedNoSession.activeSessionId, "s1");
  assert.strictEqual(importedNoSession.messages[0].id, "keep");

  const sessionMem = makeMemory({ notes: "imported" });
  const importedSession = makeSessionDetail({
    id: "s1",
    env_key: "explicit-key",
    env_title: "Explicit Title",
    title: "Imported Session",
    character_memory: sessionMem,
    messages: [makeStoredMessage({ id: "imp-m1" })],
  });
  const buildWithSession = makeBuild({
    url: "https://pobb.in/with-session",
    title: "Build Title",
    session: importedSession,
  });
  const withSessionState = chatWorkbenchReducer(
    makeState({ sessions: [other, existing], activeVariantIdx: 2 }),
    { type: "build_imported", build: buildWithSession }
  );
  assert.strictEqual(withSessionState.activeSessionId, "s1");
  assert.strictEqual(withSessionState.activeEnvKey, "explicit-key");
  assert.strictEqual(withSessionState.activeEnvTitle, "Explicit Title");
  assert.strictEqual(withSessionState.activeTitle, "Imported Session");
  assert.strictEqual(withSessionState.activeMemory, sessionMem);
  assert.strictEqual(withSessionState.messages[0].id, "imp-m1");
  assert.deepStrictEqual(
    withSessionState.sessions.map((s) => s.id),
    ["s1", "s2"]
  );

  const fallbackSession: SessionDetail = withoutProps(
    makeSessionDetail({ id: "s3", env_key: "", env_title: "", title: "Fallback" }),
    ["character_memory", "messages"]
  );
  const fallbackBuild = makeBuild({
    url: "https://pobb.in/fallback",
    title: "Fallback Build",
    session: fallbackSession,
  });
  const withFallback = chatWorkbenchReducer(withSessionState, {
    type: "build_imported",
    build: fallbackBuild,
  });
  assert.strictEqual(withFallback.activeEnvKey, "https://pobb.in/fallback");
  assert.strictEqual(withFallback.activeEnvTitle, "Fallback Build");
  assert.strictEqual(withFallback.activeMemory, EMPTY_CHARACTER_MEMORY);
  assert.deepStrictEqual(withFallback.messages, []);

  const refreshedMem = makeMemory({ notes: "refreshed" });
  const refreshed = chatWorkbenchReducer(withFallback, {
    type: "build_refreshed",
    build: buildNoSession,
    memory: refreshedMem,
  });
  assert.strictEqual(refreshed.loadedBuild, buildNoSession);
  assert.strictEqual(refreshed.activeMemory, refreshedMem);

  const refreshedNull = chatWorkbenchReducer(refreshed, {
    type: "build_refreshed",
    build: null,
  });
  assert.strictEqual(refreshedNull.loadedBuild, null);
  assert.strictEqual(refreshedNull.activeMemory, EMPTY_CHARACTER_MEMORY);

  const equipped = chatWorkbenchReducer(refreshed, {
    type: "build_equipped",
    build: buildWithSession,
  });
  assert.strictEqual(equipped.loadedBuild, buildWithSession);
  assert.strictEqual(equipped.activeMemory, refreshedMem);
});

test("stream lifecycle and event actions guard activeSessionId and target assistantId", () => {
  const userMsg = makeMessage({ id: "u1", role: "user", content: "q" });
  const assistantMsg = makeMessage({ id: "a1", role: "assistant", isStreaming: true });
  const started = chatWorkbenchReducer(makeState({ activeSessionId: "s1" }), {
    type: "stream_started",
    userMsg,
    assistantPlaceholder: assistantMsg,
  });
  assert.strictEqual(started.isStreaming, true);
  assert.deepStrictEqual(started.messages, [userMsg, assistantMsg]);

  const tokened = chatWorkbenchReducer(started, {
    type: "stream_event",
    assistantId: "a1",
    event: { type: "token", text: "ans" },
  });
  assert.strictEqual(tokened.messages[0], userMsg);
  assert.strictEqual(tokened.messages[1].content, "ans");

  const updatedBuild = makeBuild({ url: "https://pobb.in/live" });
  const updatedMem = makeMemory({ notes: "equipped" });
  const mismatchedBuild = chatWorkbenchReducer(tokened, {
    type: "stream_event",
    assistantId: "a1",
    event: {
      type: "build_updated",
      session_id: "other-session",
      loaded_build: updatedBuild,
      character_memory: updatedMem,
    },
  });
  assert.strictEqual(mismatchedBuild, tokened);

  const matchedBuild = chatWorkbenchReducer(tokened, {
    type: "stream_event",
    assistantId: "a1",
    event: {
      type: "build_updated",
      session_id: "s1",
      loaded_build: updatedBuild,
      character_memory: updatedMem,
    },
  });
  assert.strictEqual(matchedBuild.loadedBuild, updatedBuild);
  assert.strictEqual(matchedBuild.activeMemory, updatedMem);

  const nullBuildEvent = chatWorkbenchReducer(matchedBuild, {
    type: "stream_event",
    assistantId: "a1",
    event: withoutProps(
      {
        type: "build_updated" as const,
        session_id: "s1",
        loaded_build: updatedBuild,
        character_memory: updatedMem,
      },
      ["loaded_build", "character_memory"]
    ),
  });
  assert.strictEqual(nullBuildEvent.loadedBuild, null);
  assert.strictEqual(nullBuildEvent.activeMemory, EMPTY_CHARACTER_MEMORY);

  const s1Old = makeSessionSummary({ id: "s1", title: "Old" });
  const s2 = makeSessionSummary({ id: "s2", title: "Two" });
  const s1New = makeSessionSummary({ id: "s1", title: "New", character_memory: updatedMem });
  const sessionEvt = chatWorkbenchReducer(
    makeState({ sessions: [s2, s1Old], activeSessionId: "s1" }),
    {
      type: "stream_event",
      assistantId: "a1",
      event: { type: "session_updated", session: s1New },
    }
  );
  assert.strictEqual(sessionEvt.activeTitle, "New");
  assert.strictEqual(sessionEvt.activeMemory, updatedMem);
  assert.deepStrictEqual(
    sessionEvt.sessions.map((s) => s.id),
    ["s1", "s2"]
  );

  const sessionEvtNoMem = chatWorkbenchReducer(sessionEvt, {
    type: "stream_event",
    assistantId: "a1",
    event: {
      type: "session_updated",
      session: withoutProps(s1New, ["character_memory"]),
    },
  });
  assert.strictEqual(sessionEvtNoMem.activeMemory, EMPTY_CHARACTER_MEMORY);

  const otherStreaming = makeMessage({ id: "a2", role: "assistant", isStreaming: true });
  const twoStreams = makeState({
    isStreaming: true,
    messages: [userMsg, assistantMsg, otherStreaming],
  });
  const errored = chatWorkbenchReducer(twoStreams, {
    type: "stream_error",
    assistantId: "a1",
    message: "failed",
  });
  assert.strictEqual(errored.messages[1].isStreaming, false);
  assert.strictEqual(errored.messages[1].error, "failed");
  assert.strictEqual(errored.messages[2].isStreaming, true);
  assert.strictEqual(errored.messages[2].error, undefined);

  const detached = chatWorkbenchReducer(twoStreams, { type: "stream_detached" });
  assert.strictEqual(detached.isStreaming, false);
  assert.strictEqual(detached.messages[0], userMsg);
  assert.strictEqual(detached.messages[1].isStreaming, false);
  assert.strictEqual(detached.messages[2].isStreaming, false);

  const finished = chatWorkbenchReducer(twoStreams, { type: "stream_finished" });
  assert.strictEqual(finished.isStreaming, false);
  assert.strictEqual(finished.messages[1].isStreaming, true);
});

test("ui actions update messages via updater, step visibleCount, and merge flags", () => {
  const m1 = makeMessage({ id: "m1" });
  const m2 = makeMessage({ id: "m2" });
  const withMsgs = chatWorkbenchReducer(makeState({ messages: [m1] }), {
    type: "messages_set",
    updater: (prev) => [...prev, m2],
  });
  assert.deepStrictEqual(withMsgs.messages, [m1, m2]);

  const stepped = chatWorkbenchReducer(withMsgs, {
    type: "visible_count_stepped",
    visibleCount: 120,
  });
  assert.strictEqual(stepped.visibleCount, 120);

  const patched = chatWorkbenchReducer(stepped, {
    type: "flags_patched",
    patch: {
      mobaUrl: "https://pobb.in/x",
      mobaLoading: true,
      mobaError: "oops",
      overlayLaunching: true,
      overlayStatus: "Launched",
      undoingLocal: true,
      activeVariantIdx: 1,
    },
  });
  assert.strictEqual(patched.mobaUrl, "https://pobb.in/x");
  assert.strictEqual(patched.mobaLoading, true);
  assert.strictEqual(patched.mobaError, "oops");
  assert.strictEqual(patched.overlayLaunching, true);
  assert.strictEqual(patched.overlayStatus, "Launched");
  assert.strictEqual(patched.undoingLocal, true);
  assert.strictEqual(patched.activeVariantIdx, 1);

  const repatched = chatWorkbenchReducer(patched, {
    type: "flags_patched",
    patch: { mobaLoading: false, mobaError: null },
  });
  assert.strictEqual(repatched.mobaLoading, false);
  assert.strictEqual(repatched.mobaError, null);
  assert.strictEqual(repatched.overlayStatus, "Launched");
  assert.strictEqual(repatched.visibleCount, 120);
});
