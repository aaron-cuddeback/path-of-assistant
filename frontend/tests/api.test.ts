import assert from "node:assert/strict";
import test from "node:test";
import {
  askAboutComparison,
  checkItemPrice,
  clearOverlayComparison,
  compareOverlayItem,
  comparisonElement,
  createSession,
  deleteBuildGuide,
  deleteSession,
  deleteSquireItem,
  equipOverlayItem,
  fetchAvailableModels,
  findItemUpgrade,
  findPassivePlan,
  getBuildGuide,
  getGemDetails,
  getOverlayEventsUrl,
  getOverlayState,
  getPassiveTreeLayout,
  getSavedItemRatings,
  getSession,
  getSquireGear,
  importPoB2Build,
  launchInGameOverlay,
  listSessions,
  localizeGameText,
  openTradeLink,
  parseMobalyticsBuild,
  parsePoE2Items,
  rateEquippedItems,
  resetSquireGear,
  sendOverlayCommand,
  setBuildGuideStage,
  setSquireItem,
  setSquireSkills,
  stopChatTurn,
  streamChat,
  syncLocalPoB2Build,
  undoOverlayLocalChanges,
  updateOverlayConfig,
  updateSession,
  uploadBuildGuide,
  type AttachedBuildElement,
  type OverlayComparisonResult,
  type StreamEvent,
} from "../src/lib/api";
import { jsonResponse, mockFetch, parseJsonBody, type RecordedCall } from "./helpers";

function makeComparison(overrides: Partial<OverlayComparisonResult> = {}): OverlayComparisonResult {
  return {
    verdict: "upgrade",
    matched_slot: "weapon",
    matched_slot_label: "Weapon",
    available_slots: [{ slot: "weapon", label: "Weapon" }],
    candidate: { name: "Starforge", base_type: "Infernal Sword" },
    equipped: null,
    deltas: {},
    resistance_impact: [],
    warnings: [],
    summary: "+12% DPS",
    ...overrides,
  };
}

function assertAuthedOmit(call: RecordedCall): void {
  assert.strictEqual(call.init?.credentials, "omit");
  assert.strictEqual(new Headers(call.init?.headers).get("X-POA-Token"), "api-tok");
}

test("fetchAvailableModels encodes query, passes auth headers, and rejects on non-OK", async (t) => {
  const { calls } = mockFetch(t, (_c, i) =>
    i === 0 ? jsonResponse({ models: [{ id: "m1", label: "M1" }] }) : new Response(null, { status: 500 })
  );
  const ok = await fetchAvailableModels("a b&c");
  assert.deepStrictEqual(ok.models, [{ id: "m1", label: "M1" }]);
  assert.strictEqual(calls[0].url, "/api/models?cli=a%20b%26c");
  assertAuthedOmit(calls[0]);
  await assert.rejects(() => fetchAvailableModels("x"), /Failed to fetch models \(500\)/);
});

test("listSessions and createSession serialize payloads, apply empty fallbacks, and reject on errors", async (t) => {
  const { calls } = mockFetch(t, (_call, i) => {
    if (i === 0) return jsonResponse({});
    if (i === 1) return new Response(null, { status: 500 });
    if (i === 2) return jsonResponse({ id: "s1" });
    return new Response(null, { status: 400 });
  });

  assert.deepStrictEqual(await listSessions(), []);
  assertAuthedOmit(calls[0]);
  await assert.rejects(() => listSessions(), /Failed to list sessions \(500\)/);

  const created = await createSession("My Build", { class_name: "Witch" }, "poe2", "PoE2");
  assert.strictEqual(created.id, "s1");
  assert.strictEqual(calls[2].url, "/api/sessions");
  assert.strictEqual(calls[2].init?.method, "POST");
  assert.deepStrictEqual(parseJsonBody(calls[2]), {
    title: "My Build",
    character_memory: { class_name: "Witch" },
    env_key: "poe2",
    env_title: "PoE2",
  });
  await assert.rejects(() => createSession(), /Failed to create session \(400\)/);
});

test("getSession, updateSession, and deleteSession target session endpoints and reject on non-OK", async (t) => {
  const { calls } = mockFetch(t, (_call, i) => {
    if (i === 0) return jsonResponse({ id: "s1" });
    if (i === 1) return new Response(null, { status: 404 });
    if (i === 2) return jsonResponse({ id: "s1", title: "Updated" });
    if (i === 3) return new Response(null, { status: 422 });
    if (i === 4) return new Response(null, { status: 204 });
    return new Response(null, { status: 500 });
  });

  assert.strictEqual((await getSession("s1")).id, "s1");
  assert.strictEqual(calls[0].url, "/api/sessions/s1");
  await assert.rejects(() => getSession("s1"), /Failed to load session \(404\)/);

  assert.strictEqual((await updateSession("s1", { title: "Updated" })).title, "Updated");
  assert.strictEqual(calls[2].init?.method, "PATCH");
  assert.deepStrictEqual(parseJsonBody(calls[2]), { title: "Updated" });
  await assert.rejects(() => updateSession("s1", {}), /Failed to update session \(422\)/);

  await deleteSession("s1");
  assert.strictEqual(calls[4].init?.method, "DELETE");
  await assert.rejects(() => deleteSession("s1"), /Failed to delete session \(500\)/);
});

test("parsePoE2Items and getPassiveTreeLayout cover fallbacks, lang param, and errors", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({});
    if (i === 1) return new Response(null, { status: 502 });
    if (i === 2) return jsonResponse({ version: "1", nodes: [], edges: [] });
    if (i === 3) return jsonResponse({ version: "1", nodes: [], edges: [] });
    return new Response(null, { status: 500 });
  });

  assert.deepStrictEqual(await parsePoE2Items("Item Class: Swords"), []);
  assertAuthedOmit(calls[0]);
  await assert.rejects(() => parsePoE2Items("bad"), /Failed to parse item \(502\)/);

  await getPassiveTreeLayout("Ranger", "Deadeye", "en");
  assert.strictEqual(calls[2].url, "/api/passive-tree/layout?class_name=Ranger&ascendancy=Deadeye");
  await getPassiveTreeLayout("Ranger", "Deadeye", "de");
  assert.strictEqual(calls[3].url, "/api/passive-tree/layout?class_name=Ranger&ascendancy=Deadeye&lang=de");
  await assert.rejects(() => getPassiveTreeLayout("Ranger", "Deadeye", "de"), /Failed to load passive tree layout \(500\)/);
});

test("localizeGameText and getGemDetails guard empty inputs and handle non-OK responses", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ names: { A: "B" }, stats: {} });
    if (i === 1) return new Response(null, { status: 500 });
    if (i === 2) return jsonResponse({ gems: { Arc: { name: "Arc", support: false, tags: "", description: "", effects: [] } } });
    return new Response(null, { status: 500 });
  });

  assert.deepStrictEqual(await localizeGameText("", ["A"], ["s"]), { names: {}, stats: {} });
  assert.deepStrictEqual(await localizeGameText("en", ["A"], ["s"]), { names: {}, stats: {} });
  assert.deepStrictEqual(await localizeGameText("de", [], []), { names: {}, stats: {} });
  assert.strictEqual(calls.length, 0);

  assert.deepStrictEqual(await localizeGameText("de", ["A"], []), { names: { A: "B" }, stats: {} });
  assert.deepStrictEqual(await localizeGameText("de", [], ["stat"]), { names: {}, stats: {} });
  assert.deepStrictEqual(await getGemDetails([]), {});
  assert.deepStrictEqual(await getGemDetails(["Arc"], "de"), {
    Arc: { name: "Arc", support: false, tags: "", description: "", effects: [] },
  });
  assert.deepStrictEqual(await getGemDetails(["Arc"]), {});
});

test("syncLocalPoB2Build serializes optional paths and handles detail and non-JSON errors", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ title: "local" });
    if (i === 1) return jsonResponse({ detail: "missing file" }, 404);
    if (i === 2) return jsonResponse({}, 500);
    return new Response("not-json", { status: 502 });
  });

  assert.strictEqual((await syncLocalPoB2Build("s1", "/tmp/b.xml")).title, "local");
  assert.deepStrictEqual(parseJsonBody(calls[0]), { session_id: "s1", file_path: "/tmp/b.xml" });
  await assert.rejects(() => syncLocalPoB2Build(), /missing file/);
  assert.deepStrictEqual(parseJsonBody(calls[1]), { session_id: null, file_path: null });
  await assert.rejects(() => syncLocalPoB2Build(), /Failed to refresh local PoB2 build \(500\)/);
  await assert.rejects(() => syncLocalPoB2Build(), /Error \(502\)/);
});

test("importPoB2Build and parseMobalyticsBuild serialize payloads and surface fallback errors", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ title: "imported" });
    if (i === 1) return jsonResponse({ detail: "bad code" }, 400);
    if (i === 2) return jsonResponse({}, 500);
    if (i === 3) return jsonResponse({ title: "mobalytics" });
    if (i === 4) return jsonResponse({}, 500);
    return new Response("down", { status: 503 });
  });

  assert.strictEqual((await importPoB2Build("code", "s2")).title, "imported");
  assert.deepStrictEqual(parseJsonBody(calls[0]), { code_or_url: "code", session_id: "s2" });
  await assert.rejects(() => importPoB2Build("code"), /bad code/);
  await assert.rejects(() => importPoB2Build("code"), /Failed to import PoB2 character \(500\)/);

  assert.strictEqual((await parseMobalyticsBuild("https://example.invalid/b", "s3")).title, "mobalytics");
  assert.deepStrictEqual(parseJsonBody(calls[3]), { url: "https://example.invalid/b", session_id: "s3" });
  await assert.rejects(() => parseMobalyticsBuild("u"), /Failed to load Mobalytics build \(500\)/);
  await assert.rejects(() => parseMobalyticsBuild("u"), /Error \(503\)/);
});

test("stopChatTurn encodes turn id and swallows network failures", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return new Response(null, { status: 200 });
    throw new Error("offline");
  });
  await stopChatTurn("turn/1 2");
  assert.strictEqual(calls[0].url, "/api/chat/stop/turn%2F1%202");
  assert.strictEqual(calls[0].init?.method, "POST");
  await assert.doesNotReject(() => stopChatTurn("turn-2"));
  assert.strictEqual(calls.length, 2);
});

test("streamChat reports HTTP errors, missing response bodies, and supports options-object calls", async (t) => {
  const { calls } = mockFetch(t, (_c, i) =>
    i === 0 ? new Response("bad req", { status: 400 }) : new Response(null, { status: 200 })
  );

  const events1: StreamEvent[] = [];
  await streamChat([{ role: "user", content: "hi" }], "auto", "full", (e) => events1.push(e), undefined, undefined, [], null, []);
  assert.deepStrictEqual(events1, [{ type: "error", message: "API error (400): bad req" }]);
  assert.strictEqual(parseJsonBody(calls[0]).attached_elements, null);

  const events2: StreamEvent[] = [];
  await streamChat({
    messages: [{ role: "user", content: "hi" }],
    mode: "fast",
    sourcesMode: "wiki_only",
    onEvent: (e) => events2.push(e),
  });
  assert.deepStrictEqual(events2, [{ type: "error", message: "API error (200): " }]);
});

test("streamChat parses chunked UTF-8 SSE frames and ignores malformed or non-object payloads", async (t) => {
  const enc = new TextEncoder();
  const splitUtf8 = enc.encode("café");
  const sseChunks = [
    enc.encode('data: {"type":"meta","model":"m","route_reason":"r"}\n\n'),
    enc.encode("event: ignore\n\ndata:    \n\ndata: {bad json}\n\ndata: 42\n\n"),
    enc.encode('data: {"type":"token","text":"'),
    splitUtf8.slice(0, 4),
    splitUtf8.slice(4),
    enc.encode('"}\n\n'),
  ];

  const { calls } = mockFetch(t, () =>
    new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          for (const chunk of sseChunks) controller.enqueue(chunk);
          controller.close();
        },
      }),
      { status: 200 }
    )
  );

  const el: AttachedBuildElement = { kind: "item", name: "Axe", subtitle: "Weapon", data: {} };
  const events: StreamEvent[] = [];
  await streamChat(
    [{ role: "user", content: "check" }],
    "deep",
    "full",
    (e) => events.push(e),
    undefined,
    "sess-1",
    [el],
    { loaded: true },
    ["data:image/png;base64,AA=="],
    "turn-9"
  );
  assert.deepStrictEqual(parseJsonBody(calls[0]), {
    messages: [{ role: "user", content: "check" }],
    mode: "deep",
    sources_mode: "full",
    session_id: "sess-1",
    attached_elements: [el],
    loaded_build: { loaded: true },
    images: ["data:image/png;base64,AA=="],
    turn_id: "turn-9",
  });
  assert.deepStrictEqual(events, [
    { type: "meta", model: "m", route_reason: "r" },
    { type: "token", text: "café" },
  ]);
});

test("getOverlayState, compareOverlayItem, and checkItemPrice handle queries, bodies, and errors", async (t) => {
  const replies = [
    () => jsonResponse({ overlay_running: false }),
    () => jsonResponse({ overlay_running: true }),
    () => new Response(null, { status: 500 }),
    () => jsonResponse({ session_id: "s1", comparison: makeComparison() }),
    () => jsonResponse({ detail: "cannot compare" }, 400),
    () => new Response("bad", { status: 502 }),
    () => jsonResponse({ total: 12 }),
    () => new Response(null, { status: 429 }),
  ];
  const { calls } = mockFetch(t, (_c, i) => replies[i]());

  await getOverlayState();
  await getOverlayState("a/b");
  assert.strictEqual(calls[0].url, "/api/overlay/state");
  assert.strictEqual(calls[1].url, "/api/overlay/state?session_id=a%2Fb");
  await assert.rejects(() => getOverlayState(), /Failed to fetch overlay state \(500\)/);

  await compareOverlayItem("raw", { sessionId: "s1", slotOverride: "Ring", source: "hotkey", withoutBuild: true });
  assert.deepStrictEqual(parseJsonBody(calls[3]), {
    raw_text: "raw",
    session_id: "s1",
    slot_override: "Ring",
    source: "hotkey",
    without_build: true,
  });
  await assert.rejects(() => compareOverlayItem("raw"), /cannot compare/);
  await assert.rejects(() => compareOverlayItem("raw"), /Item compare failed \(502\)/);

  assert.strictEqual((await checkItemPrice("Rarity: Rare")).total, 12);
  await assert.rejects(() => checkItemPrice("Rarity: Rare"), /Price check failed \(429\)/);
});

test("overlay local change, config, command, and launch helpers handle payloads and fallback errors", async (t) => {
  const replies = [
    () => jsonResponse({ ok: true }),
    () => jsonResponse({ detail: "equip failed" }, 400),
    () => jsonResponse({ detail: { nested: true } }, 500),
    () => jsonResponse({ ok: true }),
    () => new Response(null, { status: 204 }),
    () => jsonResponse({ preferences: {}, client_log: {} }),
    () => jsonResponse({ detail: 123 }, 500),
    () => new Response(null, { status: 204 }),
    () => new Response(null, { status: 503 }),
    () => jsonResponse({ launched: true, already_running: false, message: "ok" }),
    () => new Response("err", { status: 502 }),
  ];
  const { calls } = mockFetch(t, (_c, i) => replies[i]());

  assert.strictEqual((await equipOverlayItem("s1", "raw", "weapon")).ok, true);
  await assert.rejects(() => equipOverlayItem("s1", "raw", "weapon"), /equip failed/);
  await assert.rejects(() => equipOverlayItem("s1", "raw", "weapon"), /Could not equip the item \(500\)/);
  assert.strictEqual((await undoOverlayLocalChanges("s1")).ok, true);

  await clearOverlayComparison();
  await updateOverlayConfig({ opacity: 0.8 });
  assert.deepStrictEqual(parseJsonBody(calls[5]), { opacity: 0.8 });
  await assert.rejects(() => updateOverlayConfig({}), /Failed to update overlay config \(500\)/);

  await sendOverlayCommand("quit");
  await assert.rejects(() => sendOverlayCommand("quit"), /Could not reach the overlay \(503\)/);
  assert.strictEqual((await launchInGameOverlay()).launched, true);
  await assert.rejects(() => launchInGameOverlay(), /Failed to launch overlay \(502\)/);
});

test("comparisonElement, askAboutComparison, and getOverlayEventsUrl build chat attachments and prompts", () => {
  assert.strictEqual(getOverlayEventsUrl(), "/api/overlay/events");
  assert.strictEqual(comparisonElement(makeComparison()).name, "Starforge");
  assert.strictEqual(comparisonElement(makeComparison({ candidate: { base_type: "Staff" } })).name, "Staff");
  assert.strictEqual(comparisonElement(makeComparison({ candidate: {} })).name, "Candidate Item");

  assert.match(askAboutComparison(makeComparison()).prompt, /"Starforge" for my current Weapon/);
  assert.match(askAboutComparison(makeComparison({ candidate: { base_type: "Wand" } })).prompt, /"Wand"/);
  assert.match(askAboutComparison(makeComparison({ candidate: {} })).prompt, /"Weapon"/);
});

test("item rating, saved ratings, upgrade, passive plan, and openTradeLink handle guards and fallbacks", async (t) => {
  const { dom } = mockFetch(t, (_c, idx) => {
    if (idx === 0) return jsonResponse({ items: [{ slot: "weapon" }] });
    if (idx === 1) return jsonResponse({ detail: "no pob" }, 400);
    if (idx === 2) return jsonResponse({ items: [{ slot: "helm" }] });
    if (idx === 3) return new Response(null, { status: 404 });
    if (idx === 4) return jsonResponse({ upgrade: null });
    if (idx === 5) return jsonResponse({ ok: false, error: "no_build", message: "missing" });
    if (idx === 6) return jsonResponse({ opened: true });
    return new Response(null, { status: 500 });
  });
  if (dom === null) throw new Error("expected DOM fixture");

  assert.deepStrictEqual(await rateEquippedItems("s1"), [{ slot: "weapon" }]);
  await assert.rejects(() => rateEquippedItems("s1"), /no pob/);
  assert.deepStrictEqual(await getSavedItemRatings("s 1"), [{ slot: "helm" }]);
  assert.strictEqual(await getSavedItemRatings("s1"), null);
  assert.strictEqual(await findItemUpgrade("s1", "weapon"), null);
  assert.strictEqual((await findPassivePlan("s1", { goal: "dps", mode: "next", points: 3, weapon_set: null })).ok, false);

  let prevented = 0;
  const ev = { preventDefault: () => { prevented += 1; } };
  await openTradeLink(ev, "https://example.invalid/not-trade");
  const tradeUrl = "https://www.pathofexile.com/trade2/search/poe2/Standard";
  await openTradeLink(ev, tradeUrl);
  await openTradeLink(ev, tradeUrl);
  assert.strictEqual(prevented, 2);
  assert.strictEqual(dom.opened.length, 1);
});

test("build guide helpers cover CRUD, 5MB boundary, base64 slicing, and FileReader errors", async (t) => {
  const realFileReader = Object.getOwnPropertyDescriptor(globalThis, "FileReader");
  let readerShouldFail = false;
  class FakeFileReader {
    result: string | null = null;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    readAsDataURL(_file: File) {
      if (readerShouldFail) {
        this.onerror?.();
        return;
      }
      this.result = "data:application/octet-stream;base64,QUJD";
      this.onload?.();
    }
  }
  Object.defineProperty(globalThis, "FileReader", { value: FakeFileReader, configurable: true, writable: true });
  t.after(() => {
    if (realFileReader) Object.defineProperty(globalThis, "FileReader", realFileReader);
    else Reflect.deleteProperty(globalThis, "FileReader");
  });

  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ guide: { name: "g" } });
    if (i === 1) return jsonResponse({ detail: "missing guide" }, 404);
    if (i === 2) return jsonResponse({ guide: { name: "uploaded" } });
    if (i === 3) return jsonResponse({ guide: { name: "staged" } });
    return jsonResponse({ guide: null });
  });

  assert.strictEqual((await getBuildGuide("a b", 2))?.name, "g");
  assert.strictEqual(calls[0].url, "/api/build-guide?session_id=a%20b&variant=2");
  await assert.rejects(() => getBuildGuide("s1", 0), /missing guide/);
  await assert.rejects(() => uploadBuildGuide("s1", new File([new Uint8Array(5_000_001)], "big.build")), /too large/);

  assert.strictEqual((await uploadBuildGuide("s1", new File([new Uint8Array(5_000_000)], "ok.build")))?.name, "uploaded");
  assert.strictEqual(parseJsonBody(calls[2]).content_base64, "QUJD");

  readerShouldFail = true;
  await assert.rejects(() => uploadBuildGuide("s1", new File(["x"], "fail.build")), /could not be read/);

  assert.strictEqual((await setBuildGuideStage("s1", 1))?.name, "staged");
  assert.strictEqual(await deleteBuildGuide("a/b"), null);
});

test("Squire gear and skill helpers encode queries, serialize bodies, and surface detail/fallback errors", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ items: [], skills: [], has_overrides: false, available: true });
    if (i === 1) return jsonResponse({ detail: "no squire" }, 404);
    if (i === 2) return jsonResponse({ items: [], skills: [], has_overrides: true, available: true, slot: "helm", item: {} });
    if (i === 3) return jsonResponse({ items: [], skills: [], has_overrides: true, available: true });
    if (i === 4) return jsonResponse({ items: [], skills: [], has_overrides: false, available: true });
    if (i === 5) return jsonResponse({ items: [], skills: [], has_overrides: false, available: true });
    if (i === 6) return jsonResponse({ items: [], skills: [], has_overrides: false, available: true });
    return new Response("err", { status: 500 });
  });

  assert.strictEqual((await getSquireGear("a b")).available, true);
  assert.strictEqual(calls[0].url, "/api/squire?session_id=a%20b");
  await assert.rejects(() => getSquireGear("s1"), /no squire/);

  assert.strictEqual((await setSquireItem("s1", "Rarity: Rare", "")).slot, "helm");
  assert.deepStrictEqual(parseJsonBody(calls[2]), { session_id: "s1", raw_text: "Rarity: Rare" });

  await setSquireSkills("s1", [{ name: "Arc", kind: "skill", level: 20, quality: 20 }]);
  await resetSquireGear("s1");
  await deleteSquireItem("s1", "Main Hand");
  await deleteSquireItem("s1");
  assert.strictEqual(calls[5].url, "/api/squire/item?session_id=s1&slot=Main%20Hand");
  assert.strictEqual(calls[6].url, "/api/squire/item?session_id=s1");
  await assert.rejects(() => deleteSquireItem("s1"), /Could not remove Squire item \(500\)/);
});
