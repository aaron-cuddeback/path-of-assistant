import type { Dispatch, SetStateAction } from "react";
import {
  type AttachedBuildElement,
  type CharacterMemory,
  type MobalyticsBuild,
  type ModelMode,
  type ParsedPoEItem,
  type PassivePlan,
  type SessionDetail,
  type SessionSummary,
  type SourcesMode,
  type StreamEvent,
  createSession,
  deleteSession,
  getSession,
  importPoB2Build,
  launchInGameOverlay,
  parseMobalyticsBuild,
  parsePoE2Items,
  streamChat,
  syncLocalPoB2Build,
  undoOverlayLocalChanges,
  updateSession,
} from "@/lib/api";
import { errorText } from "@/lib/translate";
import {
  EMPTY_MEMORY,
  MESSAGE_WINDOW_SIZE,
  type TranslateFn,
  type UIMessage,
  type WorkspaceTab,
  isBuildSource,
  normalizeEnvTitle,
  quickParseItemPreview,
  splitPoeItemChunks,
  toUIMessage,
} from "./_ChatInterfaceHelpers";

type StateSetter<T> = Dispatch<SetStateAction<T>>;

export interface RefBox<T> {
  current: T;
}

export interface ChatActionContext {
  sessions: SessionSummary[];
  activeSessionId: string | null;
  activeEnvKey: string;
  activeEnvTitle: string;
  loadedBuild: MobalyticsBuild | null;
  activeVariantIdx: number;
  messages: UIMessage[];
  input: string;
  mode: ModelMode;
  sourcesMode: SourcesMode;
  isStreaming: boolean;
  mobaLoading: boolean;
  undoingLocal: boolean;
  attachedElements: AttachedBuildElement[];
  attachedImages: string[];
  abortRef: RefBox<AbortController | null>;
  turnIdRef: RefBox<string | null>;
  followChatRef: RefBox<boolean>;
  activeSessionIdRef: RefBox<string | null>;
  textareaRef: RefBox<HTMLTextAreaElement | null>;
  setSessions: StateSetter<SessionSummary[]>;
  setActiveSessionId: StateSetter<string | null>;
  setActiveEnvKey: StateSetter<string>;
  setActiveEnvTitle: StateSetter<string>;
  setActiveTitle: StateSetter<string>;
  setActiveMemory: StateSetter<CharacterMemory>;
  setLoadedBuild: StateSetter<MobalyticsBuild | null>;
  setBuildStageOpen: StateSetter<boolean>;
  setMobaUrl: StateSetter<string>;
  setMobaLoading: StateSetter<boolean>;
  setMobaError: StateSetter<string | null>;
  setOverlayLaunching: StateSetter<boolean>;
  setOverlayStatus: StateSetter<string | null>;
  setUndoingLocal: StateSetter<boolean>;
  setActiveVariantIdx: StateSetter<number>;
  setWorkspaceTab: StateSetter<WorkspaceTab>;
  setAttachedElements: StateSetter<AttachedBuildElement[]>;
  setAttachedImages: StateSetter<string[]>;
  setImageNotice: StateSetter<string | null>;
  setMessages: StateSetter<UIMessage[]>;
  setVisibleCount: StateSetter<number>;
  setInput: StateSetter<string>;
  setIsStreaming: StateSetter<boolean>;
  detachStream: () => void;
  markPlanOnTree: (plan: PassivePlan) => void;
  shownSubtitle: (subtitle: string) => string;
  t: TranslateFn;
}

interface SessionFallback {
  envKey: string;
  envTitle: string;
}

interface PastedItemCardEntry {
  cardId: string;
  chunk: string;
  card: AttachedBuildElement;
}

interface SendDraft {
  content: string;
  displayContent: string;
  currentAttached: AttachedBuildElement[];
  currentImages: string[];
  onlyElement?: AttachedBuildElement;
}

interface PreparedTurn {
  sid: string | null;
  assistantId: string;
  nextHistory: UIMessage[];
  currentAttached: AttachedBuildElement[];
  currentImages: string[];
}

interface StreamMeta {
  sid: string | null;
  assistantId: string;
}

interface AttachedPartition {
  pasted: AttachedBuildElement[];
  build: AttachedBuildElement[];
}

function resetTransientComposerState(ctx: ChatActionContext): void {
  ctx.setActiveVariantIdx(0);
  ctx.setAttachedElements([]);
  ctx.setAttachedImages([]);
  ctx.setImageNotice(null);
  ctx.setVisibleCount(MESSAGE_WINDOW_SIZE);
}

function applySessionBuildState(ctx: ChatActionContext, build: MobalyticsBuild | null): void {
  ctx.setLoadedBuild(build);
  ctx.setBuildStageOpen(Boolean(build));
  ctx.setMobaUrl(build ? build.url : "");
}

function applyLoadedSessionState(
  ctx: ChatActionContext,
  detail: SessionDetail,
  fallback: SessionFallback
): void {
  ctx.setActiveSessionId(detail.id);
  ctx.setActiveEnvKey(detail.env_key ? detail.env_key : fallback.envKey);
  ctx.setActiveEnvTitle(fallback.envTitle);
  ctx.setActiveTitle(detail.title);
  ctx.setActiveMemory(detail.character_memory ? detail.character_memory : EMPTY_MEMORY);
  applySessionBuildState(ctx, detail.loaded_build ?? null);
  resetTransientComposerState(ctx);
}

export async function loadSessionAction(ctx: ChatActionContext, sid: string): Promise<void> {
  if (ctx.isStreaming) ctx.detachStream();
  try {
    const detail = await getSession(sid);
    applyLoadedSessionState(ctx, detail, {
      envKey: "general",
      envTitle: normalizeEnvTitle(detail.env_title),
    });
    const stored = detail.messages ? detail.messages : [];
    ctx.setMessages(stored.map(toUIMessage));
  } catch (err) {
    console.warn("Failed to load session:", err);
  }
}

function newSessionTitle(envKey: string, envTitle: string): string {
  return envKey === "general" ? "New Build Session" : `${envTitle} — New Chat`;
}

export async function createNewSessionInEnvAction(
  ctx: ChatActionContext,
  envKey = "general",
  envTitle = "General"
): Promise<void> {
  if (ctx.isStreaming) ctx.detachStream();
  try {
    const created = await createSession(
      newSessionTitle(envKey, envTitle),
      undefined,
      envKey,
      envTitle
    );
    ctx.setSessions((prev) => [created, ...prev]);
    applyLoadedSessionState(ctx, created, {
      envKey,
      envTitle: created.env_title ? created.env_title : envTitle,
    });
    ctx.setMessages([]);
    ctx.setInput("");
  } catch (err) {
    console.warn("Failed to create session:", err);
    ctx.setActiveSessionId(null);
    ctx.setMessages([]);
  }
}

function resetEmptySessionState(ctx: ChatActionContext): void {
  ctx.setActiveSessionId(null);
  ctx.setActiveEnvKey("general");
  ctx.setActiveEnvTitle("General");
  ctx.setActiveTitle("New Build Session");
  ctx.setActiveMemory(EMPTY_MEMORY);
  ctx.setLoadedBuild(null);
  ctx.setMessages([]);
}

async function selectAfterDelete(
  ctx: ChatActionContext,
  remaining: SessionSummary[]
): Promise<void> {
  if (remaining.length > 0) {
    await loadSessionAction(ctx, remaining[0].id);
    return;
  }
  resetEmptySessionState(ctx);
}

export async function deleteSessionAction(ctx: ChatActionContext, sid: string): Promise<void> {
  try {
    await deleteSession(sid);
    const remaining = ctx.sessions.filter((s) => s.id !== sid);
    ctx.setSessions(remaining);
    if (ctx.activeSessionId === sid) {
      await selectAfterDelete(ctx, remaining);
    }
  } catch (err) {
    console.warn("Failed to delete session:", err);
  }
}

function mergeUpdatedSession(s: SessionSummary, updated: SessionDetail): SessionSummary {
  if (s.id !== updated.id) return s;
  return {
    ...s,
    title: updated.title,
    character_memory: updated.character_memory,
    updated_at: updated.updated_at,
  };
}

export async function saveMemoryAction(
  ctx: ChatActionContext,
  newTitle: string,
  newMemory: CharacterMemory
): Promise<void> {
  const sid = ctx.activeSessionId;
  if (!sid) {
    const created = await createSession(newTitle, newMemory, ctx.activeEnvKey, ctx.activeEnvTitle);
    ctx.setSessions((prev) => [created, ...prev]);
    ctx.setActiveSessionId(created.id);
    ctx.setActiveTitle(created.title);
    ctx.setActiveMemory(created.character_memory);
    return;
  }
  const updated = await updateSession(sid, { title: newTitle, character_memory: newMemory });
  ctx.setActiveTitle(updated.title);
  ctx.setActiveMemory(updated.character_memory);
  ctx.setSessions((prev) => prev.map((s) => mergeUpdatedSession(s, updated)));
}

export async function launchOverlayAction(ctx: ChatActionContext): Promise<void> {
  ctx.setOverlayLaunching(true);
  ctx.setMobaError(null);
  try {
    const res = await launchInGameOverlay();
    const key = res.already_running ? "nav.overlay_active" : "nav.overlay_launched";
    ctx.setOverlayStatus(ctx.t(key));
    window.setTimeout(() => {
      ctx.setOverlayStatus(null);
    }, 4000);
  } catch (err) {
    ctx.setMobaError(errorText("err.overlay_launch", err));
  } finally {
    ctx.setOverlayLaunching(false);
  }
}

async function executeUndoLocalChanges(ctx: ChatActionContext, sid: string): Promise<void> {
  ctx.setUndoingLocal(true);
  ctx.setMobaError(null);
  try {
    const res = await undoOverlayLocalChanges(sid);
    if (ctx.activeSessionIdRef.current === sid) ctx.setLoadedBuild(res.loaded_build);
  } catch (err) {
    ctx.setMobaError(errorText("err.undo", err));
  } finally {
    ctx.setUndoingLocal(false);
  }
}

export async function undoLocalChangesAction(ctx: ChatActionContext): Promise<void> {
  const sid = ctx.activeSessionId;
  if (!sid) return;
  if (ctx.undoingLocal) return;
  await executeUndoLocalChanges(ctx, sid);
}

function orDefaultMemory(mem: CharacterMemory | undefined): CharacterMemory {
  return mem ? mem : EMPTY_MEMORY;
}

function toSessionMessages(session: SessionDetail): UIMessage[] {
  const stored = session.messages ? session.messages : [];
  return stored.map(toUIMessage);
}

function applyImportedBuildSession(ctx: ChatActionContext, parsed: MobalyticsBuild): void {
  const s = parsed.session;
  if (!s) return;
  ctx.setActiveSessionId(s.id);
  ctx.setActiveEnvKey(pickNonEmptyText(s.env_key, parsed.url));
  ctx.setActiveEnvTitle(pickNonEmptyText(s.env_title, parsed.title));
  ctx.setActiveTitle(s.title);
  ctx.setActiveMemory(orDefaultMemory(s.character_memory));
  ctx.setMessages(toSessionMessages(s));
  ctx.setSessions((prev) => [s, ...prev.filter((item) => item.id !== s.id)]);
}

function applyImportedBuild(ctx: ChatActionContext, parsed: MobalyticsBuild): void {
  ctx.setLoadedBuild(parsed);
  ctx.setBuildStageOpen(true);
  ctx.setActiveVariantIdx(0);
  ctx.setWorkspaceTab("equipment");
  ctx.setAttachedElements([]);
  applyImportedBuildSession(ctx, parsed);
}

function shouldProceedSyncLocal(ctx: ChatActionContext): boolean {
  const localChanges = ctx.loadedBuild?.local_changes?.length ?? 0;
  if (localChanges === 0) return true;
  return window.confirm(ctx.t("local.refresh_confirm", { n: localChanges }));
}

export async function syncLocalPoBAction(ctx: ChatActionContext): Promise<void> {
  if (ctx.mobaLoading) return;
  if (!shouldProceedSyncLocal(ctx)) return;
  ctx.setMobaLoading(true);
  ctx.setMobaError(null);
  try {
    const parsed = await syncLocalPoB2Build(ctx.activeSessionId);
    applyImportedBuild(ctx, parsed);
  } catch (err) {
    ctx.setMobaError(errorText("err.refresh", err));
  } finally {
    ctx.setMobaLoading(false);
  }
}

async function fetchImportedBuild(
  clean: string,
  sessionId: string | null
): Promise<MobalyticsBuild> {
  if (clean.toLowerCase().includes("mobalytics.gg")) {
    return parseMobalyticsBuild(clean, sessionId);
  }
  return importPoB2Build(clean, sessionId);
}

export async function importBuildAction(
  ctx: ChatActionContext,
  source: string
): Promise<boolean> {
  const clean = source.trim();
  if (!clean || ctx.mobaLoading) return false;
  ctx.setMobaLoading(true);
  ctx.setMobaError(null);
  try {
    const parsed = await fetchImportedBuild(clean, ctx.activeSessionId);
    applyImportedBuild(ctx, parsed);
    return true;
  } catch (err) {
    ctx.setMobaError(errorText("err.import", err));
    return false;
  } finally {
    ctx.setMobaLoading(false);
  }
}

function buildCardSubtitle(item: ParsedPoEItem): string {
  const hasDistinctBase = Boolean(item.base_type) && item.base_type !== item.name;
  const secondary = hasDistinctBase ? item.base_type : item.item_class;
  return [item.rarity, secondary].filter(Boolean).join(" • ");
}

function buildPastedItemCard(chunk: string): PastedItemCardEntry {
  const preview = quickParseItemPreview(chunk);
  const cardId = crypto.randomUUID();
  const subtitle = buildCardSubtitle(preview);
  const card: AttachedBuildElement = {
    kind: "item",
    name: preview.name ?? preview.base_type ?? "PoE 2 Item",
    subtitle: subtitle ? subtitle : "PoE 2 Item",
    data: {
      source: "pasted_item",
      card_id: cardId,
      raw_text: chunk,
      parsed: preview,
      parsing: true,
    },
  };
  return { cardId, chunk, card };
}

function pickNonEmptyText(primary: string, fallback: string): string {
  return primary ? primary : fallback;
}

function pickParsedItemName(parsed: ParsedPoEItem, fallback: string): string {
  return parsed.name ?? parsed.base_type ?? fallback;
}

function updateCardWithParsedItem(
  el: AttachedBuildElement,
  cardId: string,
  parsed: ParsedPoEItem
): AttachedBuildElement {
  if (el.data?.card_id !== cardId) return el;
  return {
    ...el,
    name: pickParsedItemName(parsed, el.name),
    subtitle: pickNonEmptyText(buildCardSubtitle(parsed), el.subtitle),
    data: { ...el.data, parsed, parsing: false },
  };
}

function finishCardParsing(el: AttachedBuildElement, cardId: string): AttachedBuildElement {
  if (el.data?.card_id !== cardId) return el;
  return { ...el, data: { ...el.data, parsing: false } };
}

async function parseAndUpdatePastedCard(
  ctx: ChatActionContext,
  entry: PastedItemCardEntry
): Promise<void> {
  try {
    const items = await parsePoE2Items(entry.chunk);
    const parsed = items[0];
    if (!parsed) return;
    ctx.setAttachedElements((prev) =>
      prev.map((el) => updateCardWithParsedItem(el, entry.cardId, parsed))
    );
  } catch (err) {
    console.warn("Failed to parse pasted item:", err);
    ctx.setAttachedElements((prev) =>
      prev.map((el) => finishCardParsing(el, entry.cardId))
    );
  }
}

export function attachPastedItemTextAction(
  ctx: ChatActionContext,
  rawItemText: string
): void {
  const chunks = splitPoeItemChunks(rawItemText);
  if (chunks.length === 0) return;
  const newCards = chunks.map(buildPastedItemCard);
  ctx.setAttachedElements((prev) => [...prev, ...newCards.map((c) => c.card)]);
  ctx.textareaRef.current?.focus();
  void Promise.allSettled(newCards.map((entry) => parseAndUpdatePastedCard(ctx, entry)));
}

function hasComposerContent(ctx: ChatActionContext, rawContent: string): boolean {
  if (rawContent) return true;
  return ctx.attachedElements.length > 0 || ctx.attachedImages.length > 0;
}

function shouldSkipSend(ctx: ChatActionContext, rawContent: string): boolean {
  return ctx.isStreaming || !hasComposerContent(ctx, rawContent);
}

function isStandaloneBuildImport(
  ctx: ChatActionContext,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): boolean {
  if (onlyElement) return false;
  if (ctx.attachedElements.length > 0 || ctx.attachedImages.length > 0) return false;
  return isBuildSource(rawContent);
}

function isBuildElement(el: AttachedBuildElement): boolean {
  const src = el.data?.source;
  return src !== "pasted_item" && src !== "overlay_compare";
}

function partitionAttached(attached: AttachedBuildElement[]): AttachedPartition {
  return {
    pasted: attached.filter((e) => e.data?.source === "pasted_item"),
    build: attached.filter(isBuildElement),
  };
}

function pastedQuestionText(ctx: ChatActionContext, pastedCount: number): string {
  return pastedCount >= 2 ? ctx.t("chat.q_compare_items") : ctx.t("chat.q_analyze_item");
}

function buildOrImageQuestion(
  ctx: ChatActionContext,
  buildCount: number,
  imageCount: number,
  buildNames: string
): string {
  if (buildCount > 0) return ctx.t("chat.q_why_used", { names: buildNames });
  return imageCount > 0 ? ctx.t("chat.q_screenshot") : "";
}

function resolveDefaultContent(
  ctx: ChatActionContext,
  partition: AttachedPartition,
  imageCount: number,
  buildNames: string
): string {
  if (partition.pasted.length > 0 && partition.build.length === 0) {
    return pastedQuestionText(ctx, partition.pasted.length);
  }
  return buildOrImageQuestion(ctx, partition.build.length, imageCount, buildNames);
}

function buildDisplayContent(
  ctx: ChatActionContext,
  rawContent: string,
  content: string,
  meta: { showPrefix: boolean; buildNames: string }
): string {
  if (meta.showPrefix) {
    return `[${ctx.t("chat.selected", { names: meta.buildNames })}]\n${rawContent}`;
  }
  return content;
}

function resolveInitialAttachments(
  ctx: ChatActionContext,
  onlyElement?: AttachedBuildElement
): { currentImages: string[]; currentAttached: AttachedBuildElement[] } {
  if (onlyElement) {
    return { currentImages: [], currentAttached: [onlyElement] };
  }
  return {
    currentImages: [...ctx.attachedImages],
    currentAttached: [...ctx.attachedElements],
  };
}

function shouldShowSelectionPrefix(rawContent: string, partition: AttachedPartition): boolean {
  return Boolean(rawContent) && partition.pasted.length === 0 && partition.build.length > 0;
}

function createSendDraft(
  ctx: ChatActionContext,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): SendDraft {
  const { currentImages, currentAttached } = resolveInitialAttachments(ctx, onlyElement);
  const partition = partitionAttached(currentAttached);
  const buildNames = partition.build
    .map((e) => `${e.name} (${ctx.shownSubtitle(e.subtitle)})`)
    .join(", ");
  const content = rawContent
    ? rawContent
    : resolveDefaultContent(ctx, partition, currentImages.length, buildNames);
  const showPrefix = shouldShowSelectionPrefix(rawContent, partition);
  const displayContent = buildDisplayContent(ctx, rawContent, content, { showPrefix, buildNames });
  return { content, displayContent, currentAttached, currentImages, onlyElement };
}

async function ensureSessionForMessage(ctx: ChatActionContext): Promise<string | null> {
  if (ctx.activeSessionId) return ctx.activeSessionId;
  try {
    const created = await createSession(
      "New Build Session",
      undefined,
      ctx.activeEnvKey,
      ctx.activeEnvTitle
    );
    ctx.setActiveSessionId(created.id);
    ctx.setActiveTitle(created.title);
    ctx.setActiveMemory(created.character_memory ? created.character_memory : EMPTY_MEMORY);
    ctx.setSessions((prev) => [created, ...prev]);
    return created.id;
  } catch (err) {
    console.warn("Failed to create session for message:", err);
    return null;
  }
}

function getActiveVariant(build: MobalyticsBuild | null, idx: number) {
  if (!build?.variants) return null;
  return build.variants[idx] ?? build.variants[0] ?? null;
}

function buildLoadedBuildContext(
  loadedBuild: MobalyticsBuild | null,
  activeVariantIdx: number
): Record<string, unknown> | null {
  const activeVariant = getActiveVariant(loadedBuild, activeVariantIdx);
  if (!loadedBuild || !activeVariant) return null;
  return {
    title: loadedBuild.title,
    url: loadedBuild.url,
    tags: loadedBuild.tags,
    guide_notes: loadedBuild.guide_notes,
    pob_stats: loadedBuild.pob_stats,
    pob_config: loadedBuild.pob_config,
    active_variant_title: activeVariant.title,
    items: activeVariant.items,
    swap_items: activeVariant.swap_items,
    skills: activeVariant.skills,
    passives: activeVariant.passives,
  };
}

function appendStatusIfNew(msg: UIMessage, label: string): UIMessage {
  const existing = msg.statuses ?? [];
  if (existing[existing.length - 1] === label) return msg;
  return { ...msg, statuses: [...existing, label] };
}

function applyTerminalEventToMessage(msg: UIMessage, event: StreamEvent): UIMessage {
  if (event.type === "done") return { ...msg, isStreaming: false };
  if (event.type === "error") return { ...msg, isStreaming: false, error: event.message };
  return msg;
}

function applyMetaEventToMessage(msg: UIMessage, event: StreamEvent): UIMessage {
  if (event.type === "passive_plan") return { ...msg, passivePlan: event.plan };
  if (event.type === "citations") return { ...msg, sources: event.sources };
  return applyTerminalEventToMessage(msg, event);
}

function applyStreamEventToMessage(msg: UIMessage, event: StreamEvent): UIMessage {
  if (event.type === "status") return appendStatusIfNew(msg, event.label);
  if (event.type === "token") return { ...msg, content: msg.content + event.text };
  if (event.type === "comparisons") return { ...msg, comparisons: event.comparisons };
  return applyMetaEventToMessage(msg, event);
}

function applyBuildUpdatedEvent(
  ctx: ChatActionContext,
  event: Extract<StreamEvent, { type: "build_updated" }>
): void {
  if (event.session_id !== ctx.activeSessionIdRef.current) return;
  ctx.setLoadedBuild(event.loaded_build ?? null);
  ctx.setActiveMemory(event.character_memory ? event.character_memory : EMPTY_MEMORY);
}

function applySessionUpdatedEvent(ctx: ChatActionContext, s: SessionSummary): void {
  ctx.setActiveTitle(s.title);
  ctx.setActiveMemory(s.character_memory ? s.character_memory : EMPTY_MEMORY);
  ctx.setSessions((prev) => [s, ...prev.filter((item) => item.id !== s.id)]);
}

function maybeMarkPassivePlan(
  ctx: ChatActionContext,
  event: StreamEvent,
  sid: string | null
): void {
  if (event.type !== "passive_plan") return;
  if (sid === ctx.activeSessionIdRef.current) ctx.markPlanOnTree(event.plan);
}

function handleStreamEvent(
  ctx: ChatActionContext,
  event: StreamEvent,
  meta: StreamMeta
): void {
  if (event.type === "build_updated") {
    applyBuildUpdatedEvent(ctx, event);
    return;
  }
  maybeMarkPassivePlan(ctx, event, meta.sid);
  if (event.type === "session_updated") {
    applySessionUpdatedEvent(ctx, event.session);
    return;
  }
  ctx.setMessages((prev) =>
    prev.map((msg) => (msg.id === meta.assistantId ? applyStreamEventToMessage(msg, event) : msg))
  );
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

function reportStreamError(ctx: ChatActionContext, assistantId: string, err: unknown): void {
  if (isAbortError(err)) return;
  const message = err instanceof Error ? err.message : ctx.t("err.server");
  ctx.setMessages((prev) =>
    prev.map((msg) =>
      msg.id === assistantId ? { ...msg, isStreaming: false, error: message } : msg
    )
  );
}

function clearComposerDraft(ctx: ChatActionContext): void {
  ctx.setInput("");
  ctx.setAttachedElements([]);
  ctx.setAttachedImages([]);
  ctx.setImageNotice(null);
}

function buildUserMessage(draft: SendDraft): UIMessage {
  return {
    id: crypto.randomUUID(),
    role: "user",
    content: draft.displayContent,
    attachedElements: draft.currentAttached.length > 0 ? draft.currentAttached : undefined,
    images: draft.currentImages.length > 0 ? draft.currentImages : undefined,
  };
}

function buildAssistantPlaceholder(assistantId: string): UIMessage {
  return {
    id: assistantId,
    role: "assistant",
    content: "",
    statuses: [],
    sources: [],
    isStreaming: true,
  };
}

function prepareTurnState(
  ctx: ChatActionContext,
  sid: string | null,
  draft: SendDraft
): PreparedTurn {
  const userMsg = buildUserMessage(draft);
  const assistantId = crypto.randomUUID();
  const nextHistory = [...ctx.messages, userMsg];
  ctx.followChatRef.current = true;
  ctx.setMessages([...nextHistory, buildAssistantPlaceholder(assistantId)]);
  if (!draft.onlyElement) clearComposerDraft(ctx);
  ctx.setIsStreaming(true);
  return {
    sid,
    assistantId,
    nextHistory,
    currentAttached: draft.currentAttached,
    currentImages: draft.currentImages,
  };
}

async function runChatStream(ctx: ChatActionContext, turn: PreparedTurn): Promise<void> {
  const loadedBuildContext = buildLoadedBuildContext(ctx.loadedBuild, ctx.activeVariantIdx);
  const controller = new AbortController();
  ctx.abortRef.current = controller;
  ctx.turnIdRef.current = turn.assistantId;
  const meta: StreamMeta = { sid: turn.sid, assistantId: turn.assistantId };
  try {
    await streamChat(
      turn.nextHistory.map((m) => ({ role: m.role, content: m.content })),
      ctx.mode,
      ctx.sourcesMode,
      (event) => handleStreamEvent(ctx, event, meta),
      controller.signal,
      turn.sid,
      turn.currentAttached,
      loadedBuildContext,
      turn.currentImages,
      turn.assistantId
    );
  } catch (err) {
    reportStreamError(ctx, turn.assistantId, err);
  } finally {
    ctx.setIsStreaming(false);
    ctx.abortRef.current = null;
  }
}

function trimRawContent(ctx: ChatActionContext, textOverride?: string): string {
  return (textOverride ?? ctx.input).trim();
}

async function tryImportStandaloneBuild(
  ctx: ChatActionContext,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): Promise<boolean> {
  if (!isStandaloneBuildImport(ctx, rawContent, onlyElement)) return false;
  if (await importBuildAction(ctx, rawContent)) ctx.setInput("");
  return true;
}

// ``onlyElement``: a one-click question about one thing; the draft and its attachments are kept
export async function sendMessageAction(
  ctx: ChatActionContext,
  textOverride?: string,
  onlyElement?: AttachedBuildElement
): Promise<void> {
  const rawContent = trimRawContent(ctx, textOverride);
  if (shouldSkipSend(ctx, rawContent)) return;
  if (await tryImportStandaloneBuild(ctx, rawContent, onlyElement)) return;
  const draft = createSendDraft(ctx, rawContent, onlyElement);
  const sid = await ensureSessionForMessage(ctx);
  const turn = prepareTurnState(ctx, sid, draft);
  await runChatStream(ctx, turn);
}
