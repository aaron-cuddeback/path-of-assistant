import { authFetch } from "./auth";
import { serverText, translate } from "./translate";

export type ModelMode = "auto" | "fast" | "deep";
export type SourcesMode = "wiki_only" | "full";

export interface ModelOption {
  id: string;
  label: string;
}

export async function fetchAvailableModels(cli: string): Promise<{ models: ModelOption[] }> {
  const res = await authFetch(`${API_BASE}/api/models?cli=${encodeURIComponent(cli)}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch models (${res.status})`);
  }
  return res.json();
}

export interface SourceCitation {
  title: string;
  url: string;
  domain: string;
}

export interface UsageStats {
  input_tokens: number;
  output_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
}

export interface ChatMessagePayload {
  role: "user" | "assistant";
  content: string;
}

export interface ParsedPoEItem {
  item_class?: string;
  rarity?: string;
  name?: string;
  base_type?: string;
  item_level?: number;
  quality?: number;
  sockets?: number;
  rune_mods?: string[];
  dps?: {
    physical_dps: number;
    elemental_dps: number;
    chaos_dps: number;
    total_dps: number;
    attacks_per_second: number;
    critical_hit_chance_pct?: number;
    fire_dps?: number;
    cold_dps?: number;
    lightning_dps?: number;
  };
  defences?: Record<string, number>;
  resistances?: Record<string, number>;
  highlights?: Record<string, number>;
  mods?: string[];
}

export interface CharacterMemory {
  class_name: string;
  ascendancy: string;
  level_or_stage: string;
  main_skills: string[];
  equipped_items: ParsedPoEItem[];
  passive_nodes: string[];
  notes: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  env_key: string;
  env_title: string;
  has_build?: boolean;
  character_memory: CharacterMemory;
  created_at: number;
  updated_at: number;
}

/** An item pasted into the chat, compared with the session's build. */
export interface ChatComparison {
  raw_text: string;
  comparison: OverlayComparisonResult;
}

export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources: SourceCitation[];
  comparisons?: ChatComparison[];
  passive_plan?: PassivePlan | null;
  statuses?: string[];
  created_at: number;
}

export interface SessionDetail extends SessionSummary {
  messages: StoredMessage[];
  loaded_build?: MobalyticsBuild | null;
}

export interface MobalyticsItem {
  base_type?: string;
  slot: string;
  slot_label: string;
  name: string;
  slug: string;
  item_class: string;
  is_unique: boolean;
  rarity: string;
  icon_url: string;
  stats: string[];
  modifiers: string[];
  runes: string[];
  /** What the socketed runes grant (PoB2 imports); these lines are also in `modifiers`. */
  rune_mods?: string[];
  /** Number of rune sockets (PoB2 imports). */
  sockets?: number;
}

export interface MobalyticsSkill {
  name: string;
  icon_url: string;
  gem_icon_url: string;
  level?: number | null;
  quality?: number | null;
  supports: { name: string; icon_url: string; level?: number | null; quality?: number | null }[];
}

export interface MobalyticsPassives {
  total_selected: number;
  selected_ids: string[];
  keystones: { id?: string; name: string; stats: string[] }[];
  notables: { id?: string; name: string; stats: string[] }[];
  /** PoB2 imports: ids of "+5 to any Attribute" nodes by the attribute picked for them. */
  attribute_overrides?: Record<string, string[]>;
  /** PoB2 imports: passives taken with weapon set points, by set number ("1"-"3"). */
  weapon_set_nodes?: Record<string, string[]>;
  /** PoB2 imports: the set whose passives count in `selected_ids`. */
  active_weapon_set?: number;
  /** PoB2 imports: jewels socketed in the tree. */
  jewels?: (MobalyticsItem & { node_id?: string })[];
}

export interface MobalyticsVariant {
  id: string;
  title: string;
  items: MobalyticsItem[];
  /** PoB2 imports: the weapons of weapon sets 2 and 3. */
  swap_items?: MobalyticsItem[];
  /** PoB2 imports: the weapon set (1-3) PoB2 calculates with. */
  weapon_set?: number;
  skills: MobalyticsSkill[];
  gem_requirements?: { str?: number; dex?: number; int?: number };
  passives: MobalyticsPassives;
}

export interface TreeLayoutNode {
  id: string;
  x: number;
  y: number;
  t: "keystone" | "notable" | "jewel" | "start" | "small";
  n: string;
  /** Official localized node name when UI language is non-English */
  ln?: string;
  s: string[];
}

export interface GemDetail {
  name: string;
  localized_name?: string | null;
  support: boolean;
  tags: string;
  weapon?: string;
  description: string;
  effects: string[];
}

export interface TreeLayoutData {
  version: string;
  nodes: TreeLayoutNode[];
  edges: [string, string][];
}

export interface PoBCalculatedStats {
  offence?: {
    dps?: number | null;
    dps_source?: string;
    /** DPS with Barrage off, only when PoB2 counts its repeats in `dps`. */
    dps_without_barrage?: number;
    full_dps?: number | null;
    combined_dps?: number | null;
    total_dps?: number | null;
    average_hit?: number | null;
    speed?: number | null;
    crit_chance?: number | null;
    crit_multiplier?: number | null;
    hit_chance?: number | null;
  };
  defence?: {
    life?: number | null;
    life_unreserved?: number | null;
    energy_shield?: number | null;
    mana?: number | null;
    mana_unreserved?: number | null;
    spirit?: number | null;
    spirit_unreserved?: number | null;
    armour?: number | null;
    evasion?: number | null;
    block_chance?: number | null;
    ehp?: number | null;
    phys_max_hit?: number | null;
    fire_max_hit?: number | null;
    cold_max_hit?: number | null;
    lightning_max_hit?: number | null;
    chaos_max_hit?: number | null;
  };
  resistances?: {
    fire?: number | null;
    fire_overcap?: number | null;
    cold?: number | null;
    cold_overcap?: number | null;
    lightning?: number | null;
    lightning_overcap?: number | null;
    chaos?: number | null;
    chaos_overcap?: number | null;
  };
  attributes?: {
    str?: number | null;
    dex?: number | null;
    int?: number | null;
  };
  movement_speed_mod?: number | null;
  raw?: Record<string, number>;
}

export interface PoBConfigSummary {
  title?: string;
  resistance_penalty?: number | string | null;
  enemy_level?: number | null;
  enemy_is_boss?: string | null;
  inputs?: Record<string, unknown>;
}

export interface MobalyticsBuild {
  /** PoB2 imports: the stored PoB2 file of this build */
  /** The skill all DPS numbers of the build are for. */
  main_skill?: string;
  /** Set when the main skill selected in PoB2 deals no damage and the app calculates with another one. */
  auto_main_skill?: { skill: string; selected: string };
  pob_xml_path?: string;
  url: string;
  title: string;
  author: string;
  tags: string[];
  guide_notes: string;
  class_name?: string;
  ascendancy?: string;
  level?: string;
  pob_stats?: PoBCalculatedStats;
  pob_config?: PoBConfigSummary;
  variants: MobalyticsVariant[];
  cached?: boolean;
  session?: SessionDetail;
  /** Items equipped from the overlay or the chat since the last PoB2 import (PoB2 builds only). */
  local_changes?: OverlayLocalChange[];
  /** Refresh PoB2 only: how many local changes the refreshed build replaced. */
  replaced_local_changes?: number;
}

export interface AttachedBuildElement {
  kind: "item" | "skill" | "passive";
  name: string;
  subtitle: string;
  icon_url?: string;
  data: Record<string, unknown>;
}

export type StreamEvent =
  | { type: "meta"; model: string; route_reason: string }
  | { type: "status"; tool: string; label: string }
  | { type: "token"; text: string }
  | { type: "citations"; sources: SourceCitation[] }
  | { type: "comparisons"; comparisons: ChatComparison[] }
  /** The assistant used the respec helper for this answer */
  | { type: "passive_plan"; plan: PassivePlan }
  | { type: "session_updated"; session: SessionSummary }
  /** The assistant equipped the compared item during this turn: the session build changed. */
  | {
      type: "build_updated";
      session_id: string;
      loaded_build: MobalyticsBuild;
      character_memory: CharacterMemory;
    }
  | { type: "done"; usage: UsageStats }
  | { type: "error"; message: string };

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") ?? "";

export async function listSessions(): Promise<SessionSummary[]> {
  const res = await authFetch(`${API_BASE}/api/sessions`);
  if (!res.ok) throw new Error(`Failed to list sessions (${res.status})`);
  const data = await res.json();
  return data.sessions || [];
}

export async function createSession(
  title = "New Build Session",
  character_memory?: Partial<CharacterMemory>,
  env_key = "general",
  env_title = "General"
): Promise<SessionDetail> {
  const res = await authFetch(`${API_BASE}/api/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, character_memory, env_key, env_title }),
  });
  if (!res.ok) throw new Error(`Failed to create session (${res.status})`);
  return res.json();
}

export async function getSession(sessionId: string): Promise<SessionDetail> {
  const res = await authFetch(`${API_BASE}/api/sessions/${sessionId}`);
  if (!res.ok) throw new Error(`Failed to load session (${res.status})`);
  return res.json();
}

export async function updateSession(
  sessionId: string,
  patch: { title?: string; character_memory?: CharacterMemory }
): Promise<SessionDetail> {
  const res = await authFetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update session (${res.status})`);
  return res.json();
}

export async function deleteSession(sessionId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Failed to delete session (${res.status})`);
}

export async function parsePoE2Items(rawText: string): Promise<ParsedPoEItem[]> {
  const res = await authFetch(`${API_BASE}/api/parse-item`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ raw_text: rawText }),
  });
  if (!res.ok) {
    throw new Error(`Failed to parse item (${res.status})`);
  }
  const data = await res.json();
  return data.items || [];
}

export async function getPassiveTreeLayout(
  className: string,
  ascendancy: string,
  lang = "en"
): Promise<TreeLayoutData> {
  const params = new URLSearchParams({ class_name: className, ascendancy });
  if (lang && lang !== "en") params.set("lang", lang);
  const res = await authFetch(`${API_BASE}/api/passive-tree/layout?${params}`);
  if (!res.ok) throw new Error(`Failed to load passive tree layout (${res.status})`);
  return res.json();
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

async function readErrorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await res.json();
    if (isRecord(body) && typeof body.detail === "string" && body.detail.length > 0) {
      return body.detail;
    }
    return fallback;
  } catch {
    return fallback;
  }
}

export async function localizeGameText(
  lang: string,
  names: string[],
  stats: string[]
): Promise<{ names: Record<string, string>; stats: Record<string, string> }> {
  if (!lang || lang === "en") return { names: {}, stats: {} };
  if (names.length === 0 && stats.length === 0) return { names: {}, stats: {} };
  const res = await authFetch(`${API_BASE}/api/i18n/localize`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lang, names, stats }),
  });
  if (!res.ok) return { names: {}, stats: {} };
  return res.json();
}

export async function getGemDetails(
  names: string[],
  lang = "en"
): Promise<Record<string, GemDetail>> {
  if (names.length === 0) return {};
  const res = await authFetch(`${API_BASE}/api/gems/details`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ names, lang }),
  });
  if (!res.ok) return {};
  const data: { gems?: Record<string, GemDetail> } = await res.json();
  return data.gems ?? {};
}

async function postBuildImport(
  path: string,
  body: Record<string, unknown>,
  fallbackPrefix: string
): Promise<MobalyticsBuild> {
  const res = await authFetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const err: { detail?: string } = await res
      .json()
      .catch(() => ({ detail: `Error (${res.status})` }));
    throw new Error(err.detail || `${fallbackPrefix} (${res.status})`);
  }
  return res.json();
}

export async function syncLocalPoB2Build(
  sessionId?: string | null,
  filePath?: string | null
): Promise<MobalyticsBuild> {
  return postBuildImport(
    "/api/pob/sync-local",
    { session_id: sessionId || null, file_path: filePath || null },
    "Failed to refresh local PoB2 build"
  );
}

export async function importPoB2Build(
  codeOrUrl: string,
  sessionId?: string | null
): Promise<MobalyticsBuild> {
  return postBuildImport(
    "/api/pob/import",
    { code_or_url: codeOrUrl, session_id: sessionId || null },
    "Failed to import PoB2 character"
  );
}

export async function parseMobalyticsBuild(
  url: string,
  sessionId?: string | null
): Promise<MobalyticsBuild> {
  return postBuildImport(
    "/api/mobalytics/parse",
    { url, session_id: sessionId || null },
    "Failed to load Mobalytics build"
  );
}

/** End a turn on the server. Aborting the stream alone leaves it running so its reply is saved. */
export async function stopChatTurn(turnId: string): Promise<void> {
  await authFetch(`${API_BASE}/api/chat/stop/${encodeURIComponent(turnId)}`, { method: "POST" }).catch(
    () => null
  );
}

export interface StreamChatRequest {
  messages: ChatMessagePayload[];
  mode: ModelMode;
  sourcesMode: SourcesMode;
  onEvent: (event: StreamEvent) => void;
  signal?: AbortSignal;
  sessionId?: string | null;
  attachedElements?: AttachedBuildElement[];
  loadedBuildContext?: Record<string, unknown> | null;
  images?: string[];
  turnId?: string;
}

type LegacyStreamChatArgs = [
  messages: ChatMessagePayload[],
  mode: ModelMode,
  sourcesMode: SourcesMode,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  sessionId?: string | null,
  attachedElements?: AttachedBuildElement[],
  loadedBuildContext?: Record<string, unknown> | null,
  images?: string[],
  turnId?: string,
];

function normalizeStreamRequest(
  args: [request: StreamChatRequest] | LegacyStreamChatArgs
): StreamChatRequest {
  if (args.length === 1) return args[0];
  return {
    messages: args[0],
    mode: args[1],
    sourcesMode: args[2],
    onEvent: args[3],
    signal: args[4],
    sessionId: args[5],
    attachedElements: args[6],
    loadedBuildContext: args[7],
    images: args[8],
    turnId: args[9],
  };
}

function nonEmptyOrNull<T>(items?: T[]): T[] | null {
  return items && items.length > 0 ? items : null;
}

function serializeStreamBody(req: StreamChatRequest): string {
  return JSON.stringify({
    messages: req.messages,
    mode: req.mode,
    sources_mode: req.sourcesMode,
    session_id: req.sessionId || null,
    attached_elements: nonEmptyOrNull(req.attachedElements),
    loaded_build: req.loadedBuildContext || null,
    images: nonEmptyOrNull(req.images),
    turn_id: req.turnId || null,
  });
}

function isStreamEvent(value: unknown): value is StreamEvent {
  return isRecord(value) && typeof value.type === "string";
}

function parseStreamEvent(part: string): StreamEvent | null {
  const line = part.split("\n").find((l) => l.startsWith("data: "));
  if (!line) return null;
  const jsonStr = line.slice(6).trim();
  if (!jsonStr) return null;
  try {
    const parsed: unknown = JSON.parse(jsonStr);
    return isStreamEvent(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function emitCompleteChatParts(buffer: string, onEvent: (event: StreamEvent) => void): string {
  const parts = buffer.split("\n\n");
  const remainder = parts.pop() || "";
  for (const part of parts) {
    const event = parseStreamEvent(part);
    if (event) onEvent(event);
  }
  return remainder;
}

async function consumeChatStream(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: StreamEvent) => void
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = emitCompleteChatParts(buffer, onEvent);
  }
}

export async function streamChat(
  ...args: [request: StreamChatRequest] | LegacyStreamChatArgs
): Promise<void> {
  const req = normalizeStreamRequest(args);
  const res = await authFetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: serializeStreamBody(req),
    signal: req.signal,
  });
  if (!res.ok || !res.body) {
    const errText = await res.text().catch(() => "Unknown server error");
    req.onEvent({ type: "error", message: `API error (${res.status}): ${errText}` });
    return;
  }
  await consumeChatStream(res.body, req.onEvent);
}

export interface ClientLogState {
  found: boolean;
  log_path: string;
  zone: string;
  area_id: string;
  area_level?: number | null;
  character_name: string;
  character_class: string;
  character_level?: number | null;
  last_event_at: string;
  updated_at: number;
  recent_zones: { zone: string; area_level?: number | null; timestamp: string }[];
}

export interface OverlayPreferences {
  auto_compare_clipboard: boolean;
  auto_hide_outside_poe2: boolean;
  opacity: number;
  click_through: boolean;
}

export interface ResistanceImpact {
  element: "fire" | "cold" | "lightning" | "chaos";
  label: string;
  current: number;
  overcap: number;
  delta: number;
  projected: number;
  projected_uncapped: number;
  status: "drops_below_cap" | "reaches_cap" | "gain" | "loss" | "neutral";
}

/** Exact before/after character stats from equipping the item in the user's own PoB2. */
export interface OverlayCharacterImpact {
  source: "PoB2";
  pob_slot: string;
  slot: string | null;
  dps_stat: string;
  dps_label: string;
  dps_before: number | null;
  dps_after: number | null;
  dps_pct: number | null;
  /** The same swap with Barrage off, only when PoB2 counts its repeats in the DPS. */
  dps_before_without_barrage?: number;
  dps_after_without_barrage?: number;
  life_before?: number;
  life_after?: number;
  energy_shield_before?: number;
  energy_shield_after?: number;
  ehp_before?: number;
  ehp_after?: number;
  resistances: Record<string, { before: number; after: number }>;
  /** Mod lines PoB2 could not read; they are left out of the numbers. */
  unsupported?: string[];
  /** True when the item came from a non-English client and was translated for PoB2. */
  translated?: boolean;
}

/** Why a comparison has no PoB2 character result. `code` is stable; `message` is shown on the card. */
export interface OverlayCharacterUnavailable {
  code:
    | "pob2_not_installed"
    | "no_build"
    | "not_pob2_build"
    | "no_pob2_snapshot"
    | "pob2_build_unreadable"
    | "pob2_item_unreadable"
    | "pob2_slot_mismatch"
    | "engine_paused"
    | "translation_failed";
  message: string;
  /** The underlying error text (PoB2's or the translator's), when there is one. */
  detail?: string;
  /** engine_paused only: seconds until PoB2 is tried again. */
  retry_in_s?: number;
}

/** How a non-English item was turned into the English text PoB2 read. */
export interface OverlayTranslationInfo {
  source: "game_data" | "ai_cli";
  cached: boolean;
  /** Set when the weapon base type was changed to match the damage the item shows. */
  note?: string;
}

/** An item equipped into the session build from the overlay or the chat (not saved in PoB2). */
export interface OverlayLocalChange {
  slot: string;
  slot_label: string;
  pob_slot: string;
  item: string;
  replaced: string | null;
  /** Unix time in seconds. */
  at: number;
}

/** Whether the item suits some other build than the loaded one. Tiers are PoB2's; the rest is a rule of thumb. */
export interface OverlayItemValue {
  verdict: "keep" | "check" | "sell";
  reason:
    | "together" | "some" | "top_level" | "no_damage" | "no_speed" | "scattered" | "few_good" | "unique";
  fits: ("spell" | "physical_attack" | "elemental_attack" | "minion" | "trap" | "mana" | "any")[];
  /** Tier 1 is the best; null when PoB2's data cannot tell. */
  mods: { lines: string[]; type: string | null; tier: number | null; tiers: number | null; good: boolean; fits: boolean }[];
  /** The user has the live price check on. */
  price_check: boolean;
}

/** Live asking prices of similar items, or `error` with a `message`. */
export interface ItemPriceResult {
  error?: string;
  message?: string;
  url?: string;
  total?: number;
  price?: { currency: string; median: number; listings: number } | null;
  cheapest_price?: { amount: number; currency: string } | null;
  reliability?: { low_confidence: boolean };
}

export interface OverlayComparisonResult {
  item_value?: OverlayItemValue;
  verdict: "upgrade" | "sidegrade" | "downgrade" | "inspect";
  /** Set once this item was equipped into the session build. */
  applied?: OverlayLocalChange;
  /** The session whose build this was compared against. */
  session_id?: string | null;
  /** PoB2 character DPS is still being worked out (non-English item being translated by the AI CLI). */
  character_pending?: boolean;
  /** Longest the background translation can take before the server gives up, in seconds. */
  character_pending_timeout_s?: number;
  /** Present whenever there is no PoB2 character result and nothing is pending. */
  character_unavailable?: OverlayCharacterUnavailable;
  translation?: OverlayTranslationInfo;
  matched_slot: string | null;
  matched_slot_label: string;
  available_slots: { slot: string; label: string }[];
  candidate: ParsedPoEItem;
  equipped: {
    slot: string;
    name: string;
    rarity: string;
    item_class: string;
    icon_url?: string;
    stats: string[];
    modifiers: string[];
    sockets?: number;
    runes?: string[];
    rune_mods?: string[];
  } | null;
  deltas: {
    dps?: {
      candidate_total: number;
      equipped_total: number;
      diff: number;
      pct: number;
      pdps_diff: number;
      edps_diff: number;
      cdps_diff: number;
    };
    defences?: Record<string, number>;
    resistances?: Record<string, number>;
    highlights?: Record<string, number>;
    character?: OverlayCharacterImpact;
  };
  resistance_impact: ResistanceImpact[];
  warnings: string[];
  summary: string;
}

export interface OverlayBuildSummary {
  title: string;
  url: string;
  class_name: string;
  ascendancy: string;
  level?: number | null;
  pob_stats?: PoBCalculatedStats;
  pob_config?: PoBConfigSummary;
  guide_notes?: string;
  items: MobalyticsItem[];
  /** Weapons of weapon sets 2 and 3 */
  swap_items?: MobalyticsItem[];
  skills: MobalyticsSkill[];
  keystones: { id?: string; name: string; stats: string[] }[];
  notables: { id?: string; name: string; stats: string[] }[];
  /** Items equipped from the overlay since the last PoB2 import; Refresh PoB2 replaces them. */
  local_changes?: OverlayLocalChange[];
}

export interface OverlayStateResponse {
  sessions: SessionSummary[];
  active_session: {
    id: string;
    title: string;
    env_key: string;
    env_title: string;
    character_memory: CharacterMemory;
  } | null;
  build: OverlayBuildSummary | null;
  client_log: ClientLogState;
  preferences: OverlayPreferences;
  latest_comparison: OverlayComparisonResult | null;
  latest_comparison_raw: string;
  latest_comparison_at: number;
  /** The native overlay window is open (it applies its own settings). */
  overlay_running: boolean;
  drawer_key: string;
}

export async function getOverlayState(
  sessionId?: string | null
): Promise<OverlayStateResponse> {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const res = await authFetch(`${API_BASE}/api/overlay/state${qs}`);
  if (!res.ok) throw new Error(`Failed to fetch overlay state (${res.status})`);
  return res.json();
}

export async function compareOverlayItem(
  rawText: string,
  options?: {
    sessionId?: string | null;
    slotOverride?: string | null;
    source?: "manual" | "clipboard" | "hotkey";
    /** Judge the item alone; without it the server falls back to the newest build. */
    withoutBuild?: boolean;
  }
): Promise<{ session_id: string | null; comparison: OverlayComparisonResult }> {
  const res = await authFetch(`${API_BASE}/api/overlay/compare-item`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      raw_text: rawText,
      session_id: options?.sessionId || null,
      slot_override: options?.slotOverride || null,
      source: options?.source || "manual",
      without_build: options?.withoutBuild || false,
    }),
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Item compare failed (${res.status})`));
  }
  return res.json();
}

export async function checkItemPrice(rawText: string): Promise<ItemPriceResult> {
  const res = await authFetch(`${API_BASE}/api/overlay/item-price`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ raw_text: rawText }),
  });
  if (!res.ok) throw new Error(`Price check failed (${res.status})`);
  return res.json();
}

export interface OverlayLocalChangeResponse {
  ok: boolean;
  session_id: string;
  message: string;
  local_changes: OverlayLocalChange[];
  /** The comparison on screen recomputed against the changed build (null when there is none). */
  comparison: OverlayComparisonResult | null;
  loaded_build: MobalyticsBuild;
}

async function postLocalChange(
  path: string,
  body: Record<string, unknown>,
  fallback: string
): Promise<OverlayLocalChangeResponse> {
  const res = await authFetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `${fallback} (${res.status})`));
  }
  return res.json();
}

/** The player equipped this item in game: put it into the session build as a local change. */
export async function equipOverlayItem(
  sessionId: string,
  rawText: string,
  slot: string
): Promise<OverlayLocalChangeResponse> {
  return postLocalChange(
    "/api/overlay/equip-item",
    { session_id: sessionId, raw_text: rawText, slot },
    "Could not equip the item"
  );
}

/** Discard every local change of the session and restore the build as imported from PoB2. */
export async function undoOverlayLocalChanges(
  sessionId: string
): Promise<OverlayLocalChangeResponse> {
  return postLocalChange(
    "/api/overlay/undo-local-changes",
    { session_id: sessionId },
    "Could not undo the local changes"
  );
}

export async function clearOverlayComparison(): Promise<void> {
  await authFetch(`${API_BASE}/api/overlay/clear-comparison`, { method: "POST" });
}

export async function updateOverlayConfig(patch: {
  client_txt_path?: string;
  auto_compare_clipboard?: boolean;
  auto_hide_outside_poe2?: boolean;
  opacity?: number;
  click_through?: boolean;
}): Promise<{ preferences: OverlayPreferences; client_log: ClientLogState }> {
  const res = await authFetch(`${API_BASE}/api/overlay/config`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Failed to update overlay config (${res.status})`));
  }
  return res.json();
}

/** Ask the running overlay window to do something (see OverlayHUD.applyOverlayCommand). */
export async function sendOverlayCommand(
  command: "set_drawer_key" | "reset_drawer_key" | "quit",
  payload?: Record<string, unknown>
): Promise<void> {
  const res = await authFetch(`${API_BASE}/api/overlay/command`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ command, payload: payload ?? null }),
  });
  if (!res.ok) throw new Error(`Could not reach the overlay (${res.status})`);
}

/** A compared item as a chat attachment. */
export function comparisonElement(comparison: OverlayComparisonResult): AttachedBuildElement {
  return {
    kind: "item",
    name: comparison.candidate.name || comparison.candidate.base_type || "Candidate Item",
    subtitle: `${comparison.matched_slot_label} (${comparison.verdict.toUpperCase()})`,
    data: {
      source: "overlay_compare",
      verdict: comparison.verdict,
      candidate: comparison.candidate,
      equipped: comparison.equipped,
      deltas: comparison.deltas,
      resistance_impact: comparison.resistance_impact,
      warnings: comparison.warnings,
      summary: comparison.summary,
    },
  };
}

/** The question and attachment behind "Ask AI: should I equip this?" (overlay and main app). */
export function askAboutComparison(comparison: OverlayComparisonResult): {
  prompt: string;
  element: AttachedBuildElement;
} {
  const name = comparison.candidate.name || comparison.candidate.base_type || comparison.matched_slot_label;
  return {
    // In the UI language, as the answer follows the question's. The numbers are in the attachment.
    prompt: translate("chat.q_swap", { name, slot: serverText(comparison.matched_slot_label) }),
    element: comparisonElement(comparison),
  };
}

export function getOverlayEventsUrl(): string {
  return `${API_BASE}/api/overlay/events`;
}

export async function launchInGameOverlay(): Promise<{
  launched: boolean;
  already_running: boolean;
  message: string;
}> {
  const res = await authFetch(`${API_BASE}/api/overlay/launch`, {
    method: "POST",
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Failed to launch overlay (${res.status})`));
  }
  return res.json();
}

export interface ItemRatingMod {
  type: "Prefix" | "Suffix" | null;
  affix: string;
  lines: string[];
  tier: number | null;
  tiers: number | null;
  best_tier: number | null;
  /** False when this mod changes none of the DPS, defence and resistance stats PoB2 reports. */
  used?: boolean;
}

export interface ItemRating {
  slot: string;
  name: string;
  rarity: string;
  rating: string | null;
  reasons: string[];
  mods: ItemRatingMod[];
  impact: { label: string; text: string }[] | null;
}

export interface ItemUpgrade {
  slot: string;
  pob_slot: string;
  current: string;
  gain: number;
  mods: { type: "Prefix" | "Suffix"; lines: string[]; gain: number }[];
  compare: { label: string; now: number; target: number }[];
  advice: { action: "now" | "wait"; level: number; text: string };
  /** Items with most of the mods above */
  trade_url: string | null;
  /** Ranked by PoB2's weights for this build; the trade site wants a login for it */
  weighted_trade_url?: string | null;
}

async function postItemCheck(path: string, body: object) {
  const res = await authFetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Could not check the items (${res.status})`));
  }
  return res.json();
}

export async function rateEquippedItems(sessionId: string): Promise<ItemRating[]> {
  return (await postItemCheck("/api/item-ratings", { session_id: sessionId })).items;
}

/** The ratings already made for the session's current build, or null when it has not been rated. */
export async function getSavedItemRatings(sessionId: string): Promise<ItemRating[] | null> {
  const res = await authFetch(`${API_BASE}/api/item-ratings?session_id=${encodeURIComponent(sessionId)}`);
  return res.ok ? (await res.json()).items ?? null : null;
}

async function tryBackendTradeOpen(url: string): Promise<boolean> {
  try {
    const res = await authFetch(`${API_BASE}/api/open-trade-link`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    if (!res.ok) return false;
    const data: { opened?: boolean } = await res.json();
    return Boolean(data.opened);
  } catch {
    return false;
  }
}

/** Click handler that opens trade site links in the default browser, also when the app runs in another one. */
export async function openTradeLink(e: { preventDefault: () => void }, url: string | undefined): Promise<void> {
  if (!url?.startsWith("https://www.pathofexile.com/trade2/")) return;
  e.preventDefault();
  if (await tryBackendTradeOpen(url)) return;
  window.open(url, "_blank", "noopener,noreferrer");
}

/** The most helpful mods for one slot, or null when nothing is clearly better. */
export async function findItemUpgrade(sessionId: string, slot: string): Promise<ItemUpgrade | null> {
  return (await postItemCheck("/api/item-upgrade", { session_id: sessionId, slot })).upgrade;
}

export type RespecGoal = "no_loss" | "dps" | "ehp";
export type RespecMode = "next" | "respec";

export interface PassivePlanNode {
  id: string;
  name: string;
  type: string;
  /** 0: shared by all weapon sets */
  weapon_set: number;
  /** 1, 2, 3...: the order to do it in the game */
  step: number;
  stats: string[];
  attribute?: string;
  /** PoB2 shows no change without it */
  no_effect?: boolean;
  /** Its stat lines that PoB2 cannot calculate */
  not_calculated?: string[];
}

/** Passives to refund and to take, calculated by PoB2. */
export interface PassivePlan {
  ok: true;
  goal: RespecGoal;
  mode: RespecMode;
  points: number;
  active_weapon_set: number;
  build_id: string;
  dps_stat: string;
  main_skill: string | null;
  remove: PassivePlanNode[];
  add: PassivePlanNode[];
  points_left: number;
  before: { dps: number; ehp: number };
  after: { dps: number; ehp: number };
  dps_pct: number;
  ehp_pct: number;
  /** Every other stat that changes, what gets worse first */
  changes: { label: string; before: number; after: number; percent: boolean; better: boolean }[];
  other_sets: { weapon_set: number; before: { dps: number; ehp: number }; after: { dps: number; ehp: number } }[];
  kept_not_calculated: string[];
  /** Worth more in play than PoB2 shows: their condition is off in its Config. Missing in plans saved before. */
  kept_condition_off?: {
    name: string;
    stats: string[];
    /** The reason when it is not a condition: the Config holds less Rage than the build's maximum */
    rage_below_maximum?: { now: number; maximum: number };
  }[];
  search_complete: boolean;
}

export type PassiveRespecResult = PassivePlan | { ok: false; error: string; message: string };

export interface PassiveRespecOptions {
  goal: RespecGoal;
  mode: RespecMode;
  points: number;
  /** 0: shared passives only, 1-3: that set only, null: what the mode allows */
  weapon_set: number | null;
}

export async function findPassivePlan(sessionId: string, options: PassiveRespecOptions): Promise<PassiveRespecResult> {
  return postItemCheck("/api/passive-respec", { session_id: sessionId, ...options });
}

/** What a build guide file asks for in one slot, checked against the equipped item. */
export interface GuideSlot {
  unique: string;
  wearing_unique: boolean;
  base: string;
  /** Set when the guide's advice for this slot starts at a higher level than the character has. */
  from_level: number | null;
  wants: { text: string; have: "yes" | "partly" | "no" | "unknown" }[];
  notes: string[];
}

export interface GuideSkill {
  name: string;
  have: "yes" | "no";
  from_level: number | null;
  /** "partly": another tier of the same support gem is linked */
  supports: { name: string; have: "yes" | "partly" | "no" }[];
}

export interface BuildGuide {
  name: string;
  stages: string[];
  stage: number;
  description: string;
  slots: Record<string, GuideSlot>;
  skills: GuideSkill[];
}

async function guideRequest(query: string, init?: RequestInit): Promise<BuildGuide | null> {
  const res = await authFetch(`${API_BASE}/api/build-guide${query}`, init);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Could not read the guide (${res.status})`));
  }
  const body: { guide?: BuildGuide | null } | null = await res.json().catch(() => null);
  return body?.guide ?? null;
}

function postGuide(path: string, body: object) {
  return guideRequest(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function getBuildGuide(sessionId: string, variant: number) {
  return guideRequest(`?session_id=${encodeURIComponent(sessionId)}&variant=${variant}`);
}

/** Add the game's Build Planner file (.build), or the .zip Mobalytics exports, as this build's guide. */
export async function uploadBuildGuide(sessionId: string, file: File) {
  if (file.size > 5_000_000) throw new Error("The file is too large (max 5 MB).");
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error("The file could not be read."));
    reader.readAsDataURL(file);
  });
  return postGuide("", {
    session_id: sessionId,
    filename: file.name,
    content_base64: dataUrl.slice(dataUrl.indexOf(",") + 1),
  });
}

export function setBuildGuideStage(sessionId: string, stage: number) {
  return postGuide("/stage", { session_id: sessionId, stage });
}

export function deleteBuildGuide(sessionId: string) {
  return guideRequest(`?session_id=${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}

export interface SquireSkill {
  name: string;
  kind: "skill" | "support";
  level: number;
  quality: number;
}

export interface SquireState {
  items: MobalyticsItem[];
  skills: SquireSkill[];
  has_overrides: boolean;
  available: boolean;
}

async function squireRequest<T>(path: string, fallbackPrefix: string, init?: RequestInit): Promise<T> {
  const res = await authFetch(`${API_BASE}/api/squire${path}`, init);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `${fallbackPrefix} (${res.status})`));
  }
  return res.json();
}

export async function getSquireGear(sessionId: string): Promise<SquireState> {
  return squireRequest(`?session_id=${encodeURIComponent(sessionId)}`, "Could not load Squire gear");
}

export async function setSquireItem(
  sessionId: string,
  rawText: string,
  slot?: string
): Promise<SquireState & { slot: string; item: MobalyticsItem }> {
  return squireRequest("/item", "Could not equip Squire item", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, raw_text: rawText, slot: slot || undefined }),
  });
}

export async function setSquireSkills(sessionId: string, skills: SquireSkill[]): Promise<SquireState> {
  return squireRequest("/skills", "Could not update Squire skills", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, skills }),
  });
}

export async function resetSquireGear(sessionId: string): Promise<SquireState> {
  return squireRequest("/reset", "Could not reset Squire gear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
}

export async function deleteSquireItem(sessionId: string, slot?: string): Promise<SquireState> {
  const qs = slot
    ? `?session_id=${encodeURIComponent(sessionId)}&slot=${encodeURIComponent(slot)}`
    : `?session_id=${encodeURIComponent(sessionId)}`;
  return squireRequest(`/item${qs}`, "Could not remove Squire item", { method: "DELETE" });
}
