import { PassivePlan, TreeLayoutData, TreeLayoutNode, getPassiveTreeLayout } from "./api";

/** "neutral": not allocated, and the text does not clearly say to take it. */
export type PassiveNodeAction = "add" | "remove" | "allocated" | "neutral";
export type SectionIntent = "add" | "remove" | "keep" | "neutral";

export interface PassiveNodeHighlight {
  node: TreeLayoutNode;
  nodes: TreeLayoutNode[];
  action: PassiveNodeAction;
  pinned?: boolean;
}

export interface PassiveNodeLookup {
  layout: TreeLayoutData;
  nodeMap: Map<string, TreeLayoutNode>;
  adj: Map<string, string[]>;
  byLowerName: Map<string, TreeLayoutNode[]>;
  regex: RegExp | null;
}

/** Allocated passives by weapon set: 0 is shared by all sets. */
export const WEAPON_SET_COLORS = ["#f0c665", "#38bdf8", "#a78bfa", "#f0abfc"] as const;

const layoutCache = new Map<string, TreeLayoutData>();
const inFlightCache = new Map<string, Promise<TreeLayoutData>>();

function cacheKey(characterClass: string, ascendancy: string, lang = "en"): string {
  return `${characterClass.trim().toLowerCase()}:${ascendancy.trim().toLowerCase()}:${lang.trim().toLowerCase()}`;
}

export function getCachedPassiveTreeLayout(
  characterClass: string,
  ascendancy: string,
  lang = "en"
): TreeLayoutData | null {
  return layoutCache.get(cacheKey(characterClass, ascendancy, lang)) ?? null;
}

export async function loadPassiveTreeLayout(
  characterClass: string,
  ascendancy: string,
  lang = "en"
): Promise<TreeLayoutData> {
  const key = cacheKey(characterClass, ascendancy, lang);
  const cached = layoutCache.get(key);
  if (cached) return cached;

  const existing = inFlightCache.get(key);
  if (existing) return existing;

  const promise = getPassiveTreeLayout(characterClass, ascendancy, lang)
    .then((data) => {
      layoutCache.set(key, data);
      inFlightCache.delete(key);
      return data;
    })
    .catch((err) => {
      inFlightCache.delete(key);
      throw err;
    });

  inFlightCache.set(key, promise);
  return promise;
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function isLinkablePassiveNode(node: TreeLayoutNode): boolean {
  return node.t === "keystone" || node.t === "notable";
}

function indexLinkableNode(
  node: TreeLayoutNode,
  byLowerName: Map<string, TreeLayoutNode[]>,
  uniqueNames: Set<string>
): void {
  if (!isLinkablePassiveNode(node)) return;
  const name = (node.n || "").trim();
  if (name.length < 3) return;
  const lower = name.toLowerCase();
  const list = byLowerName.get(lower);
  if (list) list.push(node);
  else byLowerName.set(lower, [node]);
  uniqueNames.add(name);
}

function appendNeighbor(adj: Map<string, string[]>, from: string, to: string): void {
  const list = adj.get(from);
  if (list) list.push(to);
  else adj.set(from, [to]);
}

function buildAdjacencyMap(edges: [string, string][]): Map<string, string[]> {
  const adj = new Map<string, string[]>();
  for (const [a, b] of edges) {
    appendNeighbor(adj, a, b);
    appendNeighbor(adj, b, a);
  }
  return adj;
}

function compilePassiveNameRegex(uniqueNames: Set<string>): RegExp | null {
  if (uniqueNames.size === 0) return null;
  const sorted = Array.from(uniqueNames).sort((a, b) => b.length - a.length);
  const pattern = sorted.map(escapeRegExp).join("|");
  // Only Latin / Cyrillic letters continue a word here: Chinese and Japanese text has no spaces
  // around the name, and Turkish adds its endings after an apostrophe ("Honed Instincts'ten").
  const letter = "[\\p{Script=Latin}\\p{Script=Cyrillic}\\p{N}]";
  return new RegExp(`(?<!${letter})(${pattern})(?!${letter})`, "giu");
}

export function buildPassiveNodeLookup(layout: TreeLayoutData): PassiveNodeLookup {
  const nodeMap = new Map<string, TreeLayoutNode>();
  const byLowerName = new Map<string, TreeLayoutNode[]>();
  const uniqueNames = new Set<string>();

  for (const node of layout.nodes) {
    nodeMap.set(node.id, node);
    indexLinkableNode(node, byLowerName, uniqueNames);
  }

  return {
    layout,
    nodeMap,
    adj: buildAdjacencyMap(layout.edges),
    byLowerName,
    regex: compilePassiveNameRegex(uniqueNames),
  };
}

function enqueueDistanceNeighbors(
  neighbors: string[] | undefined,
  nextDist: number,
  dist: Map<string, number>,
  queue: string[]
): void {
  if (!neighbors) return;
  for (const next of neighbors) {
    if (!dist.has(next)) {
      dist.set(next, nextDist);
      queue.push(next);
    }
  }
}

/**
 * Multi-source BFS distances from all allocated nodes to every reachable node.
 * Computed once per build so duplicate small node names resolve to the nearest one.
 */
export function computeDistancesFromAllocated(
  adj: Map<string, string[]>,
  allocatedIds: ReadonlySet<string>
): Map<string, number> {
  const dist = new Map<string, number>();
  const queue: string[] = [];
  for (const id of allocatedIds) {
    if (adj.has(id)) {
      dist.set(id, 0);
      queue.push(id);
    }
  }

  for (let head = 0; head < queue.length; head++) {
    const curr = queue[head];
    const d = dist.get(curr) ?? 0;
    enqueueDistanceNeighbors(adj.get(curr), d + 1, dist, queue);
  }

  return dist;
}

// Cues are only known for English and Turkish. Everything else stays without an intent, which shows
// a neutral link: better no colour than a wrong red or green.
const cue = (words: string) => new RegExp(`(?<!\\p{L})(?:${words})(?!\\p{L})`, "giu");

const NOT = "(?:don['’]t|do\\s+not|never|avoid|no\\s+need\\s+to|instead\\s+of)\\s+";
const REMOVE_WORDS =
  "remove|removing|drop|dropping|unspec|unspecc?ing|refund|refunding|cut(?!\\s+down)|cutting|respec\\s+out(?:\\s+of)?|replace|swap\\s+out|instead\\s+of";
const ADD_WORDS =
  "add|adding|(?<!you\\s)(?<!damage\\s)take(?!\\s+(?:a\\s+look|advantage|less|more|damage|care|note|into|\\d+%))|taking(?!\\s+(?:less|more|damage))|allocate|allocating|grab|grabbing|pick\\s+up|spec(?:\\s+into)?|path\\s+to|anoint|next\\s+\\d*\\s*(?:points?|nodes?|passives?)";

const REMOVE_CUE_RE = cue(REMOVE_WORDS);
const ADD_CUE_RE = cue(ADD_WORDS);
const KEEP_CUE_RE = cue(`${NOT}(?:${REMOVE_WORDS})|keep|leave\\s+allocated`);
const NOT_ADD_CUE_RE = cue(`(?:${NOT}|skip\\s+)(?:${ADD_WORDS})|skip`);

// Exact verb forms: a bare stem would also match "silah" (weapon), "açık" (open) or "silence".
const TR_REMOVE_CUE_RE = cue(
  "gereksiz|ölü\\s+uç|çıkar(?:ın|ınız|ıp|abil\\p{L}*|ıl(?!ma)\\p{L}*|malı\\p{L}*|manı|manız|mak)?|sil(?:in|iniz|ip|ebil\\p{L}*|inebil\\p{L}*|inecek\\p{L}*|meli\\p{L}*|mek)?|iptal|kaldır(?:ın|ınız|ıp|abil\\p{L}*|ıl(?!ma)\\p{L}*|malı\\p{L}*|mak)?|geri\\s+al(?:ın|abil\\p{L}*|ınabil\\p{L}*|malı\\p{L}*|mak)?"
);
const TR_ADD_CUE_RE = cue(
  "önerilen|sonraki\\s+\\d*\\s*(?:puan|node|pasif)\\p{L}*|ekle(?:yin|yiniz|yip|yebil\\p{L}*|meli\\p{L}*|nebil\\p{L}*|necek\\p{L}*|me|mek)?|al(?:ın|abil\\p{L}*|ınabil\\p{L}*|malı\\p{L}*|manı|manız)?|aç(?:ın|ınız|ıp|abil\\p{L}*|malı\\p{L}*|mak)?"
);
const TR_KEEP_CUE_RE = cue(
  "dokunma(?:yın|yınız)?|çıkarma(?:yın|yınız)?|silme(?:yin|yiniz)?|kaldırma(?:yın|yınız)?|bırakma(?:yın|yınız)?|koru(?:yun|yunuz)?|kalsın"
);
const TR_NOT_ADD_CUE_RE = cue("alma(?:yın|yınız)?|ekleme(?:yin|yiniz)|açma(?:yın|yınız)?");

// The name is only a landmark: "near X", "X yanından", "X'ten"
const LANDMARK_AFTER_RE =
  /^\s*(?:['’](?:ten|tan|den|dan|te|ta|de|da)(?!\p{L})|(?:yanından|yanında|çevresinde|tarafından|doğru|yakınında)(?!\p{L}))/iu;
const LANDMARK_BEFORE_RE =
  /(?<!\p{L})(?:near|next\s+to|behind|past|through|via|towards?|leading\s+to|closer?\s+to)\s+(?:the\s+)?$/iu;

const SENTENCE_END_RE = /[.!?;](?=\s|$)|[。！？；\n]/g;

/** Where the last cue ends, so that "don't remove" beats the "remove" inside it. */
function lastCueEnd(text: string, re: RegExp): number {
  let last = -1;
  for (const m of text.matchAll(re)) last = m.index + m[0].length;
  return last;
}

function strongestIntent(
  text: string,
  cues: { keep: RegExp; notAdd: RegExp; remove: RegExp; add: RegExp },
  pick: (text: string, re: RegExp) => number = lastCueEnd
): SectionIntent | null {
  let best = -1;
  let intent: SectionIntent | null = null;
  // Negated cues first: on a tie they win
  for (const [re, value] of [
    [cues.keep, "keep"],
    [cues.notAdd, "neutral"],
    [cues.remove, "remove"],
    [cues.add, "add"],
  ] as const) {
    const at = pick(text, re);
    if (at > best) {
      best = at;
      intent = value;
    }
  }
  return intent;
}

const EN_CUES = { keep: KEEP_CUE_RE, notAdd: NOT_ADD_CUE_RE, remove: REMOVE_CUE_RE, add: ADD_CUE_RE };
const TR_CUES = {
  keep: TR_KEEP_CUE_RE,
  notAdd: TR_NOT_ADD_CUE_RE,
  remove: TR_REMOVE_CUE_RE,
  add: TR_ADD_CUE_RE,
};

/** Intent of a heading or of a line that introduces a list. */
function classifyIntentText(text: string): SectionIntent {
  return strongestIntent(text, EN_CUES) ?? strongestIntent(text, TR_CUES) ?? "neutral";
}

function firstCueRank(text: string, re: RegExp): number {
  const at = text.search(re);
  return at < 0 ? -1 : text.length - at;
}

function turkishLocalIntent(beforeClause: string, afterText: string): SectionIntent | null {
  const end = afterText.search(/[,.!?;:\n]/);
  const clause = end < 0 ? afterText : afterText.slice(0, end);
  const afterIntent = strongestIntent(clause, TR_CUES, firstCueRank);
  if (afterIntent) return afterIntent;
  const colon = beforeClause.lastIndexOf(":");
  return colon >= 0 ? strongestIntent(beforeClause.slice(0, colon), TR_CUES) : null;
}

/**
 * Intent of the sentence around a name, or null when it has no cue. English says it before the name
 * ("remove X"), Turkish after it ("X'i çıkar") or in front of a colon ("Çıkar: X").
 */
function localIntent(beforeText: string, afterText: string): SectionIntent | null {
  let start = 0;
  for (const m of beforeText.matchAll(SENTENCE_END_RE)) start = m.index + 1;
  const before = beforeText.slice(start);
  return strongestIntent(before, EN_CUES) ?? turkishLocalIntent(before, afterText);
}

export interface HeadingSection {
  offset: number;
  intent: SectionIntent;
}

interface SectionParseState {
  heading: SectionIntent;
  intro: SectionIntent | null;
}

function resolveParagraphIntent(line: string, state: SectionParseState): SectionIntent {
  const introIntent = /:[*_\s]*$/.test(line) ? classifyIntentText(line) : "neutral";
  state.intro = introIntent === "neutral" ? null : introIntent;
  if (state.intro) return state.intro;
  return /^(?:\*\*|__)/.test(line) ? state.heading : "neutral";
}

function advanceSectionLine(line: string, state: SectionParseState): SectionIntent {
  const title = /^#{1,6}\s+(.+)$/.exec(line);
  if (title) {
    state.heading = classifyIntentText(title[1]);
    state.intro = null;
    return state.heading;
  }
  if (/^(?:\s|[-*+]\s|\d+[.)]\s|\|)/.test(line)) {
    return state.intro ?? state.heading;
  }
  return resolveParagraphIntent(line, state);
}

/**
 * What a heading, or a line like "**Remove these:**", says about the entries below it: list items,
 * table rows and lines that start with a bold name. Other paragraphs only talk about passives.
 */
export function parseHeadingSections(markdown: string): HeadingSection[] {
  const sections: HeadingSection[] = [];
  const state: SectionParseState = { heading: "neutral", intro: null };
  let inFence = false;
  let offset = 0;
  for (const line of markdown.split("\n")) {
    const start = offset;
    offset += line.length + 1;
    if (/^\s*(?:```|~~~)/.test(line)) inFence = !inFence;
    if (!inFence && line.trim()) {
      sections.push({ offset: start, intent: advanceSectionLine(line, state) });
    }
  }
  return sections;
}

export function getSectionIntentAtOffset(
  sections: HeadingSection[],
  offset?: number
): SectionIntent {
  if (offset == null || sections.length === 0) return "neutral";
  let intent: SectionIntent = "neutral";
  for (const s of sections) {
    if (s.offset <= offset) intent = s.intent;
    else break;
  }
  return intent;
}

function isTitleCasedPhrase(text: string): boolean {
  return text.split(" ").every((word) => word.length < 4 || word[0] !== word[0].toLowerCase());
}

/** Many names are ordinary words ("Hunter", "Rapier", "open mind"), so prose needs a clear sign. */
function looksLikeName(matched: string, canonical: string, inEmphasis: boolean): boolean {
  if (!canonical.includes(" ")) return inEmphasis && matched === canonical;
  return inEmphasis || matched === canonical || isTitleCasedPhrase(matched);
}

export interface ResolveMatchedNodeOptions {
  lookup: PassiveNodeLookup;
  matchedText: string;
  beforeText: string;
  afterText: string;
  sectionIntent: SectionIntent;
  allocatedIds?: ReadonlySet<string>;
  allocatedDistances?: ReadonlyMap<string, number>;
  inEmphasis?: boolean;
  plan?: PassivePlan | null;
}

type LegacyResolveMatchedNodeArgs = [
  lookup: PassiveNodeLookup,
  matchedText: string,
  beforeText: string,
  afterText: string,
  sectionIntent: SectionIntent,
  allocatedIds?: ReadonlySet<string>,
  allocatedDistances?: ReadonlyMap<string, number>,
  inEmphasis?: boolean,
  plan?: PassivePlan | null,
];

export interface ResolvedPassiveMatch {
  node: TreeLayoutNode;
  nodes: TreeLayoutNode[];
  action: PassiveNodeAction;
}

function normalizeResolveOptions(
  args: [options: ResolveMatchedNodeOptions] | LegacyResolveMatchedNodeArgs
): ResolveMatchedNodeOptions {
  if (args.length === 1) return args[0];
  return {
    lookup: args[0],
    matchedText: args[1],
    beforeText: args[2],
    afterText: args[3],
    sectionIntent: args[4],
    allocatedIds: args[5],
    allocatedDistances: args[6],
    inEmphasis: args[7],
    plan: args[8],
  };
}

function filterPlanMatches(
  candidates: TreeLayoutNode[],
  planNodes: { id: string }[],
  allocatedIds: ReadonlySet<string> | undefined,
  wantAllocated: boolean
): TreeLayoutNode[] {
  const planIds = new Set(planNodes.map((n) => n.id));
  return candidates.filter((c) => Boolean(allocatedIds?.has(c.id)) === wantAllocated && planIds.has(c.id));
}

function resolveFromPassivePlan(
  candidates: TreeLayoutNode[],
  plan: PassivePlan | null | undefined,
  allocatedIds?: ReadonlySet<string>
): ResolvedPassiveMatch | null {
  if (!plan) return null;
  const take = filterPlanMatches(candidates, plan.add, allocatedIds, false);
  const refund = filterPlanMatches(candidates, plan.remove, allocatedIds, true);
  if (take.length > 0 && refund.length === 0) return { node: take[0], nodes: take, action: "add" };
  if (refund.length > 0 && take.length === 0) return { node: refund[0], nodes: refund, action: "remove" };
  return null;
}

function resolveEffectiveIntent(opts: ResolveMatchedNodeOptions): SectionIntent {
  if (LANDMARK_AFTER_RE.test(opts.afterText) || LANDMARK_BEFORE_RE.test(opts.beforeText)) {
    return "neutral";
  }
  return localIntent(opts.beforeText, opts.afterText) ?? opts.sectionIntent;
}

function pickNearest(
  nodes: TreeLayoutNode[],
  distances?: ReadonlyMap<string, number>
): TreeLayoutNode {
  let best = nodes[0];
  let bestDist = distances?.get(best.id) ?? Infinity;
  for (let i = 1; i < nodes.length; i++) {
    const d = distances?.get(nodes[i].id) ?? Infinity;
    if (d < bestDist) {
      bestDist = d;
      best = nodes[i];
    }
  }
  return best;
}

function selectCandidateByIntent(
  candidates: TreeLayoutNode[],
  intent: SectionIntent,
  allocatedIds?: ReadonlySet<string>,
  allocatedDistances?: ReadonlyMap<string, number>
): ResolvedPassiveMatch {
  const allocated = candidates.filter((c) => allocatedIds?.has(c.id));
  const others = candidates.filter((c) => !allocatedIds?.has(c.id));
  const preferUnallocated = intent === "add" || allocated.length === 0;
  if (others.length > 0 && preferUnallocated) {
    const nearest = pickNearest(others, allocatedDistances);
    return { node: nearest, nodes: [nearest], action: intent === "add" ? "add" : "neutral" };
  }
  return {
    node: allocated[0],
    nodes: allocated,
    action: intent === "remove" ? "remove" : "allocated",
  };
}

/**
 * The node(s) and the action for a passive name in a reply. The sentence decides before the section.
 * Red and green need a clear cue that also fits the build: only allocated passives can be removed and
 * only others added. Without one, allocated passives are gold and the rest neutral.
 */
export function resolveMatchedNodeWithAction(
  ...args: [options: ResolveMatchedNodeOptions] | LegacyResolveMatchedNodeArgs
): ResolvedPassiveMatch | null {
  const opts = normalizeResolveOptions(args);
  const candidates = opts.lookup.byLowerName.get(opts.matchedText.toLowerCase());
  if (!candidates || candidates.length === 0) return null;
  if (!looksLikeName(opts.matchedText, candidates[0].n.trim(), Boolean(opts.inEmphasis))) return null;

  // The answer came with PoB2's plan: that says what to take and refund, whatever the reply's language
  const planned = resolveFromPassivePlan(candidates, opts.plan, opts.allocatedIds);
  if (planned) return planned;

  const intent = resolveEffectiveIntent(opts);
  return selectCandidateByIntent(candidates, intent, opts.allocatedIds, opts.allocatedDistances);
}

function seedPathRoots(
  adj: Map<string, string[]>,
  allocatedIds: ReadonlySet<string>
): { parent: Map<string, string | null>; queue: string[] } {
  const parent = new Map<string, string | null>();
  const queue: string[] = [];
  for (const id of allocatedIds) {
    if (adj.has(id)) {
      parent.set(id, null);
      queue.push(id);
    }
  }
  return { parent, queue };
}

function expandPathNeighbors(
  curr: string,
  neighbors: string[] | undefined,
  targetId: string,
  state: { parent: Map<string, string | null>; queue: string[] }
): boolean {
  if (!neighbors) return false;
  for (const next of neighbors) {
    if (state.parent.has(next)) continue;
    state.parent.set(next, curr);
    if (next === targetId) return true;
    state.queue.push(next);
  }
  return false;
}

function reconstructPath(parent: Map<string, string | null>, targetId: string): string[] {
  const path: string[] = [];
  let cur: string | null | undefined = targetId;
  while (cur != null) {
    path.push(cur);
    cur = parent.get(cur);
  }
  path.reverse();
  return path;
}

/**
 * Multi-source BFS from all currently allocated nodes to `targetId`.
 * Returns the ordered path (including the anchor allocated node at index 0 and targetId at the end)
 * and the number of new passive points required, or null if unreachable.
 */
export function findShortestPathToNode(
  adj: Map<string, string[]>,
  allocatedIds: ReadonlySet<string>,
  targetId: string
): { path: string[]; points: number } | null {
  if (allocatedIds.size === 0 || allocatedIds.has(targetId)) return null;
  if (!adj.has(targetId)) return null;

  const state = seedPathRoots(adj, allocatedIds);
  for (let head = 0; head < state.queue.length; head++) {
    const curr = state.queue[head];
    if (expandPathNeighbors(curr, adj.get(curr), targetId, state)) {
      const path = reconstructPath(state.parent, targetId);
      return { path, points: Math.max(0, path.length - 1) };
    }
  }
  return null;
}
