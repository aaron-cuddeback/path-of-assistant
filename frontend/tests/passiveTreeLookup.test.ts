import assert from "node:assert/strict";
import test from "node:test";
import type { PassivePlan, TreeLayoutData, TreeLayoutNode } from "../src/lib/api";
import {
  WEAPON_SET_COLORS,
  buildPassiveNodeLookup,
  computeDistancesFromAllocated,
  findShortestPathToNode,
  getCachedPassiveTreeLayout,
  getSectionIntentAtOffset,
  loadPassiveTreeLayout,
  parseHeadingSections,
  resolveMatchedNodeWithAction,
} from "../src/lib/passiveTreeLookup";
import { jsonResponse, mockFetch } from "./helpers";

function makeNode(id: string, t: TreeLayoutNode["t"], n: string): TreeLayoutNode {
  return { id, x: 0, y: 0, t, n, s: [] };
}

function sampleLayout(): TreeLayoutData {
  return {
    version: "1",
    nodes: [
      makeNode("root", "start", "Start"),
      makeNode("s1", "small", " Dex "),
      makeNode("n1", "notable", "Honed Instincts"),
      makeNode("n2", "notable", "Honed Instincts"),
      makeNode("n3", "notable", "Honed Instincts"),
      makeNode("k1", "keystone", "Chaos Inoculation"),
      makeNode("w1", "notable", "Hunter"),
      makeNode("arc", "notable", "Arc"),
      makeNode("m1", "notable", "Mind"),
      makeNode("m2", "keystone", "Mind Over Matter"),
      makeNode("p1", "notable", "Path of the Savant"),
      makeNode("sh", "notable", "Ox"),
    ],
    edges: [
      ["root", "s1"],
      ["s1", "n2"],
      ["n2", "k1"],
      ["k1", "n1"],
      ["root", "n3"],
    ],
  };
}

function samplePlan(addIds: string[], removeIds: string[]): PassivePlan {
  const toPlanNode = (id: string) => ({
    id,
    name: id,
    type: "notable",
    weapon_set: 0,
    step: 1,
    stats: [],
  });
  return {
    ok: true,
    goal: "dps",
    mode: "respec",
    points: 2,
    active_weapon_set: 0,
    build_id: "b1",
    dps_stat: "TotalDPS",
    main_skill: "Arc",
    add: addIds.map(toPlanNode),
    remove: removeIds.map(toPlanNode),
    points_left: 0,
    before: { dps: 100, ehp: 200 },
    after: { dps: 120, ehp: 210 },
    dps_pct: 20,
    ehp_pct: 5,
    changes: [],
    other_sets: [],
    kept_not_calculated: [],
    search_complete: true,
  };
}

test("loadPassiveTreeLayout normalizes keys, deduplicates concurrent calls, caches results, and evicts failures", async (t) => {
  let rejectFirst = true;
  const { calls } = mockFetch(t, (call) => {
    if (call.url.includes("Titan") && rejectFirst) {
      rejectFirst = false;
      return new Response(null, { status: 503 });
    }
    return jsonResponse({ version: "v1", nodes: [], edges: [] });
  });

  assert.strictEqual(WEAPON_SET_COLORS.length, 4);
  assert.strictEqual(getCachedPassiveTreeLayout("Ranger", "Deadeye"), null);

  const [a, b] = await Promise.all([
    loadPassiveTreeLayout(" Ranger ", " Deadeye ", " EN "),
    loadPassiveTreeLayout("ranger", "deadeye", "en"),
  ]);
  assert.strictEqual(a, b);
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(getCachedPassiveTreeLayout("RANGER", "DEADEYE", "en"), a);

  await assert.rejects(() => loadPassiveTreeLayout("Warrior", "Titan", "de"), /503/);
  assert.strictEqual((await loadPassiveTreeLayout("Warrior", "Titan", "de")).version, "v1");
  assert.strictEqual(calls.length, 3);
});

test("buildPassiveNodeLookup enforces 3-char minimum and sorts longer overlapping names first in regex", () => {
  const empty = buildPassiveNodeLookup({ version: "1", nodes: [makeNode("s", "small", "Dexterity")], edges: [] });
  assert.strictEqual(empty.regex, null);

  const lookup = buildPassiveNodeLookup(sampleLayout());
  assert.strictEqual(lookup.byLowerName.has("ox"), false);
  assert.strictEqual(lookup.byLowerName.has("arc"), true);
  assert.strictEqual(lookup.byLowerName.has("dex"), false);
  assert.strictEqual(lookup.byLowerName.get("honed instincts")?.length, 3);

  const firstOverlap = Array.from("allocate Mind Over Matter".matchAll(lookup.regex ?? /$.^/));
  assert.strictEqual(firstOverlap[0]?.[0], "Mind Over Matter");

  const cjkTurkish = Array.from("Honed Instincts'ten ve 次のHoned InstinctsとNotHoned Instincts".matchAll(lookup.regex ?? /$.^/));
  assert.strictEqual(cjkTurkish.length, 2);
});

test("computeDistancesFromAllocated and findShortestPathToNode compute multi-source BFS distances and paths", () => {
  const lookup = buildPassiveNodeLookup(sampleLayout());
  assert.strictEqual(computeDistancesFromAllocated(lookup.adj, new Set()).size, 0);

  const dist = computeDistancesFromAllocated(lookup.adj, new Set(["root", "ghost"]));
  assert.strictEqual(dist.get("root"), 0);
  assert.strictEqual(dist.get("n3"), 1);
  assert.strictEqual(dist.get("n1"), 4);

  assert.strictEqual(findShortestPathToNode(lookup.adj, new Set(["ghost"]), "n2"), null);
  assert.strictEqual(findShortestPathToNode(lookup.adj, new Set(["root"]), "unknown"), null);
  assert.strictEqual(findShortestPathToNode(lookup.adj, new Set(["root"]), "w1"), null);
  assert.deepStrictEqual(findShortestPathToNode(lookup.adj, new Set(["root"]), "n3"), {
    path: ["root", "n3"],
    points: 1,
  });
});

test("parseHeadingSections and getSectionIntentAtOffset handle exact offsets, tilde fences, tables, and bold rows", () => {
  const md = [
    "## Remove dead-end passives",
    "| Chaos Inoculation |",
    "**Honed Instincts**",
    "~~~",
    "## Allocate everything",
    "~~~",
    "Plain paragraph mentions Honed Instincts.",
    "**Take next:**",
    "1. Honed Instincts",
  ].join("\n");

  const sections = parseHeadingSections(md);
  const listOffset = md.indexOf("1. Honed");
  assert.strictEqual(getSectionIntentAtOffset(sections), "neutral");
  assert.strictEqual(getSectionIntentAtOffset([], 0), "neutral");
  assert.strictEqual(getSectionIntentAtOffset(sections, 0), "remove");
  assert.strictEqual(getSectionIntentAtOffset(sections, md.indexOf("| Chaos")), "remove");
  assert.strictEqual(getSectionIntentAtOffset(sections, md.indexOf("**Honed")), "remove");
  assert.strictEqual(getSectionIntentAtOffset(sections, md.indexOf("Plain paragraph")), "neutral");
  assert.strictEqual(getSectionIntentAtOffset(sections, listOffset), "add");
  assert.strictEqual(getSectionIntentAtOffset(sections, listOffset - 1), "add");
});

test("resolveMatchedNodeWithAction validates single-word emphasis, multi-word casing, and PassivePlan rules", () => {
  const lookup = buildPassiveNodeLookup(sampleLayout());

  assert.strictEqual(resolveMatchedNodeWithAction(lookup, "hunter", "take ", "", "add", new Set(), undefined, true), null);
  assert.strictEqual(resolveMatchedNodeWithAction(lookup, "Hunter", "take ", "", "add", new Set(), undefined, false), null);
  assert.strictEqual(resolveMatchedNodeWithAction(lookup, "Path of the savant", "take ", "", "add"), null);
  assert.strictEqual(
    resolveMatchedNodeWithAction(lookup, "path of the savant", "take ", "", "neutral", new Set(), undefined, true)?.action,
    "add"
  );
  assert.strictEqual(resolveMatchedNodeWithAction(lookup, "Path OF THE Savant", "take ", "", "neutral")?.action, "add");

  const forcedRefund = resolveMatchedNodeWithAction({
    lookup,
    matchedText: "Chaos Inoculation",
    beforeText: "keep ",
    afterText: "",
    sectionIntent: "keep",
    allocatedIds: new Set(["k1"]),
    plan: samplePlan([], ["k1"]),
  });
  assert.strictEqual(forcedRefund?.action, "remove");

  const conflictingPlan = resolveMatchedNodeWithAction(
    lookup,
    "Honed Instincts",
    "allocate ",
    "",
    "remove",
    new Set(["n1"]),
    new Map([["n2", 2], ["n3", 5]]),
    false,
    samplePlan(["n3"], ["n1"])
  );
  assert.strictEqual(conflictingPlan?.node.id, "n2");
  assert.strictEqual(conflictingPlan?.action, "add");
});

test("resolveMatchedNodeWithAction handles sentence newlines, Turkish colons/clauses, landmarks, and tie distances", () => {
  const lookup = buildPassiveNodeLookup(sampleLayout());
  const allocated = new Set(["root", "k1"]);

  const tieDist = new Map<string, number>([["n1", 2], ["n2", 2], ["n3", 4]]);
  const tiePick = resolveMatchedNodeWithAction(
    lookup,
    "Honed Instincts",
    "Remove Arc.\nallocate ",
    "",
    "remove",
    allocated,
    tieDist
  );
  assert.strictEqual(tiePick?.node.id, "n1");
  assert.strictEqual(tiePick?.action, "add");

  const afterLandmark = resolveMatchedNodeWithAction(lookup, "Honed Instincts", "allocate ", "'ten geç", "add", allocated);
  assert.strictEqual(afterLandmark?.action, "neutral");

  const sectionRemove = resolveMatchedNodeWithAction(lookup, "Chaos Inoculation", ": ", ", çıkarın", "remove", allocated);
  assert.strictEqual(sectionRemove?.action, "remove");

  const trColonZero = resolveMatchedNodeWithAction(lookup, "Chaos Inoculation", "Çıkar: ", "", "neutral", allocated);
  assert.strictEqual(trColonZero?.action, "remove");

  const trImmediateAfter = resolveMatchedNodeWithAction(lookup, "Chaos Inoculation", "", "çıkarın veya ekleyin", "neutral", allocated);
  assert.strictEqual(trImmediateAfter?.action, "remove");
});
