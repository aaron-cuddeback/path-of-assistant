import type { Dispatch, SetStateAction } from "react";
import {
  type AttachedBuildElement,
  type CharacterMemory,
  type MobalyticsBuild,
  type ModelMode,
  type ParsedPoEItem,
  type PassivePlan,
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
import type { ChatWorkbenchAction } from "@/lib/chatWorkbenchReducer";
import { errorText } from "@/lib/translate";
import {
  type TranslateFn,
  type UIMessage,
  type WorkspaceTab,
  isBuildSource,
  quickParseItemPreview,
  splitPoeItemChunks,
} from "./_ChatInterfaceHelpers";
import type { ComposerHandle } from "./_ChatInterfaceHooks";

interface RefBox<T> {
  current: T;
}

export interface SessionActionDeps {
  sessions: SessionSummary[];
  activeSessionId: string | null;
  activeEnvKey: string;
  activeEnvTitle: string;
  isStreaming: boolean;
  dispatch: Dispatch<ChatWorkbenchAction>;
  setBuildStageOpen: (open: boolean) => void;
  clearAttachments: () => void;
  clearComposer: () => void;
  detachStream: () => void;
}

export interface BuildImportDeps {
  activeSessionId: string | null;
  loadedBuild: MobalyticsBuild | null;
  mobaLoading: boolean;
  dispatch: Dispatch<ChatWorkbenchAction>;
  setBuildStageOpen: (open: boolean) => void;
  setWorkspaceTab: (tab: WorkspaceTab) => void;
  clearAttachedElements: () => void;
  t: TranslateFn;
}

export interface OverlayLaunchDeps {
  dispatch: Dispatch<ChatWorkbenchAction>;
  t: TranslateFn;
}

export interface UndoLocalDeps {
  activeSessionId: string | null;
  activeSessionIdRef: RefBox<string | null>;
  undoingLocal: boolean;
  dispatch: Dispatch<ChatWorkbenchAction>;
}

export interface PastedItemDeps {
  setAttachedElements: Dispatch<SetStateAction<AttachedBuildElement[]>>;
  focusComposer: () => void;
}

export interface SendMessageDeps extends BuildImportDeps {
  activeEnvKey: string;
  activeEnvTitle: string;
  activeVariantIdx: number;
  messages: UIMessage[];
  input: string;
  mode: ModelMode;
  sourcesMode: SourcesMode;
  isStreaming: boolean;
  attachedElements: AttachedBuildElement[];
  attachedImages: string[];
  abortRef: RefBox<AbortController | null>;
  turnIdRef: RefBox<string | null>;
  followChatRef: RefBox<boolean>;
  activeSessionIdRef: RefBox<string | null>;
  composerRef: RefBox<ComposerHandle | null>;
  sendingRef?: RefBox<boolean>;
  clearComposer: () => void;
  markPlanOnTree: (plan: PassivePlan) => void;
  shownSubtitle: (subtitle: string) => string;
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

export async function loadSessionAction(deps: SessionActionDeps, sid: string): Promise<void> {
  if (deps.isStreaming) deps.detachStream();
  try {
    const detail = await getSession(sid);
    deps.dispatch({ type: "session_applied", detail });
    deps.setBuildStageOpen(Boolean(detail.loaded_build));
    deps.clearAttachments();
  } catch (err) {
    console.warn("Failed to load session:", err);
  }
}

function newSessionTitle(envKey: string, envTitle: string): string {
  return envKey === "general" ? "New Build Session" : `${envTitle} — New Chat`;
}

export async function createNewSessionInEnvAction(
  deps: SessionActionDeps,
  envKey = "general",
  envTitle = "General"
): Promise<void> {
  if (deps.isStreaming) deps.detachStream();
  try {
    const created = await createSession(
      newSessionTitle(envKey, envTitle),
      undefined,
      envKey,
      envTitle
    );
    deps.dispatch({ type: "session_prepended", session: created });
    deps.dispatch({
      type: "session_applied",
      detail: created,
      fallbackEnvKey: envKey,
      fallbackEnvTitle: created.env_title ? created.env_title : envTitle,
    });
    deps.setBuildStageOpen(Boolean(created.loaded_build));
    deps.clearComposer();
  } catch (err) {
    console.warn("Failed to create session:", err);
    deps.dispatch({ type: "session_reset_empty" });
  }
}

async function selectAfterDelete(
  deps: SessionActionDeps,
  remaining: SessionSummary[]
): Promise<void> {
  if (remaining.length > 0) {
    await loadSessionAction(deps, remaining[0].id);
    return;
  }
  deps.dispatch({ type: "session_reset_empty" });
}

export async function deleteSessionAction(deps: SessionActionDeps, sid: string): Promise<void> {
  try {
    await deleteSession(sid);
    const remaining = deps.sessions.filter((s) => s.id !== sid);
    deps.dispatch({ type: "sessions_loaded", sessions: remaining });
    if (deps.activeSessionId === sid) {
      await selectAfterDelete(deps, remaining);
    }
  } catch (err) {
    console.warn("Failed to delete session:", err);
  }
}

export async function saveMemoryAction(
  deps: SessionActionDeps,
  newTitle: string,
  newMemory: CharacterMemory
): Promise<void> {
  const sid = deps.activeSessionId;
  if (!sid) {
    const created = await createSession(
      newTitle,
      newMemory,
      deps.activeEnvKey,
      deps.activeEnvTitle
    );
    deps.dispatch({ type: "session_prepended", session: created });
    deps.dispatch({
      type: "session_applied",
      detail: created,
      fallbackEnvKey: deps.activeEnvKey,
      fallbackEnvTitle: deps.activeEnvTitle,
    });
    return;
  }
  const updated = await updateSession(sid, { title: newTitle, character_memory: newMemory });
  deps.dispatch({ type: "session_updated", session: updated });
}

export async function launchOverlayAction(deps: OverlayLaunchDeps): Promise<void> {
  deps.dispatch({ type: "flags_patched", patch: { overlayLaunching: true, mobaError: null } });
  try {
    const res = await launchInGameOverlay();
    const key = res.already_running ? "nav.overlay_active" : "nav.overlay_launched";
    deps.dispatch({ type: "flags_patched", patch: { overlayStatus: deps.t(key) } });
    window.setTimeout(() => {
      deps.dispatch({ type: "flags_patched", patch: { overlayStatus: null } });
    }, 4000);
  } catch (err) {
    deps.dispatch({
      type: "flags_patched",
      patch: { mobaError: errorText("err.overlay_launch", err) },
    });
  } finally {
    deps.dispatch({ type: "flags_patched", patch: { overlayLaunching: false } });
  }
}

async function executeUndoLocalChanges(deps: UndoLocalDeps, sid: string): Promise<void> {
  deps.dispatch({ type: "flags_patched", patch: { undoingLocal: true, mobaError: null } });
  try {
    const res = await undoOverlayLocalChanges(sid);
    if (deps.activeSessionIdRef.current === sid) {
      deps.dispatch({ type: "build_equipped", build: res.loaded_build });
    }
  } catch (err) {
    deps.dispatch({ type: "flags_patched", patch: { mobaError: errorText("err.undo", err) } });
  } finally {
    deps.dispatch({ type: "flags_patched", patch: { undoingLocal: false } });
  }
}

export async function undoLocalChangesAction(deps: UndoLocalDeps): Promise<void> {
  const sid = deps.activeSessionId;
  if (!sid || deps.undoingLocal) return;
  await executeUndoLocalChanges(deps, sid);
}

function dispatchImportedBuild(deps: BuildImportDeps, parsed: MobalyticsBuild): void {
  deps.dispatch({ type: "build_imported", build: parsed });
  deps.setBuildStageOpen(true);
  deps.setWorkspaceTab("equipment");
  deps.clearAttachedElements();
}

function shouldProceedSyncLocal(deps: BuildImportDeps): boolean {
  const localChanges = deps.loadedBuild?.local_changes?.length ?? 0;
  if (localChanges === 0) return true;
  return window.confirm(deps.t("local.refresh_confirm", { n: localChanges }));
}

export async function syncLocalPoBAction(deps: BuildImportDeps): Promise<void> {
  if (deps.mobaLoading || !shouldProceedSyncLocal(deps)) return;
  deps.dispatch({ type: "flags_patched", patch: { mobaLoading: true, mobaError: null } });
  try {
    const parsed = await syncLocalPoB2Build(deps.activeSessionId);
    dispatchImportedBuild(deps, parsed);
  } catch (err) {
    deps.dispatch({ type: "flags_patched", patch: { mobaError: errorText("err.refresh", err) } });
  } finally {
    deps.dispatch({ type: "flags_patched", patch: { mobaLoading: false } });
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
  deps: BuildImportDeps,
  source: string
): Promise<boolean> {
  const clean = source.trim();
  if (!clean || deps.mobaLoading) return false;
  deps.dispatch({ type: "flags_patched", patch: { mobaLoading: true, mobaError: null } });
  try {
    const parsed = await fetchImportedBuild(clean, deps.activeSessionId);
    dispatchImportedBuild(deps, parsed);
    return true;
  } catch (err) {
    deps.dispatch({ type: "flags_patched", patch: { mobaError: errorText("err.import", err) } });
    return false;
  } finally {
    deps.dispatch({ type: "flags_patched", patch: { mobaLoading: false } });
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
  deps: PastedItemDeps,
  entry: PastedItemCardEntry
): Promise<void> {
  try {
    const items = await parsePoE2Items(entry.chunk);
    const parsed = items[0];
    if (!parsed) return;
    deps.setAttachedElements((prev) =>
      prev.map((el) => updateCardWithParsedItem(el, entry.cardId, parsed))
    );
  } catch (err) {
    console.warn("Failed to parse pasted item:", err);
    deps.setAttachedElements((prev) =>
      prev.map((el) => finishCardParsing(el, entry.cardId))
    );
  }
}

export function attachPastedItemTextAction(deps: PastedItemDeps, rawItemText: string): void {
  const chunks = splitPoeItemChunks(rawItemText);
  if (chunks.length === 0) return;
  const newCards = chunks.map(buildPastedItemCard);
  deps.setAttachedElements((prev) => [...prev, ...newCards.map((c) => c.card)]);
  deps.focusComposer();
  void Promise.allSettled(newCards.map((entry) => parseAndUpdatePastedCard(deps, entry)));
}

function hasComposerContent(deps: SendMessageDeps, rawContent: string): boolean {
  if (rawContent) return true;
  return deps.attachedElements.length > 0 || deps.attachedImages.length > 0;
}

function shouldSkipSend(deps: SendMessageDeps, rawContent: string): boolean {
  return deps.isStreaming || !hasComposerContent(deps, rawContent);
}

function isStandaloneBuildImport(
  deps: SendMessageDeps,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): boolean {
  if (onlyElement) return false;
  if (deps.attachedElements.length > 0 || deps.attachedImages.length > 0) return false;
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

function pastedQuestionText(deps: SendMessageDeps, pastedCount: number): string {
  return pastedCount >= 2 ? deps.t("chat.q_compare_items") : deps.t("chat.q_analyze_item");
}

function buildOrImageQuestion(
  deps: SendMessageDeps,
  buildCount: number,
  imageCount: number,
  buildNames: string
): string {
  if (buildCount > 0) return deps.t("chat.q_why_used", { names: buildNames });
  return imageCount > 0 ? deps.t("chat.q_screenshot") : "";
}

function resolveDefaultContent(
  deps: SendMessageDeps,
  partition: AttachedPartition,
  imageCount: number,
  buildNames: string
): string {
  if (partition.pasted.length > 0 && partition.build.length === 0) {
    return pastedQuestionText(deps, partition.pasted.length);
  }
  return buildOrImageQuestion(deps, partition.build.length, imageCount, buildNames);
}

function buildDisplayContent(
  deps: SendMessageDeps,
  rawContent: string,
  content: string,
  meta: { showPrefix: boolean; buildNames: string }
): string {
  if (meta.showPrefix) {
    return `[${deps.t("chat.selected", { names: meta.buildNames })}]\n${rawContent}`;
  }
  return content;
}

function resolveInitialAttachments(
  deps: SendMessageDeps,
  onlyElement?: AttachedBuildElement
): { currentImages: string[]; currentAttached: AttachedBuildElement[] } {
  if (onlyElement) {
    return { currentImages: [], currentAttached: [onlyElement] };
  }
  return {
    currentImages: [...deps.attachedImages],
    currentAttached: [...deps.attachedElements],
  };
}

function shouldShowSelectionPrefix(rawContent: string, partition: AttachedPartition): boolean {
  return Boolean(rawContent) && partition.pasted.length === 0 && partition.build.length > 0;
}

function createSendDraft(
  deps: SendMessageDeps,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): SendDraft {
  const { currentImages, currentAttached } = resolveInitialAttachments(deps, onlyElement);
  const partition = partitionAttached(currentAttached);
  const buildNames = partition.build
    .map((e) => `${e.name} (${deps.shownSubtitle(e.subtitle)})`)
    .join(", ");
  const content = rawContent
    ? rawContent
    : resolveDefaultContent(deps, partition, currentImages.length, buildNames);
  const showPrefix = shouldShowSelectionPrefix(rawContent, partition);
  const displayContent = buildDisplayContent(deps, rawContent, content, { showPrefix, buildNames });
  return { content, displayContent, currentAttached, currentImages, onlyElement };
}

async function ensureSessionForMessage(deps: SendMessageDeps): Promise<string | null> {
  if (deps.activeSessionId) return deps.activeSessionId;
  try {
    const created = await createSession(
      "New Build Session",
      undefined,
      deps.activeEnvKey,
      deps.activeEnvTitle
    );
    deps.dispatch({ type: "session_prepended", session: created });
    deps.dispatch({
      type: "session_applied",
      detail: created,
      fallbackEnvKey: deps.activeEnvKey,
      fallbackEnvTitle: deps.activeEnvTitle,
    });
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

function maybeMarkPassivePlan(
  deps: SendMessageDeps,
  event: StreamEvent,
  sid: string | null
): void {
  if (event.type !== "passive_plan") return;
  if (sid === deps.activeSessionIdRef.current) deps.markPlanOnTree(event.plan);
}

function handleStreamEvent(deps: SendMessageDeps, event: StreamEvent, meta: StreamMeta): void {
  if (event.type === "build_updated" && event.session_id !== deps.activeSessionIdRef.current) {
    return;
  }
  maybeMarkPassivePlan(deps, event, meta.sid);
  deps.dispatch({ type: "stream_event", assistantId: meta.assistantId, event });
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

function reportStreamError(deps: SendMessageDeps, assistantId: string, err: unknown): void {
  if (isAbortError(err)) return;
  const message = err instanceof Error ? err.message : deps.t("err.server");
  deps.dispatch({ type: "stream_error", assistantId, message });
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
  deps: SendMessageDeps,
  sid: string | null,
  draft: SendDraft
): PreparedTurn {
  const userMsg = buildUserMessage(draft);
  const assistantId = crypto.randomUUID();
  const nextHistory = [...deps.messages, userMsg];
  deps.followChatRef.current = true;
  deps.dispatch({
    type: "stream_started",
    userMsg,
    assistantPlaceholder: buildAssistantPlaceholder(assistantId),
  });
  if (!draft.onlyElement) deps.clearComposer();
  return {
    sid,
    assistantId,
    nextHistory,
    currentAttached: draft.currentAttached,
    currentImages: draft.currentImages,
  };
}

async function runChatStream(deps: SendMessageDeps, turn: PreparedTurn): Promise<void> {
  const loadedBuildContext = buildLoadedBuildContext(deps.loadedBuild, deps.activeVariantIdx);
  const controller = new AbortController();
  deps.abortRef.current = controller;
  deps.turnIdRef.current = turn.assistantId;
  const meta: StreamMeta = { sid: turn.sid, assistantId: turn.assistantId };
  try {
    await streamChat(
      turn.nextHistory.map((m) => ({ role: m.role, content: m.content })),
      deps.mode,
      deps.sourcesMode,
      (event) => handleStreamEvent(deps, event, meta),
      controller.signal,
      turn.sid,
      turn.currentAttached,
      loadedBuildContext,
      turn.currentImages,
      turn.assistantId
    );
  } catch (err) {
    reportStreamError(deps, turn.assistantId, err);
  } finally {
    if (deps.abortRef.current === controller) {
      deps.dispatch({ type: "stream_finished" });
      deps.abortRef.current = null;
      deps.turnIdRef.current = "";
    }
  }
}

function trimRawContent(deps: SendMessageDeps, textOverride?: string): string {
  return (textOverride ?? deps.input).trim();
}

async function tryImportStandaloneBuild(
  deps: SendMessageDeps,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): Promise<boolean> {
  if (!isStandaloneBuildImport(deps, rawContent, onlyElement)) return false;
  if (await importBuildAction(deps, rawContent)) deps.composerRef.current?.clearInput();
  return true;
}

async function runGuardedSend(
  deps: SendMessageDeps,
  rawContent: string,
  onlyElement?: AttachedBuildElement
): Promise<void> {
  if (await tryImportStandaloneBuild(deps, rawContent, onlyElement)) return;
  const draft = createSendDraft(deps, rawContent, onlyElement);
  const sid = await ensureSessionForMessage(deps);
  const turn = prepareTurnState(deps, sid, draft);
  await runChatStream(deps, turn);
}

let activeSendToken = 0;

function isSendBlocked(deps: SendMessageDeps, rawContent: string): boolean {
  return shouldSkipSend(deps, rawContent) || Boolean(deps.sendingRef?.current);
}

function setSendingFlag(ref: RefBox<boolean> | undefined, value: boolean): void {
  if (ref) ref.current = value;
}

export async function sendMessageAction(
  deps: SendMessageDeps,
  textOverride?: string,
  onlyElement?: AttachedBuildElement
): Promise<void> {
  const rawContent = trimRawContent(deps, textOverride);
  if (isSendBlocked(deps, rawContent)) return;
  const sendToken = (activeSendToken += 1);
  setSendingFlag(deps.sendingRef, true);
  try {
    await runGuardedSend(deps, rawContent, onlyElement);
  } finally {
    if (activeSendToken === sendToken) setSendingFlag(deps.sendingRef, false);
  }
}
