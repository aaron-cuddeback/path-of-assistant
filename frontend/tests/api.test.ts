import assert from "node:assert/strict";
import test from "node:test";
import {
  askAboutComparison,
  clearOverlayComparison,
  compareOverlayItem,
  comparisonElement,
  createSession,
  deleteBuildGuide,
  deleteSession,
  equipOverlayItem,
  fetchAvailableModels,
  findItemUpgrade,
  getBuildGuide,
  getGemDetails,
  getOverlayEventsUrl,
  getOverlayState,
  getPassiveTreeLayout,
  getSession,
  importPoB2Build,
  launchInGameOverlay,
  listSessions,
  localizeGameText,
  openTradeLink,
  parseMobalyticsBuild,
  parsePoE2Items,
  rateEquippedItems,
  sendOverlayCommand,
  setBuildGuideStage,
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

test("session helpers handle CRUD, empty fallback, and errors", async (t) => {
  const { calls } = mockFetch(t, (_call, i) => {
    if (i === 0) return jsonResponse({});
    if (i === 1) return new Response(null, { status: 500 });
    if (i === 2) return jsonResponse({ id: "s1" });
    if (i === 3) return new Response(null, { status: 400 });
    if (i === 4) return jsonResponse({ id: "s1" });
    if (i === 5) return new Response(null, { status: 404 });
    if (i === 6) return jsonResponse({ id: "s1", title: "Updated" });
    if (i === 7) return new Response(null, { status: 422 });
    if (i === 8) return new Response(null, { status: 204 });
    return new Response(null, { status: 500 });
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

  assert.strictEqual((await getSession("s1")).id, "s1");
  assert.strictEqual(calls[4].url, "/api/sessions/s1");
  await assert.rejects(() => getSession("s1"), /Failed to load session \(404\)/);

  assert.strictEqual((await updateSession("s1", { title: "Updated" })).title, "Updated");
  assert.strictEqual(calls[6].init?.method, "PATCH");
  assert.deepStrictEqual(parseJsonBody(calls[6]), { title: "Updated" });
  await assert.rejects(() => updateSession("s1", {}), /Failed to update session \(422\)/);

  await deleteSession("s1");
  assert.strictEqual(calls[8].init?.method, "DELETE");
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
  assert.strictEqual(calls.length, 2);

  assert.deepStrictEqual(await getGemDetails([]), {});
  assert.strictEqual(calls.length, 2);
  assert.deepStrictEqual(await getGemDetails(["Arc"], "de"), {
    Arc: { name: "Arc", support: false, tags: "", description: "", effects: [] },
  });
  assert.deepStrictEqual(await getGemDetails(["Arc"]), {});
});

test("PoB2 sync/import and Mobalytics parse handle payloads, detail errors, and non-JSON fallbacks", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ title: "local" });
    if (i === 1) return jsonResponse({ detail: "missing file" }, 404);
    if (i === 2) return jsonResponse({}, 500);
    if (i === 3) return new Response("not-json", { status: 502 });
    if (i === 4) return jsonResponse({ title: "imported" });
    if (i === 5) return jsonResponse({ detail: "bad code" }, 400);
    if (i === 6) return jsonResponse({}, 500);
    if (i === 7) return new Response("oops", { status: 503 });
    if (i === 8) return jsonResponse({ title: "mobalytics" });
    if (i === 9) return jsonResponse({ detail: "bad url" }, 400);
    if (i === 10) return jsonResponse({}, 500);
    return new Response("down", { status: 503 });
  });

  assert.strictEqual((await syncLocalPoB2Build("s1", "/tmp/b.xml")).title, "local");
  assert.deepStrictEqual(parseJsonBody(calls[0]), { session_id: "s1", file_path: "/tmp/b.xml" });
  await assert.rejects(() => syncLocalPoB2Build(), /missing file/);
  assert.deepStrictEqual(parseJsonBody(calls[1]), { session_id: null, file_path: null });
  await assert.rejects(() => syncLocalPoB2Build(), /Failed to refresh local PoB2 build \(500\)/);
  await assert.rejects(() => syncLocalPoB2Build(), /Error \(502\)/);

  assert.strictEqual((await importPoB2Build("code", "s2")).title, "imported");
  assert.deepStrictEqual(parseJsonBody(calls[4]), { code_or_url: "code", session_id: "s2" });
  await assert.rejects(() => importPoB2Build("code"), /bad code/);
  assert.deepStrictEqual(parseJsonBody(calls[5]), { code_or_url: "code", session_id: null });
  await assert.rejects(() => importPoB2Build("code"), /Failed to import PoB2 character \(500\)/);
  await assert.rejects(() => importPoB2Build("code"), /Error \(503\)/);

  assert.strictEqual((await parseMobalyticsBuild("https://example.invalid/b", "s3")).title, "mobalytics");
  assert.deepStrictEqual(parseJsonBody(calls[8]), { url: "https://example.invalid/b", session_id: "s3" });
  await assert.rejects(() => parseMobalyticsBuild("u"), /bad url/);
  assert.deepStrictEqual(parseJsonBody(calls[9]), { url: "u", session_id: null });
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

test("streamChat handles body serialization, error responses, chunked UTF-8 SSE, empty frames, and malformed JSON", async (t) => {
  const enc = new TextEncoder();
  const splitUtf8 = enc.encode("café");
  const sseChunks = [
    enc.encode('data: {"type":"meta","model":"m","route_reason":"r"}\n\n'),
    enc.encode("event: ignore\n\ndata:    \n\ndata: {bad json}\n\n"),
    enc.encode('data: {"type":"token","text":"'),
    splitUtf8.slice(0, 4),
    splitUtf8.slice(4),
    enc.encode('"}\n\n'),
  ];

  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return new Response("bad req", { status: 400 });
    if (i === 1) return new Response(null, { status: 200 });
    return new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          for (const chunk of sseChunks) controller.enqueue(chunk);
          controller.close();
        },
      }),
      { status: 200 }
    );
  });

  const events1: StreamEvent[] = [];
  await streamChat([{ role: "user", content: "hi" }], "auto", "full", (e) => events1.push(e), undefined, undefined, [], null, []);
  assert.deepStrictEqual(events1, [{ type: "error", message: "API error (400): bad req" }]);
  assert.deepStrictEqual(parseJsonBody(calls[0]), {
    messages: [{ role: "user", content: "hi" }],
    mode: "auto",
    sources_mode: "full",
    session_id: null,
    attached_elements: null,
    loaded_build: null,
    images: null,
    turn_id: null,
  });

  const events2: StreamEvent[] = [];
  await streamChat([{ role: "user", content: "hi" }], "fast", "wiki_only", (e) => events2.push(e));
  assert.deepStrictEqual(events2, [{ type: "error", message: "API error (200): " }]);

  const el: AttachedBuildElement = { kind: "item", name: "Axe", subtitle: "Weapon", data: {} };
  const events3: StreamEvent[] = [];
  await streamChat(
    [{ role: "user", content: "check" }],
    "deep",
    "full",
    (e) => events3.push(e),
    undefined,
    "sess-1",
    [el],
    { loaded: true },
    ["data:image/png;base64,AA=="],
    "turn-9"
  );
  assert.deepStrictEqual(parseJsonBody(calls[2]), {
    messages: [{ role: "user", content: "check" }],
    mode: "deep",
    sources_mode: "full",
    session_id: "sess-1",
    attached_elements: [el],
    loaded_build: { loaded: true },
    images: ["data:image/png;base64,AA=="],
    turn_id: "turn-9",
  });
  assert.deepStrictEqual(events3, [
    { type: "meta", model: "m", route_reason: "r" },
    { type: "token", text: "café" },
  ]);
});

test("overlay helpers encode query, handle errors, and build attachments and prompts", async (t) => {
  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ overlay_running: false });
    if (i === 1) return jsonResponse({ overlay_running: true });
    if (i === 2) return new Response(null, { status: 500 });
    if (i === 3) return jsonResponse({ session_id: "s1", comparison: makeComparison() });
    if (i === 4) return jsonResponse({ detail: "cannot compare" }, 400);
    if (i === 5) return new Response("bad", { status: 502 });
    if (i === 6) return jsonResponse({ ok: true });
    if (i === 7) return jsonResponse({ detail: "equip failed" }, 400);
    if (i === 8) return jsonResponse({ detail: { nested: true } }, 500);
    if (i === 9) return jsonResponse({ ok: true });
    if (i === 10) return new Response(null, { status: 204 });
    if (i === 11) return jsonResponse({ preferences: {}, client_log: {} });
    if (i === 12) return jsonResponse({ detail: "bad config" }, 400);
    if (i === 13) return jsonResponse({ detail: 123 }, 500);
    if (i === 14) return new Response(null, { status: 204 });
    if (i === 15) return new Response(null, { status: 503 });
    if (i === 16) return jsonResponse({ launched: true, already_running: false, message: "ok" });
    if (i === 17) return jsonResponse({ detail: "no display" }, 500);
    return new Response("err", { status: 502 });
  });

  await getOverlayState();
  assert.strictEqual(calls[0].url, "/api/overlay/state");
  await getOverlayState("a/b");
  assert.strictEqual(calls[1].url, "/api/overlay/state?session_id=a%2Fb");
  await assert.rejects(() => getOverlayState(), /Failed to fetch overlay state \(500\)/);

  await compareOverlayItem("raw", { sessionId: "s1", slotOverride: "Ring", source: "hotkey" });
  assert.deepStrictEqual(parseJsonBody(calls[3]), {
    raw_text: "raw",
    session_id: "s1",
    slot_override: "Ring",
    source: "hotkey",
    without_build: false,
  });
  await assert.rejects(() => compareOverlayItem("raw"), /cannot compare/);
  assert.deepStrictEqual(parseJsonBody(calls[4]), {
    raw_text: "raw",
    session_id: null,
    slot_override: null,
    source: "manual",
    without_build: false,
  });
  await assert.rejects(() => compareOverlayItem("raw"), /Item compare failed \(502\)/);

  assert.strictEqual((await equipOverlayItem("s1", "raw", "weapon")).ok, true);
  await assert.rejects(() => equipOverlayItem("s1", "raw", "weapon"), /equip failed/);
  await assert.rejects(() => equipOverlayItem("s1", "raw", "weapon"), /Could not equip the item \(500\)/);
  assert.strictEqual((await undoOverlayLocalChanges("s1")).ok, true);

  await clearOverlayComparison();
  assert.strictEqual(calls[10].url, "/api/overlay/clear-comparison");

  await updateOverlayConfig({ opacity: 0.8 });
  assert.strictEqual(calls[11].url, "/api/overlay/config");
  assert.strictEqual(calls[11].init?.method, "POST");
  assert.deepStrictEqual(parseJsonBody(calls[11]), { opacity: 0.8 });
  await assert.rejects(() => updateOverlayConfig({}), /bad config/);
  await assert.rejects(() => updateOverlayConfig({}), /Failed to update overlay config \(500\)/);

  await sendOverlayCommand("quit");
  assert.deepStrictEqual(parseJsonBody(calls[14]), { command: "quit", payload: null });
  await assert.rejects(() => sendOverlayCommand("quit"), /Could not reach the overlay \(503\)/);

  assert.strictEqual((await launchInGameOverlay()).launched, true);
  await assert.rejects(() => launchInGameOverlay(), /no display/);
  await assert.rejects(() => launchInGameOverlay(), /Failed to launch overlay \(502\)/);

  assert.strictEqual(getOverlayEventsUrl(), "/api/overlay/events");

  assert.strictEqual(comparisonElement(makeComparison()).name, "Starforge");
  assert.strictEqual(comparisonElement(makeComparison({ candidate: { base_type: "Staff" } })).name, "Staff");
  assert.strictEqual(comparisonElement(makeComparison({ candidate: {} })).name, "Candidate Item");

  assert.strictEqual(
    askAboutComparison(makeComparison()).prompt,
    'Should I swap in "Starforge" for my current Weapon? Give a concise 3-bullet verdict considering my PoB2 build and resistance caps.'
  );
  assert.strictEqual(
    askAboutComparison(makeComparison({ candidate: { base_type: "Wand" } })).prompt,
    'Should I swap in "Wand" for my current Weapon? Give a concise 3-bullet verdict considering my PoB2 build and resistance caps.'
  );
  assert.strictEqual(
    askAboutComparison(makeComparison({ candidate: {} })).prompt,
    'Should I swap in "Weapon" for my current Weapon? Give a concise 3-bullet verdict considering my PoB2 build and resistance caps.'
  );
});

test("item rating, upgrade, and openTradeLink handle guards, backend open, and browser fallback", async (t) => {
  const { dom } = mockFetch(t, (_c, idx) => {
    if (idx === 0) return jsonResponse({ items: [{ slot: "weapon" }] });
    if (idx === 1) return jsonResponse({ detail: "no pob" }, 400);
    if (idx === 2) return jsonResponse({ detail: 42 }, 500);
    if (idx === 3) return jsonResponse({ upgrade: null });
    if (idx === 4) return jsonResponse({ opened: true });
    if (idx === 5) return jsonResponse({ opened: false });
    if (idx === 6) return new Response(null, { status: 500 });
    throw new Error("network down");
  });
  if (dom === null) {
    throw new Error("expected DOM fixture");
  }

  assert.deepStrictEqual(await rateEquippedItems("s1"), [{ slot: "weapon" }]);
  await assert.rejects(() => rateEquippedItems("s1"), /no pob/);
  await assert.rejects(() => rateEquippedItems("s1"), /Could not check the items \(500\)/);
  assert.strictEqual(await findItemUpgrade("s1", "weapon"), null);

  let prevented = 0;
  const event = {
    preventDefault() {
      prevented += 1;
    },
  };
  await openTradeLink(event, "https://example.invalid/not-trade");
  assert.strictEqual(prevented, 0);
  assert.strictEqual(dom.opened.length, 0);

  const tradeUrl = "https://www.pathofexile.com/trade2/search/poe2/Standard";
  await openTradeLink(event, tradeUrl);
  assert.strictEqual(prevented, 1);
  assert.strictEqual(dom.opened.length, 0);

  await openTradeLink(event, tradeUrl);
  assert.strictEqual(dom.opened.length, 1);
  assert.deepStrictEqual(dom.opened[0], {
    url: tradeUrl,
    target: "_blank",
    features: "noopener,noreferrer",
  });

  await openTradeLink(event, tradeUrl);
  assert.strictEqual(dom.opened.length, 2);

  await openTradeLink(event, tradeUrl);
  assert.strictEqual(dom.opened.length, 3);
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
  Object.defineProperty(globalThis, "FileReader", {
    value: FakeFileReader,
    configurable: true,
    writable: true,
  });
  t.after(() => {
    if (realFileReader) {
      Object.defineProperty(globalThis, "FileReader", realFileReader);
    } else {
      Reflect.deleteProperty(globalThis, "FileReader");
    }
  });

  const { calls } = mockFetch(t, (_c, i) => {
    if (i === 0) return jsonResponse({ guide: { name: "g" } });
    if (i === 1) return jsonResponse({});
    if (i === 2) return jsonResponse({ detail: "missing guide" }, 404);
    if (i === 3) return jsonResponse({ detail: 99 }, 500);
    if (i === 4) return jsonResponse({ guide: { name: "uploaded" } });
    if (i === 5) return jsonResponse({ guide: { name: "staged" } });
    return jsonResponse({ guide: null });
  });

  assert.strictEqual((await getBuildGuide("a b", 2))?.name, "g");
  assert.strictEqual(calls[0].url, "/api/build-guide?session_id=a%20b&variant=2");
  assert.strictEqual(await getBuildGuide("s1", 0), null);
  await assert.rejects(() => getBuildGuide("s1", 0), /missing guide/);
  await assert.rejects(() => getBuildGuide("s1", 0), /Could not read the guide \(500\)/);

  const oversized = new File([new Uint8Array(5_000_001)], "big.build");
  await assert.rejects(() => uploadBuildGuide("s1", oversized), /too large/);

  const exactLimit = new File([new Uint8Array(5_000_000)], "ok.build");
  assert.strictEqual((await uploadBuildGuide("s1", exactLimit))?.name, "uploaded");
  assert.deepStrictEqual(parseJsonBody(calls[4]), {
    session_id: "s1",
    filename: "ok.build",
    content_base64: "QUJD",
  });

  readerShouldFail = true;
  await assert.rejects(() => uploadBuildGuide("s1", new File(["x"], "fail.build")), /could not be read/);
  readerShouldFail = false;

  assert.strictEqual((await setBuildGuideStage("s1", 1))?.name, "staged");
  assert.strictEqual(calls[5].url, "/api/build-guide/stage");
  assert.deepStrictEqual(parseJsonBody(calls[5]), { session_id: "s1", stage: 1 });

  assert.strictEqual(await deleteBuildGuide("a/b"), null);
  assert.strictEqual(calls[6].url, "/api/build-guide?session_id=a%2Fb");
  assert.strictEqual(calls[6].init?.method, "DELETE");
});
