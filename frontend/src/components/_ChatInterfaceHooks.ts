"use client";

import {
  type Dispatch,
  type DragEvent as ReactDragEvent,
  type FormEvent,
  type MouseEvent as ReactMouseEvent,
  type RefObject,
  type SetStateAction,
  type WheelEvent as ReactWheelEvent,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import {
  type AttachedBuildElement,
  type CharacterMemory,
  type ClientLogState,
  type ModelMode,
  type OverlayComparisonResult,
  type OverlayLocalChangeResponse,
  type PassivePlan,
  type SessionSummary,
  type SourcesMode,
  askAboutComparison,
  getOverlayEventsUrl,
  getOverlayState,
  getSession,
  listSessions,
  stopChatTurn,
} from "@/lib/api";
import {
  type ImageNoticeSpec,
  appendImageWithinCap,
  planImageBatch,
  validateImageDataUrl,
} from "@/lib/chatAttachments";
import { canAcceptDragTypes, classifyDropPayload } from "@/lib/chatDropPaste";
import {
  type ChatScrollRestoreAnchor,
  computePrependScrollTop,
  evaluateChatScroll,
  shouldDisengageFollowOnWheel,
} from "@/lib/chatScroll";
import {
  type ChatWorkbenchAction,
  INITIAL_CHAT_WORKBENCH_STATE,
  chatWorkbenchReducer,
} from "@/lib/chatWorkbenchReducer";
import { checkForUpdates, registerAutoUpdateOnClose } from "@/lib/settings";
import { connectOverlayEvents } from "@/lib/sse";
import { DRAG_MIME } from "./MobalyticsPanel";
import {
  type BuildImportDeps,
  type OverlayLaunchDeps,
  type SendMessageDeps,
  type SessionActionDeps,
  type UndoLocalDeps,
  attachPastedItemTextAction,
  createNewSessionInEnvAction,
  deleteSessionAction,
  importBuildAction,
  launchOverlayAction,
  loadSessionAction,
  saveMemoryAction,
  sendMessageAction,
  syncLocalPoBAction,
  undoLocalChangesAction,
} from "./_ChatInterfaceActions";
import {
  DEFAULT_CHAT_WIDTH,
  EMPTY_MEMORY,
  type EnvGroup,
  MAX_ATTACHED_IMAGES,
  MAX_IMAGE_DATA_URL_CHARS,
  MESSAGE_WINDOW_SIZE,
  MIN_CHAT_WIDTH,
  type TranslateFn,
  type UIMessage,
  type WorkspaceTab,
  computeMaxChatWidth,
  normalizeEnvTitle,
} from "./_ChatInterfaceHelpers";

import type { ComposerHandle } from "./_ChatInterfaceComposer";
export type { ComposerHandle };

export interface UseChatScrollOptions {
  activeSessionId: string | null;
  messages: UIMessage[];
  visibleCount: number;
  followChatRef: RefObject<boolean>;
  onStepVisibleCount: (nextVisibleCount: number) => void;
}

export interface UseComposerAttachmentsOptions {
  composerRef: RefObject<ComposerHandle | null>;
  t: TranslateFn;
}

export interface UseOverlayAndUpdateSyncOptions {
  settingsOpen: boolean;
  activeSessionIdRef: RefObject<string | null>;
  dispatch: Dispatch<ChatWorkbenchAction>;
}

export interface UseChatSessionControllerOptions {
  composerRef: RefObject<ComposerHandle | null>;
  attachedElements: AttachedBuildElement[];
  attachedImages: string[];
  clearAttachedElements: () => void;
  clearAttachments: () => void;
  setBuildStageOpen: (open: boolean) => void;
  setWorkspaceTab: (tab: WorkspaceTab) => void;
  markPlanOnTree: (plan: PassivePlan) => void;
  shownSubtitle: (subtitle: string) => string;
  t: TranslateFn;
  input?: string;
}

function clampChatWidth(prev: number, sidebarOpen: boolean): number {
  const maxW = computeMaxChatWidth(sidebarOpen);
  return Math.min(maxW, Math.max(MIN_CHAT_WIDTH, prev));
}

function buildEnvGroups(sessions: SessionSummary[]): EnvGroup[] {
  const map = new Map<string, EnvGroup>();
  for (const s of sessions) {
    const key = s.env_key || "general";
    if (!map.has(key)) {
      map.set(key, {
        envKey: key,
        envTitle: normalizeEnvTitle(s.env_title),
        isBuildEnv: key !== "general",
        sessions: [],
      });
    }
    const group = map.get(key);
    if (group) group.sessions.push(s);
  }
  return Array.from(map.values());
}

function noticeMessage(notice: ImageNoticeSpec, t: TranslateFn): string | null {
  if (notice.kind === "max") return t("chat.img_max", { max: notice.max });
  if (notice.kind === "truncated") {
    return t("chat.img_some", { n: notice.count, max: notice.max });
  }
  return null;
}

function refreshSessionAfterBuildUpdate(
  changed: unknown,
  activeSessionIdRef: RefObject<string | null>,
  dispatch: Dispatch<ChatWorkbenchAction>
): void {
  const sid = activeSessionIdRef.current;
  if (!sid || changed !== sid) return;
  getSession(sid)
    .then((detail) => {
      if (activeSessionIdRef.current !== sid) return;
      dispatch({
        type: "build_refreshed",
        build: detail.loaded_build || null,
        memory: detail.character_memory || EMPTY_MEMORY,
      });
    })
    .catch((err) => {
      console.warn("[ChatInterface] Failed to refresh session after build update:", err);
    });
}

function handleOverlayEventPayload(
  rawData: string,
  activeSessionIdRef: RefObject<string | null>,
  dispatch: Dispatch<ChatWorkbenchAction>,
  setClientLog: (log: ClientLogState) => void
): void {
  try {
    const msg = JSON.parse(rawData);
    if (msg.type === "client_log" && msg.payload) {
      setClientLog(msg.payload as ClientLogState);
      return;
    }
    if (msg.type === "build_updated") {
      refreshSessionAfterBuildUpdate(
        msg.payload?.session_id ?? msg.session_id,
        activeSessionIdRef,
        dispatch
      );
    }
  } catch (err) {
    console.warn("[ChatInterface] Ignored non-JSON overlay SSE event:", err);
  }
}

function useChatWidthResize(
  sidebarOpen: boolean,
  isResizing: boolean,
  setChatWidth: Dispatch<SetStateAction<number>>,
  setIsResizing: Dispatch<SetStateAction<boolean>>
): void {
  useEffect(() => {
    const onResize = () => setChatWidth((prev) => clampChatWidth(prev, sidebarOpen));
    onResize();
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [sidebarOpen, setChatWidth]);

  useEffect(() => {
    if (!isResizing) return;
    const onMouseMove = (e: MouseEvent) => {
      setChatWidth(clampChatWidth(window.innerWidth - e.clientX, sidebarOpen));
    };
    const onMouseUp = () => setIsResizing(false);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, [isResizing, sidebarOpen, setChatWidth, setIsResizing]);
}

export function useWorkbenchLayout() {
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [buildStageOpen, setBuildStageOpen] = useState(false);
  const [workspaceTab, setWorkspaceTab] = useState<WorkspaceTab>("equipment");
  const [chatWidth, setChatWidth] = useState(DEFAULT_CHAT_WIDTH);
  const [isResizing, setIsResizing] = useState(false);
  useChatWidthResize(sidebarOpen, isResizing, setChatWidth, setIsResizing);

  const isWideChat = chatWidth >= Math.min(540, computeMaxChatWidth(sidebarOpen) - 20);
  const toggleSidebar = useCallback(() => setSidebarOpen((v) => !v), []);
  const toggleChatWidth = useCallback(() => {
    setChatWidth(isWideChat ? DEFAULT_CHAT_WIDTH : computeMaxChatWidth(sidebarOpen));
  }, [isWideChat, sidebarOpen]);
  const openBuildStage = useCallback(() => setBuildStageOpen(true), []);
  const hideBuildStage = useCallback(() => setBuildStageOpen(false), []);
  const openTreeTab = useCallback(() => {
    setWorkspaceTab("tree");
    setBuildStageOpen(true);
  }, []);
  const startResizing = useCallback(() => setIsResizing(true), []);

  return {
    sidebarOpen, buildStageOpen, setBuildStageOpen,
    workspaceTab, setWorkspaceTab,
    chatWidth, isResizing, isWideChat,
    toggleSidebar, toggleChatWidth,
    openBuildStage, hideBuildStage, openTreeTab, startResizing,
  };
}

function useChatScrollEffects(
  activeSessionId: string | null,
  messages: UIMessage[],
  visibleCount: number,
  bottomRef: RefObject<HTMLDivElement | null>,
  messagesContainerRef: RefObject<HTMLDivElement | null>,
  followChatRef: RefObject<boolean>,
  pendingScrollRestoreRef: RefObject<ChatScrollRestoreAnchor | null>
): void {
  useEffect(() => {
    if (followChatRef.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, bottomRef, followChatRef]);

  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    followChatRef.current = true;
    if (container) container.scrollTop = container.scrollHeight;
  }, [activeSessionId, messagesContainerRef, followChatRef]);

  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    const prev = pendingScrollRestoreRef.current;
    if (container && prev !== null) {
      container.scrollTop = computePrependScrollTop(prev, container.scrollHeight);
      pendingScrollRestoreRef.current = null;
    }
  }, [visibleCount, messagesContainerRef, pendingScrollRestoreRef]);
}

export function useChatScroll(options: UseChatScrollOptions) {
  const { activeSessionId, messages, visibleCount, followChatRef, onStepVisibleCount } = options;
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const messagesContainerRef = useRef<HTMLDivElement | null>(null);
  const lastScrollTopRef = useRef(0);
  const pendingScrollRestoreRef = useRef<ChatScrollRestoreAnchor | null>(null);

  useChatScrollEffects(
    activeSessionId, messages, visibleCount,
    bottomRef, messagesContainerRef, followChatRef, pendingScrollRestoreRef
  );

  const visibleMessages = useMemo(() => messages.slice(-visibleCount), [messages, visibleCount]);
  const handleMessagesWheel = useCallback((e: ReactWheelEvent<HTMLDivElement>) => {
    if (shouldDisengageFollowOnWheel(e.deltaY, e.currentTarget.scrollTop)) followChatRef.current = false;
  }, [followChatRef]);
  const handleMessagesScroll = useCallback(() => {
    const c = messagesContainerRef.current;
    if (!c) return;
    const tr = evaluateChatScroll(
      { scrollTop: c.scrollTop, scrollHeight: c.scrollHeight, clientHeight: c.clientHeight },
      { follow: followChatRef.current, lastScrollTop: lastScrollTopRef.current },
      { visibleCount, totalMessages: messages.length, windowStep: MESSAGE_WINDOW_SIZE }
    );
    followChatRef.current = tr.follow;
    lastScrollTopRef.current = tr.lastScrollTop;
    if (tr.prependAnchor !== null) {
      pendingScrollRestoreRef.current = tr.prependAnchor;
      onStepVisibleCount(tr.nextVisibleCount);
    }
  }, [visibleCount, messages.length, onStepVisibleCount, followChatRef]);

  return { bottomRef, messagesContainerRef, followChatRef, visibleMessages, handleMessagesWheel, handleMessagesScroll };
}

interface ImageReadTag {
  epoch: number;
  noticeBatch: number;
}

interface ImageReadGuard {
  epochRef: RefObject<number>;
  noticeBatchRef: RefObject<number>;
  pendingRef: RefObject<number>;
  readersRef: RefObject<Set<FileReader>>;
}

function finishImageRead(guard: ImageReadGuard, reader: FileReader, epoch: number): void {
  guard.readersRef.current.delete(reader);
  if (guard.epochRef.current === epoch && guard.pendingRef.current > 0) {
    guard.pendingRef.current -= 1;
  }
}

function canUpdateImageNotice(guard: ImageReadGuard, tag: ImageReadTag): boolean {
  return guard.epochRef.current === tag.epoch && guard.noticeBatchRef.current === tag.noticeBatch;
}

function reportInvalidImage(
  reason: string,
  tag: ImageReadTag,
  guard: ImageReadGuard,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  t: TranslateFn
): void {
  if (reason === "too_large" && canUpdateImageNotice(guard, tag)) {
    setImageNotice(t("chat.img_large"));
  }
}

function appendLoadedDataUrl(
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  dataUrl: string
): void {
  setAttachedImages((prev) => {
    const next = appendImageWithinCap(prev, dataUrl, MAX_ATTACHED_IMAGES);
    return next === prev ? prev : Array.from(next);
  });
}

function applyLoadedImage(
  reader: FileReader,
  tag: ImageReadTag,
  guard: ImageReadGuard,
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  t: TranslateFn
): void {
  const activeEpoch = guard.epochRef.current === tag.epoch;
  finishImageRead(guard, reader, tag.epoch);
  if (!activeEpoch) return;
  const validation = validateImageDataUrl(reader.result, MAX_IMAGE_DATA_URL_CHARS);
  if (!validation.ok) {
    reportInvalidImage(validation.reason, tag, guard, setImageNotice, t);
    return;
  }
  appendLoadedDataUrl(setAttachedImages, validation.dataUrl);
}

function readImageFile(
  file: File,
  tag: ImageReadTag,
  guard: ImageReadGuard,
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  t: TranslateFn
): void {
  const reader = new FileReader();
  guard.pendingRef.current += 1;
  guard.readersRef.current.add(reader);
  reader.onerror = () => {
    const showNotice = canUpdateImageNotice(guard, tag);
    finishImageRead(guard, reader, tag.epoch);
    if (showNotice) setImageNotice(t("chat.img_read_error"));
  };
  reader.onload = () => {
    applyLoadedImage(reader, tag, guard, setAttachedImages, setImageNotice, t);
  };
  try {
    reader.readAsDataURL(file);
  } catch {
    const showNotice = canUpdateImageNotice(guard, tag);
    finishImageRead(guard, reader, tag.epoch);
    if (showNotice) setImageNotice(t("chat.img_read_error"));
  }
}

function useAttachmentDropHandlers(
  isDragOver: boolean,
  setIsDragOver: (over: boolean) => void,
  attachElement: (el: AttachedBuildElement) => void,
  attachImageFiles: (files: File[]) => void
) {
  const handleDragOver = useCallback(
    (e: ReactDragEvent) => {
      if (!canAcceptDragTypes(Array.from(e.dataTransfer.types), DRAG_MIME)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      if (!isDragOver) setIsDragOver(true);
    },
    [isDragOver, setIsDragOver]
  );

  const handleDragLeave = useCallback(() => {
    if (isDragOver) setIsDragOver(false);
  }, [isDragOver, setIsDragOver]);

  const handleDrop = useCallback(
    (e: ReactDragEvent) => {
      e.preventDefault();
      setIsDragOver(false);
      const result = classifyDropPayload<AttachedBuildElement, File>({
        dragPayload: e.dataTransfer.getData(DRAG_MIME),
        files: Array.from(e.dataTransfer.files || []),
      });
      if (result.kind === "element") attachElement(result.element);
      else if (result.kind === "malformed_element") {
        console.warn("[ChatInterface] Ignored malformed drag payload:", result.error);
      } else if (result.kind === "images") attachImageFiles(result.files);
    },
    [setIsDragOver, attachElement, attachImageFiles]
  );

  return { handleDragOver, handleDragLeave, handleDrop };
}

function useAttachmentMutations(
  setAttachedElements: Dispatch<SetStateAction<AttachedBuildElement[]>>,
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  invalidateImageReads: () => void,
  bumpNoticeBatch: () => void
) {
  const clearAttachedElements = useCallback(() => setAttachedElements([]), [setAttachedElements]);
  const clearAttachments = useCallback(() => {
    invalidateImageReads();
    setAttachedElements([]);
    setAttachedImages([]);
    setImageNotice(null);
  }, [invalidateImageReads, setAttachedElements, setAttachedImages, setImageNotice]);
  const removePastedElement = useCallback(
    (cardId: unknown) =>
      setAttachedElements((prev) => prev.filter((x) => x.data?.card_id !== cardId)),
    [setAttachedElements]
  );
  const removeBuildElement = useCallback(
    (kind: AttachedBuildElement["kind"], name: string) =>
      setAttachedElements((prev) => prev.filter((x) => !(x.kind === kind && x.name === name))),
    [setAttachedElements]
  );
  const removeImage = useCallback(
    (idx: number) => {
      bumpNoticeBatch();
      setAttachedImages((prev) => prev.filter((_, i) => i !== idx));
      setImageNotice(null);
    },
    [bumpNoticeBatch, setAttachedImages, setImageNotice]
  );
  const dismissImageNotice = useCallback(() => {
    bumpNoticeBatch();
    setImageNotice(null);
  }, [bumpNoticeBatch, setImageNotice]);

  return {
    clearAttachedElements,
    clearAttachments,
    removePastedElement,
    removeBuildElement,
    removeImage,
    dismissImageNotice,
  };
}

function appendUniqueElement(
  prev: AttachedBuildElement[],
  el: AttachedBuildElement
): AttachedBuildElement[] {
  return prev.some((x) => x.kind === el.kind && x.name === el.name) ? prev : [...prev, el];
}

function runImageBatch(
  files: File[],
  attachedImageCount: number,
  guard: ImageReadGuard,
  composerRef: RefObject<ComposerHandle | null>,
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  t: TranslateFn
): void {
  const reserved = attachedImageCount + guard.pendingRef.current;
  const plan = planImageBatch(files, reserved, MAX_ATTACHED_IMAGES);
  if (!plan) return;
  guard.noticeBatchRef.current += 1;
  const tag: ImageReadTag = {
    epoch: guard.epochRef.current,
    noticeBatch: guard.noticeBatchRef.current,
  };
  setImageNotice(noticeMessage(plan.notice, t));
  if (plan.notice.kind === "max") return;
  plan.accepted.forEach((file) =>
    readImageFile(file, tag, guard, setAttachedImages, setImageNotice, t)
  );
  composerRef.current?.focus();
}

function useAttachmentAddHandlers(
  composerRef: RefObject<ComposerHandle | null>,
  attachedImageCount: number,
  guard: ImageReadGuard,
  setAttachedElements: Dispatch<SetStateAction<AttachedBuildElement[]>>,
  setAttachedImages: Dispatch<SetStateAction<string[]>>,
  setImageNotice: Dispatch<SetStateAction<string | null>>,
  t: TranslateFn
) {
  const attachElement = useCallback(
    (el: AttachedBuildElement) => {
      setAttachedElements((prev) => appendUniqueElement(prev, el));
      composerRef.current?.focus();
    },
    [composerRef, setAttachedElements]
  );
  const attachImageFiles = useCallback(
    (files: File[]) =>
      runImageBatch(
        files,
        attachedImageCount,
        guard,
        composerRef,
        setAttachedImages,
        setImageNotice,
        t
      ),
    [attachedImageCount, composerRef, guard, setAttachedImages, setImageNotice, t]
  );
  const attachPastedItemText = useCallback(
    (rawItemText: string) =>
      attachPastedItemTextAction(
        { setAttachedElements, focusComposer: () => composerRef.current?.focus() },
        rawItemText
      ),
    [composerRef, setAttachedElements]
  );
  return { attachElement, attachImageFiles, attachPastedItemText };
}

export function useComposerAttachments(options: UseComposerAttachmentsOptions) {
  const { composerRef, t } = options;
  const [attachedElements, setAttachedElements] = useState<AttachedBuildElement[]>([]);
  const [attachedImages, setAttachedImages] = useState<string[]>([]);
  const [imageNotice, setImageNotice] = useState<string | null>(null);
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);

  const epochRef = useRef(0);
  const noticeBatchRef = useRef(0);
  const pendingRef = useRef(0);
  const readersRef = useRef<Set<FileReader>>(new Set());
  const guard = useMemo<ImageReadGuard>(
    () => ({ epochRef, noticeBatchRef, pendingRef, readersRef }),
    []
  );
  const bumpNoticeBatch = useCallback(() => {
    guard.noticeBatchRef.current += 1;
  }, [guard]);
  const invalidateImageReads = useCallback(() => {
    guard.epochRef.current += 1;
    guard.noticeBatchRef.current += 1;
    guard.pendingRef.current = 0;
    for (const reader of guard.readersRef.current) reader.abort();
    guard.readersRef.current.clear();
  }, [guard]);
  useEffect(() => invalidateImageReads, [invalidateImageReads]);

  const addHandlers = useAttachmentAddHandlers(
    composerRef,
    attachedImages.length,
    guard,
    setAttachedElements,
    setAttachedImages,
    setImageNotice,
    t
  );
  const dropHandlers = useAttachmentDropHandlers(
    isDragOver,
    setIsDragOver,
    addHandlers.attachElement,
    addHandlers.attachImageFiles
  );
  const mutations = useAttachmentMutations(
    setAttachedElements,
    setAttachedImages,
    setImageNotice,
    invalidateImageReads,
    bumpNoticeBatch
  );

  return {
    attachedElements,
    attachedImages,
    imageNotice,
    lightboxImage,
    setLightboxImage,
    isDragOver,
    ...addHandlers,
    ...dropHandlers,
    ...mutations,
  };
}

function mapUpdateBadge(state: string): "update" | "restart" | null {
  if (state === "update_available") return "update";
  if (state === "restart_pending") return "restart";
  return null;
}

function useInitialOverlayState(
  setClientLog: Dispatch<SetStateAction<ClientLogState | null>>
): void {
  useEffect(() => {
    let cancelled = false;
    getOverlayState()
      .then((s) => {
        if (!cancelled) setClientLog(s.client_log);
      })
      .catch((err) => {
        if (!cancelled) console.warn("[ChatInterface] Failed to load initial overlay state:", err);
      });
    return () => {
      cancelled = true;
    };
  }, [setClientLog]);
}

export function useOverlayAndUpdateSync(options: UseOverlayAndUpdateSyncOptions) {
  const { settingsOpen, activeSessionIdRef, dispatch } = options;
  const [updateBadge, setUpdateBadge] = useState<"update" | "restart" | null>(null);
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);

  useEffect(() => {
    return registerAutoUpdateOnClose();
  }, []);

  useEffect(() => {
    let cancelled = false;
    checkForUpdates().then((status) => {
      if (!cancelled) setUpdateBadge(mapUpdateBadge(status.state));
    });
    return () => {
      cancelled = true;
    };
  }, [settingsOpen]);

  useEffect(() => {
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) =>
      handleOverlayEventPayload(rawData, activeSessionIdRef, dispatch, setClientLog)
    );
    return () => es.close();
  }, [activeSessionIdRef, dispatch]);

  useInitialOverlayState(setClientLog);

  return { updateBadge, clientLog };
}

interface ControllerRefs {
  streamAbortRef: RefObject<AbortController | null>;
  turnIdRef: RefObject<string | null>;
  followChatRef: RefObject<boolean>;
  activeSessionIdRef: RefObject<string | null>;
  sendingRef: RefObject<boolean>;
}

function buildCoreActionDeps(
  state: typeof INITIAL_CHAT_WORKBENCH_STATE,
  dispatch: Dispatch<ChatWorkbenchAction>,
  options: UseChatSessionControllerOptions,
  activeSessionIdRef: RefObject<string | null>,
  detachStream: () => void
) {
  const clearComposer = () => {
    options.clearAttachments();
    options.composerRef.current?.clearInput();
  };
  const sessionDeps: SessionActionDeps = {
    sessions: state.sessions,
    activeSessionId: state.activeSessionId,
    activeEnvKey: state.activeEnvKey,
    activeEnvTitle: state.activeEnvTitle,
    isStreaming: state.isStreaming,
    dispatch,
    setBuildStageOpen: options.setBuildStageOpen,
    clearAttachments: options.clearAttachments,
    clearComposer,
    detachStream,
  };
  const buildImportDeps: BuildImportDeps = {
    activeSessionId: state.activeSessionId,
    loadedBuild: state.loadedBuild,
    mobaLoading: state.mobaLoading,
    dispatch,
    setBuildStageOpen: options.setBuildStageOpen,
    setWorkspaceTab: options.setWorkspaceTab,
    clearAttachedElements: options.clearAttachedElements,
    t: options.t,
  };
  const overlayDeps: OverlayLaunchDeps = { dispatch, t: options.t };
  const undoDeps: UndoLocalDeps = {
    activeSessionId: state.activeSessionId,
    activeSessionIdRef,
    undoingLocal: state.undoingLocal,
    dispatch,
  };
  return { sessionDeps, buildImportDeps, overlayDeps, undoDeps, clearComposer };
}

function buildSendDeps(
  state: typeof INITIAL_CHAT_WORKBENCH_STATE,
  buildImportDeps: BuildImportDeps,
  options: UseChatSessionControllerOptions,
  refs: ControllerRefs,
  clearComposer: () => void
): SendMessageDeps {
  const mode: ModelMode = "auto";
  const sourcesMode: SourcesMode = "full";
  return {
    ...buildImportDeps,
    activeEnvKey: state.activeEnvKey,
    activeEnvTitle: state.activeEnvTitle,
    activeVariantIdx: state.activeVariantIdx,
    messages: state.messages,
    input: options.input ?? "",
    mode,
    sourcesMode,
    isStreaming: state.isStreaming,
    attachedElements: options.attachedElements,
    attachedImages: options.attachedImages,
    abortRef: refs.streamAbortRef,
    turnIdRef: refs.turnIdRef,
    followChatRef: refs.followChatRef,
    activeSessionIdRef: refs.activeSessionIdRef,
    composerRef: options.composerRef,
    sendingRef: refs.sendingRef,
    clearComposer,
    markPlanOnTree: options.markPlanOnTree,
    shownSubtitle: options.shownSubtitle,
  };
}

interface LatestControllerSnapshot {
  state: typeof INITIAL_CHAT_WORKBENCH_STATE;
  core: ReturnType<typeof buildCoreActionDeps>;
  sendDeps: SendMessageDeps;
}

function buildControllerHandlers(
  latestRef: RefObject<LatestControllerSnapshot>,
  dispatch: Dispatch<ChatWorkbenchAction>,
  activeSessionIdRef: RefObject<string | null>,
  handleStop: () => void
) {
  const importBuild = (source: string) =>
    importBuildAction(latestRef.current.core.buildImportDeps, source);
  const sendMessage = (textOverride?: string, onlyElement?: AttachedBuildElement) =>
    sendMessageAction(latestRef.current.sendDeps, textOverride, onlyElement);
  return {
    loadSession: (sid: string) => loadSessionAction(latestRef.current.core.sessionDeps, sid),
    handleNewSessionInEnv: (envKey = "general", envTitle = "General") =>
      createNewSessionInEnvAction(latestRef.current.core.sessionDeps, envKey, envTitle),
    handleDeleteSession: (e: ReactMouseEvent, sid: string) => {
      e.stopPropagation();
      return deleteSessionAction(latestRef.current.core.sessionDeps, sid);
    },
    handleSaveMemory: (newTitle: string, newMemory: CharacterMemory) =>
      saveMemoryAction(latestRef.current.core.sessionDeps, newTitle, newMemory),
    handleLaunchOverlay: () => launchOverlayAction(latestRef.current.core.overlayDeps),
    handleUndoLocalChanges: () => undoLocalChangesAction(latestRef.current.core.undoDeps),
    handleSyncLocalPoB: () => syncLocalPoBAction(latestRef.current.core.buildImportDeps),
    importBuild,
    handleLoadMobalytics: async (e?: FormEvent) => {
      e?.preventDefault();
      await importBuild(latestRef.current.state.mobaUrl);
    },
    sendMessage,
    handleStop,
    handleItemEquipped: (res: OverlayLocalChangeResponse) => {
      if (activeSessionIdRef.current === res.session_id) {
        dispatch({ type: "build_equipped", build: res.loaded_build });
      }
    },
    handleAskAboutItem: (comparison: OverlayComparisonResult) => {
      const { prompt, element } = askAboutComparison(comparison);
      return sendMessage(prompt, element);
    },
    setMobaUrl: (mobaUrl: string) => dispatch({ type: "flags_patched", patch: { mobaUrl } }),
    setActiveVariantIdx: (activeVariantIdx: number) =>
      dispatch({ type: "flags_patched", patch: { activeVariantIdx } }),
    stepVisibleCount: (visibleCount: number) =>
      dispatch({ type: "visible_count_stepped", visibleCount }),
  };
}

async function fetchAndLoadFirstSession(
  isCancelled: () => boolean,
  dispatch: Dispatch<ChatWorkbenchAction>,
  loadSessionRef: RefObject<(sid: string) => Promise<void>>
): Promise<void> {
  const list = await listSessions();
  if (isCancelled()) return;
  dispatch({ type: "sessions_loaded", sessions: list });
  if (list.length > 0) await loadSessionRef.current(list[0].id);
}

async function loadInitialSessions(
  isCancelled: () => boolean,
  dispatch: Dispatch<ChatWorkbenchAction>,
  loadSessionRef: RefObject<(sid: string) => Promise<void>>
): Promise<void> {
  try {
    await fetchAndLoadFirstSession(isCancelled, dispatch, loadSessionRef);
  } catch (err) {
    if (!isCancelled()) console.warn("[ChatInterface] Failed to load initial sessions:", err);
  }
}

function useInitialSessionLoad(
  dispatch: Dispatch<ChatWorkbenchAction>,
  loadSession: (sid: string) => Promise<void>
): void {
  const loadSessionRef = useRef(loadSession);
  loadSessionRef.current = loadSession;
  useEffect(() => {
    let cancelled = false;
    void loadInitialSessions(() => cancelled, dispatch, loadSessionRef);
    return () => {
      cancelled = true;
    };
  }, [dispatch]);
}

export function useChatSessionController(options: UseChatSessionControllerOptions) {
  const [state, dispatch] = useReducer(chatWorkbenchReducer, INITIAL_CHAT_WORKBENCH_STATE);
  const streamAbortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef<string | null>(null);
  const followChatRef = useRef(true);
  const activeSessionIdRef = useRef<string | null>(null);
  const sendingRef = useRef(false);
  useLayoutEffect(() => {
    activeSessionIdRef.current = state.activeSessionId;
  }, [state.activeSessionId]);

  const detachStream = useCallback(() => {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    sendingRef.current = false;
    turnIdRef.current = "";
    dispatch({ type: "stream_detached" });
  }, []);
  const handleStop = useCallback(() => {
    if (turnIdRef.current) void stopChatTurn(turnIdRef.current);
    detachStream();
  }, [detachStream]);

  const refs: ControllerRefs = {
    streamAbortRef,
    turnIdRef,
    followChatRef,
    activeSessionIdRef,
    sendingRef,
  };
  const core = buildCoreActionDeps(state, dispatch, options, activeSessionIdRef, detachStream);
  const sendDeps = buildSendDeps(state, core.buildImportDeps, options, refs, core.clearComposer);
  const latestRef = useRef<LatestControllerSnapshot>({ state, core, sendDeps });
  latestRef.current = { state, core, sendDeps };
  const handlers = useMemo(
    () => buildControllerHandlers(latestRef, dispatch, activeSessionIdRef, handleStop),
    [dispatch, activeSessionIdRef, handleStop]
  );
  useInitialSessionLoad(dispatch, handlers.loadSession);
  const envGroups = useMemo(() => buildEnvGroups(state.sessions), [state.sessions]);

  return {
    state,
    dispatch,
    envGroups,
    ...refs,
    detachStream,
    ...handlers,
  };
}
