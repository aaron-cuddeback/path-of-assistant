import type {
  AttachedBuildElement,
  CharacterMemory,
  MobalyticsBuild,
  ParsedPoEItem,
  SessionSummary,
} from "@/lib/api";
import type { ChatUIMessage } from "@/lib/chatWorkbenchReducer";
import type { useI18n } from "@/lib/i18n";
import { serverText, statLabel } from "@/lib/translate";

export {
  type ChatUIMessage as UIMessage,
  EMPTY_CHARACTER_MEMORY as EMPTY_MEMORY,
  CHAT_MESSAGE_WINDOW_SIZE as MESSAGE_WINDOW_SIZE,
  normalizeChatEnvTitle as normalizeEnvTitle,
  storedMessageToChatUIMessage as toUIMessage,
} from "@/lib/chatWorkbenchReducer";

export type TranslateFn = ReturnType<typeof useI18n>["t"];

export type WorkspaceTab = "equipment" | "skills" | "tree";

export interface EnvGroup {
  envKey: string;
  envTitle: string;
  isBuildEnv: boolean;
  sessions: SessionSummary[];
}

interface RarityTheme {
  border: string;
  bg: string;
  title: string;
  badge: string;
}

export const MIN_CHAT_WIDTH = 380;
export const DEFAULT_CHAT_WIDTH = 430;
const ABSOLUTE_MAX_CHAT_WIDTH = 620;
const MIN_BUILD_STAGE_WIDTH = 560;
const SIDEBAR_WIDTH = 240;
const RESIZE_HANDLE_WIDTH = 6;

export const NO_PASSIVES: string[] = [];
export const MAX_ATTACHED_IMAGES = 4;
export const MAX_IMAGE_DATA_URL_CHARS = 12_000_000;

const ITEM_CLASS_PREFIXES = ["Item Class:", "Eşya Sınıfı:"];
const RARITY_PREFIXES = [
  "Rarity:",
  "Nadirlik:",
  "Seltenheit:",
  "Rareté:",
  "Rareza:",
  "Raridade:",
  "Редкость:",
];

const RARITY_NORMALIZE = new Map<string, string>([
  ["nadir", "Rare"],
  ["eşsiz", "Unique"],
  ["benzersiz", "Unique"],
  ["büyülü", "Magic"],
  ["sihirli", "Magic"],
  ["normal", "Normal"],
  ["para birimi", "Currency"],
  ["mücevher", "Gem"],
  ["taş", "Gem"],
]);

const DEFAULT_RARITY_THEME: RarityTheme = {
  border: "border-[#543a33]/80",
  bg: "bg-[#140d0c]",
  title: "text-[#ebe2d8]",
  badge: "border-[#4a312c]/60 bg-[#1e1312] text-[#c7b8b2]",
};

const RARITY_THEMES = new Map<string, RarityTheme>([
  [
    "unique",
    {
      border: "border-[#9c5221]/80",
      bg: "bg-[#1a0f09]",
      title: "text-[#e99552]",
      badge: "border-[#9c5221]/50 bg-[#2a150b] text-[#e99552]",
    },
  ],
  [
    "rare",
    {
      border: "border-[#8a6a2e]/80",
      bg: "bg-[#171209]",
      title: "text-[#f3dca4]",
      badge: "border-[#7a5828]/50 bg-[#241b0c] text-[#dfba78]",
    },
  ],
  [
    "magic",
    {
      border: "border-[#3c568f]/80",
      bg: "bg-[#0d1220]",
      title: "text-[#9bb8ff]",
      badge: "border-[#3c568f]/50 bg-[#131d36] text-[#9bb8ff]",
    },
  ],
]);

const BUILD_URL_RE = /^(https?:\/\/)?(www\.)?(mobalytics\.gg|pobb\.in|pastebin\.com)\/\S+$/i;
const POB_SHARE_CODE_RE = /^eN[\w+/=-]{300,}$/;
const ITEM_CHUNK_SPLIT_RE = /(?=(?:^|\n)(?:Item Class|Eşya Sınıfı):)/;
const NEW_CHAT_SUFFIX_RE = / — New Chat$/;

function optionalText(value: string): string | undefined {
  return value ? value : undefined;
}

/** A message that is nothing but a build link or a PoB2 share code: it is imported, not asked about. */
export function isBuildSource(text: string): boolean {
  return BUILD_URL_RE.test(text) || POB_SHARE_CODE_RE.test(text);
}

export function domainBadgeClass(domain: string): string {
  if (domain.includes("mobalytics")) {
    return "border-[#6b2f5c]/50 bg-[#23101f] text-[#e0a8d4]";
  }
  if (domain.includes("poe2db")) {
    return "border-[#385470]/50 bg-[#101821] text-[#9cc4e4]";
  }
  return "border-[#5c4324]/60 bg-[#19120b] text-[#e2b66d]";
}

function memoryClassLabel(mem: CharacterMemory, locName: (name: string) => string): string {
  if (mem.ascendancy) return locName(mem.ascendancy);
  if (mem.class_name) return locName(mem.class_name);
  return "";
}

function countOrZero(items: unknown[] | undefined): number {
  return items ? items.length : 0;
}

function appendNodeCount(parts: string[], nodeCount: number, t: TranslateFn): string[] {
  if (nodeCount > 0) parts.push(t("nav.nodes_n", { n: nodeCount }));
  return parts;
}

export function summarizeMemory(
  mem: CharacterMemory | undefined,
  t: TranslateFn,
  locName: (name: string) => string
): string {
  if (!mem) return "";
  const parts: string[] = [];
  const cls = memoryClassLabel(mem, locName);
  if (cls) parts.push(cls);
  const itemCount = countOrZero(mem.equipped_items);
  if (itemCount > 0) parts.push(t("nav.items_n", { n: itemCount }));
  return appendNodeCount(parts, countOrZero(mem.passive_nodes), t).join(" • ");
}

/** The titles the app gives itself, in the UI language. Stored titles stay English. */
export function shownTitle(title: string, t: TranslateFn): string {
  if (title === "General") return t("nav.general");
  if (title === "New Build Session") return t("nav.new_session");
  return title.replace(NEW_CHAT_SUFFIX_RE, () => ` — ${t("nav.new_chat")}`);
}

export function isPoeItemText(text: string): boolean {
  if (!text.includes("--------")) return false;
  const hasRarity = RARITY_PREFIXES.some((p) => text.includes(p));
  const hasClass = ITEM_CLASS_PREFIXES.some((p) => text.includes(p));
  return hasRarity || hasClass;
}

function isNonEmptyItemChunk(chunk: string): boolean {
  return Boolean(chunk) && isPoeItemText(chunk);
}

function fallbackItemChunk(normalized: string): string[] {
  return isPoeItemText(normalized) ? [normalized] : [];
}

export function splitPoeItemChunks(rawText: string): string[] {
  const normalized = rawText.replace(/\r\n/g, "\n").trim();
  if (!normalized) return [];
  const parts = normalized
    .split(ITEM_CHUNK_SPLIT_RE)
    .map((p) => p.trim())
    .filter(isNonEmptyItemChunk);
  return parts.length > 0 ? parts : fallbackItemChunk(normalized);
}

interface PreviewHeaderAcc {
  itemClass: string;
  rarity: string;
  rest: string[];
}

function normalizeRarity(rawRar: string): string {
  return RARITY_NORMALIZE.get(rawRar.toLowerCase()) ?? rawRar;
}

function firstSectionLines(rawText: string): string[] {
  const first = rawText.replace(/\r\n/g, "\n").split("--------")[0];
  if (!first) return [];
  return first
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

function parsePreviewHeaderLine(line: string, acc: PreviewHeaderAcc): void {
  const clsPrefix = ITEM_CLASS_PREFIXES.find((p) => line.startsWith(p));
  if (clsPrefix) {
    acc.itemClass = line.slice(clsPrefix.length).trim();
    return;
  }
  const rarPrefix = RARITY_PREFIXES.find((p) => line.startsWith(p));
  if (rarPrefix) {
    acc.rarity = normalizeRarity(line.slice(rarPrefix.length).trim());
    return;
  }
  acc.rest.push(line);
}

function resolvePreviewNames(acc: PreviewHeaderAcc): { name: string; baseType: string } {
  const fallback = acc.itemClass ? acc.itemClass : "PoE 2 Item";
  const name = acc.rest[0] ? acc.rest[0] : fallback;
  const baseType = acc.rest[1] ? acc.rest[1] : name;
  return { name, baseType };
}

export function quickParseItemPreview(rawText: string): ParsedPoEItem {
  const acc: PreviewHeaderAcc = { itemClass: "", rarity: "", rest: [] };
  for (const line of firstSectionLines(rawText)) {
    parsePreviewHeaderLine(line, acc);
  }
  const { name, baseType } = resolvePreviewNames(acc);
  return {
    item_class: optionalText(acc.itemClass),
    rarity: optionalText(acc.rarity),
    name,
    base_type: optionalText(baseType),
  };
}

export function rarityTheme(rarity?: string): RarityTheme {
  const key = (rarity ?? "").toLowerCase();
  return RARITY_THEMES.get(key) ?? DEFAULT_RARITY_THEME;
}

function formatOffenceOrResBadge(parsed: ParsedPoEItem): string | null {
  if (parsed.dps?.total_dps) {
    return `${Math.round(parsed.dps.total_dps)} DPS`;
  }
  if (parsed.resistances?.total_elemental_res) {
    return `${serverText("Resistances")} ${parsed.resistances.total_elemental_res}%`;
  }
  return null;
}

function formatDefenceBadge(defences?: Record<string, number>): string | null {
  if (!defences) return null;
  const entries = Object.entries(defences);
  if (entries.length === 0) return null;
  const [key, val] = entries[0];
  const label = key === "energy_shield" ? "ES" : statLabel(key);
  return `${val} ${label}`;
}

function formatDefenceOrLevelBadge(parsed: ParsedPoEItem): string | null {
  const def = formatDefenceBadge(parsed.defences);
  if (def) return def;
  return parsed.item_level ? `${serverText("Item Level")} ${parsed.item_level}` : null;
}

export function formatPastedItemStatBadge(parsed?: ParsedPoEItem): string | null {
  if (!parsed) return null;
  return formatOffenceOrResBadge(parsed) ?? formatDefenceOrLevelBadge(parsed);
}

export function computeMaxChatWidth(sidebarOpen: boolean): number {
  if (typeof window === "undefined") return 560;
  const sidebarOffset = sidebarOpen ? SIDEBAR_WIDTH : 0;
  const available = window.innerWidth - sidebarOffset - RESIZE_HANDLE_WIDTH;
  const byRemainingStage = available - MIN_BUILD_STAGE_WIDTH;
  return Math.max(
    MIN_CHAT_WIDTH,
    Math.min(ABSOLUTE_MAX_CHAT_WIDTH, byRemainingStage)
  );
}

export function resolveComposerPlaceholder(
  imageCount: number,
  elementCount: number,
  buildStageOpen: boolean,
  t: TranslateFn
): string {
  if (imageCount > 0) return t("chat.ph_images");
  if (elementCount > 0) return t("chat.ph_items");
  return buildStageOpen ? t("chat.ph_build") : t("chat.ph_default");
}

function localizationClassLabel(m: CharacterMemory | undefined): string {
  return m?.ascendancy || m?.class_name || "";
}

function activeVariantKeystones(loadedBuild: MobalyticsBuild | null, variantIdx: number) {
  const variant = loadedBuild?.variants?.[variantIdx] || loadedBuild?.variants?.[0];
  return variant?.passives?.keystones ?? [];
}

function localChangeNames(loadedBuild: MobalyticsBuild | null): string[] {
  return (loadedBuild?.local_changes ?? []).flatMap((c) => [c.item, c.replaced ?? ""]);
}

function elementMods(el: AttachedBuildElement): string[] {
  return (el.data?.parsed as ParsedPoEItem | undefined)?.mods ?? [];
}

export function buildLocalizationInputs(
  activeMemory: CharacterMemory,
  sessions: SessionSummary[],
  loadedBuild: MobalyticsBuild | null,
  activeVariantIdx: number,
  attachedElements: AttachedBuildElement[],
  visibleMessages: ChatUIMessage[]
): { names: string[]; stats: string[] } {
  const keystones = activeVariantKeystones(loadedBuild, activeVariantIdx);
  const pasted = [...attachedElements, ...visibleMessages.flatMap((m) => m.attachedElements ?? [])];
  const classLabels = [activeMemory, ...sessions.map((s) => s.character_memory)].map(localizationClassLabel);
  return {
    names: [
      "Ranger",
      "Arcane Archery",
      ...classLabels,
      ...keystones.map((k) => k.name),
      loadedBuild?.main_skill ?? "",
      loadedBuild?.auto_main_skill?.selected ?? "",
      ...localChangeNames(loadedBuild),
      ...pasted.flatMap((el) => [el.name, ...el.subtitle.split(" • ")]),
    ],
    stats: [...keystones.flatMap((k) => k.stats ?? []), ...pasted.flatMap(elementMods)],
  };
}
