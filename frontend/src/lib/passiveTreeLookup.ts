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

export function buildPassiveNodeLookup(layout: TreeLayoutData): PassiveNodeLookup {
  const nodeMap = new Map<string, TreeLayoutNode>();
  const adj = new Map<string, string[]>();
  const byLowerName = new Map<string, TreeLayoutNode[]>();
  const uniqueNames = new Set<string>();

  for (const node of layout.nodes) {
    nodeMap.set(node.id, node);
    if (node.t === "keystone" || node.t === "notable") {
      const name = (node.n || "").trim();
      if (name.length >= 3) {
        const lower = name.toLowerCase();
        const list = byLowerName.get(lower);
        if (list) list.push(node);
        else byLowerName.set(lower, [node]);
        uniqueNames.add(name);
      }
    }
  }

  for (const [a, b] of layout.edges) {
    let listA = adj.get(a);
    if (!listA) {
      listA = [];
      adj.set(a, listA);
    }
    listA.push(b);

    let listB = adj.get(b);
    if (!listB) {
      listB = [];
      adj.set(b, listB);
    }
    listB.push(a);
  }

  let regex: RegExp | null = null;
  if (uniqueNames.size > 0) {
    const sorted = Array.from(uniqueNames).sort((a, b) => b.length - a.length);
    const pattern = sorted.map(escapeRegExp).join("|");
    // Only Latin / Cyrillic letters continue a word here: Chinese and Japanese text has no spaces
    // around the name, and Turkish adds its endings after an apostrophe ("Honed Instincts'ten").
    const letter = "[\\p{Script=Latin}\\p{Script=Cyrillic}\\p{N}]";
    regex = new RegExp(`(?<!${letter})(${pattern})(?!${letter})`, "giu");
  }

  return { layout, nodeMap, adj, byLowerName, regex };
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
  if (allocatedIds.size === 0) return dist;

  const queue: string[] = [];
  for (const id of allocatedIds) {
    if (adj.has(id)) {
      dist.set(id, 0);
      queue.push(id);
    }
  }

  let head = 0;
  while (head < queue.length) {
    const curr = queue[head++];
    const d = dist.get(curr)!;
    const neighbors = adj.get(curr);
    if (!neighbors) continue;
    for (const next of neighbors) {
      if (!dist.has(next)) {
        dist.set(next, d + 1);
        queue.push(next);
      }
    }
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
export function classifyIntentText(text: string): SectionIntent {
  return strongestIntent(text, EN_CUES) ?? strongestIntent(text, TR_CUES) ?? "neutral";
}

/**
 * Intent of the sentence around a name, or null when it has no cue. English says it before the name
 * ("remove X"), Turkish after it ("X'i çıkar") or in front of a colon ("Çıkar: X").
 */
function localIntent(beforeText: string, afterText: string): SectionIntent | null {
  let start = 0;
  for (const m of beforeText.matchAll(SENTENCE_END_RE)) start = m.index + 1;
  const before = beforeText.slice(start);
  const english = strongestIntent(before, EN_CUES);
  if (english) return english;

  const end = afterText.search(/[,.!?;:\n]/);
  const clause = end < 0 ? afterText : afterText.slice(0, end);
  const firstCue = (text: string, re: RegExp) => {
    const at = text.search(re);
    return at < 0 ? -1 : text.length - at;
  };
  const colon = before.lastIndexOf(":");
  return (
    strongestIntent(clause, TR_CUES, firstCue) ??
    (colon >= 0 ? strongestIntent(before.slice(0, colon), TR_CUES) : null)
  );
}

export interface HeadingSection {
  offset: number;
  intent: SectionIntent;
}

/**
 * What a heading, or a line like "**Remove these:**", says about the entries below it: list items,
 * table rows and lines that start with a bold name. Other paragraphs only talk about passives.
 */
export function parseHeadingSections(markdown: string): HeadingSection[] {
  const sections: HeadingSection[] = [];
  let heading: SectionIntent = "neutral";
  let intro: SectionIntent | null = null;
  let inFence = false;
  let offset = 0;
  for (const line of markdown.split("\n")) {
    const start = offset;
    offset += line.length + 1;
    if (/^\s*(?:```|~~~)/.test(line)) inFence = !inFence;
    if (inFence || !line.trim()) continue;
    const title = /^#{1,6}\s+(.+)$/.exec(line);
    const isListEntry = /^(?:\s|[-*+]\s|\d+[.)]\s|\|)/.test(line);
    let intent: SectionIntent;
    if (title) {
      intent = heading = classifyIntentText(title[1]);
      intro = null;
    } else if (isListEntry) {
      intent = intro ?? heading;
    } else {
      const introIntent = /:[*_\s]*$/.test(line) ? classifyIntentText(line) : "neutral";
      intro = introIntent === "neutral" ? null : introIntent;
      intent = intro ?? (/^(?:\*\*|__)/.test(line) ? heading : "neutral");
    }
    sections.push({ offset: start, intent });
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

/** Many names are ordinary words ("Hunter", "Rapier", "open mind"), so prose needs a clear sign. */
function looksLikeName(matched: string, canonical: string, inEmphasis: boolean): boolean {
  if (!canonical.includes(" ")) return inEmphasis && matched === canonical;
  return (
    inEmphasis ||
    matched === canonical ||
    matched.split(" ").every((word) => word.length < 4 || word[0] !== word[0].toLowerCase())
  );
}

/**
 * The node(s) and the action for a passive name in a reply. The sentence decides before the section.
 * Red and green need a clear cue that also fits the build: only allocated passives can be removed and
 * only others added. Without one, allocated passives are gold and the rest neutral.
 */
export function resolveMatchedNodeWithAction(
  lookup: PassiveNodeLookup,
  matchedText: string,
  beforeText: string,
  afterText: string,
  sectionIntent: SectionIntent,
  allocatedIds?: ReadonlySet<string>,
  allocatedDistances?: ReadonlyMap<string, number>,
  inEmphasis = false,
  plan?: PassivePlan | null
): { node: TreeLayoutNode; nodes: TreeLayoutNode[]; action: PassiveNodeAction } | null {
  const candidates = lookup.byLowerName.get(matchedText.toLowerCase());
  if (!candidates || candidates.length === 0) return null;
  if (!looksLikeName(matchedText, candidates[0].n.trim(), inEmphasis)) return null;

  // The answer came with PoB2's plan: that says what to take and refund, whatever the reply's language
  if (plan) {
    const inPlan = (list: { id: string }[], allocated: boolean) =>
      candidates.filter((c) => Boolean(allocatedIds?.has(c.id)) === allocated && list.some((n) => n.id === c.id));
    const take = inPlan(plan.add, false);
    const refund = inPlan(plan.remove, true);
    if (take.length > 0 && refund.length === 0) return { node: take[0], nodes: take, action: "add" };
    if (refund.length > 0 && take.length === 0) return { node: refund[0], nodes: refund, action: "remove" };
  }

  const isLandmark = LANDMARK_AFTER_RE.test(afterText) || LANDMARK_BEFORE_RE.test(beforeText);
  const intent = isLandmark ? "neutral" : localIntent(beforeText, afterText) ?? sectionIntent;

  const allocated = candidates.filter((c) => allocatedIds?.has(c.id));
  const others = candidates.filter((c) => !allocatedIds?.has(c.id));
  if (others.length > 0 && (intent === "add" || allocated.length === 0)) {
    const nearest = pickNearest(others, allocatedDistances);
    return { node: nearest, nodes: [nearest], action: intent === "add" ? "add" : "neutral" };
  }
  return { node: allocated[0], nodes: allocated, action: intent === "remove" ? "remove" : "allocated" };
}

function pickNearest(
  nodes: TreeLayoutNode[],
  distances?: ReadonlyMap<string, number>
): TreeLayoutNode {
  if (!distances || distances.size === 0 || nodes.length <= 1) return nodes[0];
  let best = nodes[0];
  let bestDist = distances.get(best.id) ?? Infinity;
  for (let i = 1; i < nodes.length; i++) {
    const d = distances.get(nodes[i].id) ?? Infinity;
    if (d < bestDist) {
      bestDist = d;
      best = nodes[i];
    }
  }
  return best;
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

  const parent = new Map<string, string | null>();
  const queue: string[] = [];

  for (const id of allocatedIds) {
    if (adj.has(id)) {
      parent.set(id, null);
      queue.push(id);
    }
  }

  if (queue.length === 0) return null;

  let head = 0;
  let found = false;
  while (head < queue.length) {
    const curr = queue[head++];
    if (curr === targetId) {
      found = true;
      break;
    }
    const neighbors = adj.get(curr);
    if (!neighbors) continue;
    for (const next of neighbors) {
      if (!parent.has(next)) {
        parent.set(next, curr);
        if (next === targetId) {
          found = true;
          break;
        }
        queue.push(next);
      }
    }
    if (found) break;
  }

  if (!found) return null;

  const path: string[] = [];
  let cur: string | null | undefined = targetId;
  while (cur != null) {
    path.push(cur);
    cur = parent.get(cur);
  }
  path.reverse();

  return {
    path,
    points: Math.max(0, path.length - 1),
  };
}
