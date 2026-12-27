"use client";

import { connectOverlayEvents } from "@/lib/sse";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type WheelEvent as ReactWheelEvent,
} from "react";
import { MapPin } from "lucide-react";
import {
  AttachedBuildElement,
  CharacterMemory,
  ClientLogState,
  MobalyticsBuild,
  ModelMode,
  ParsedPoEItem,
  SessionSummary,
  OverlayComparisonResult,
  OverlayLocalChangeResponse,
  SourcesMode,
  PassivePlan,
  TreeLayoutData,
  askAboutComparison,
  getOverlayEventsUrl,
  getOverlayState,
  getSession,
  listSessions,
  stopChatTurn,
} from "@/lib/api";
import ChatInterfaceModals from "./_ChatInterfaceModals";
import ChatInterfacePane from "./_ChatInterfacePane";
import ChatInterfaceSidebar from "./_ChatInterfaceSidebar";
import ChatInterfaceWorkspace from "./_ChatInterfaceWorkspace";
import { checkForUpdates, registerAutoUpdateOnClose } from "@/lib/settings";
import { DRAG_MIME } from "./MobalyticsPanel";
import {
  type PassiveNodeHighlight,
  buildPassiveNodeLookup,
  computeDistancesFromAllocated,
  getCachedPassiveTreeLayout,
  loadPassiveTreeLayout,
} from "@/lib/passiveTreeLookup";
import { usePassiveRespec } from "@/lib/usePassiveRespec";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import {
  type EnvGroup,
  type UIMessage,
  type WorkspaceTab,
  DEFAULT_CHAT_WIDTH,
  EMPTY_MEMORY,
  MAX_ATTACHED_IMAGES,
  MAX_IMAGE_DATA_URL_CHARS,
  MESSAGE_WINDOW_SIZE,
  MIN_CHAT_WIDTH,
  NO_PASSIVES,
  computeMaxChatWidth,
  isPoeItemText,
  normalizeEnvTitle,
  summarizeMemory,
} from "./_ChatInterfaceHelpers";
import {
  type ChatActionContext,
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

export default function ChatInterface() {
  const { lang, t, ts } = useI18n();
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [activeEnvKey, setActiveEnvKey] = useState("general");
  const [activeEnvTitle, setActiveEnvTitle] = useState("General");
  const [activeTitle, setActiveTitle] = useState("New Build Session");
  const [activeMemory, setActiveMemory] = useState<CharacterMemory>(EMPTY_MEMORY);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [collapsedEnvs, setCollapsedEnvs] = useState<Record<string, boolean>>({});

  // Main Visual Build Workspace State (collapsible in hybrid-workspace: chat-first by default!)
  const [buildStageOpen, setBuildStageOpen] = useState(false);
  const [mobaUrl, setMobaUrl] = useState("");
  const [mobaLoading, setMobaLoading] = useState(false);
  const [mobaError, setMobaError] = useState<string | null>(null);
  const [overlayLaunching, setOverlayLaunching] = useState(false);
  const [overlayStatus, setOverlayStatus] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsAtUsage, setSettingsAtUsage] = useState(false);
  const [updateBadge, setUpdateBadge] = useState<"update" | "restart" | null>(null);

  useEffect(() => {
    return registerAutoUpdateOnClose();
  }, []);

  useEffect(() => {
    let cancelled = false;
    checkForUpdates().then((status) => {
      if (cancelled) return;
      if (status.state === "update_available") setUpdateBadge("update");
      else if (status.state === "restart_pending") setUpdateBadge("restart");
      else setUpdateBadge(null);
    });
    return () => {
      cancelled = true;
    };
  }, [settingsOpen]);
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [showLocalChanges, setShowLocalChanges] = useState(false);
  const [loadedBuild, setLoadedBuild] = useState<MobalyticsBuild | null>(null);
  const [activeVariantIdx, setActiveVariantIdx] = useState(0);
  const [workspaceTab, setWorkspaceTab] = useState<WorkspaceTab>("equipment");
  const [loadedLayout, setLoadedLayout] = useState<{ key: string; data: TreeLayoutData } | null>(null);
  const [hoveredPassive, setHoveredPassive] = useState<PassiveNodeHighlight | null>(null);
  const passiveRespec = usePassiveRespec(activeSessionId);
  const [pinnedPassive, setPinnedPassive] = useState<PassiveNodeHighlight | null>(null);

  // Resizable Right Chat Panel State (clamped so Build Stage never collapses)
  const [chatWidth, setChatWidth] = useState(DEFAULT_CHAT_WIDTH);
  const [isResizing, setIsResizing] = useState(false);

  // Chat State
  const [messages, setMessages] = useState<UIMessage[]>([]);
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW_SIZE);
  const [input, setInput] = useState("");
  const mode: ModelMode = "auto";
  const sourcesMode: SourcesMode = "full";
  const [isStreaming, setIsStreaming] = useState(false);
  const [itemModalOpen, setItemModalOpen] = useState(false);
  const [memoryModalOpen, setMemoryModalOpen] = useState(false);
  const [attachedElements, setAttachedElements] = useState<AttachedBuildElement[]>([]);
  const [attachedImages, setAttachedImages] = useState<string[]>([]);
  const [imageNotice, setImageNotice] = useState<string | null>(null);
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const messagesContainerRef = useRef<HTMLDivElement | null>(null);
  const followChatRef = useRef(true);
  const lastScrollTopRef = useRef(0);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const pendingScrollRestoreRef = useRef<{
    scrollHeight: number;
    scrollTop: number;
  } | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  // Group sessions by Build Environment (Claude Code style)
  const envGroups = useMemo<EnvGroup[]>(() => {
    const map = new Map<string, EnvGroup>();
    for (const s of sessions) {
      const key = s.env_key || "general";
      const title = normalizeEnvTitle(s.env_title);
      if (!map.has(key)) {
        map.set(key, {
          envKey: key,
          envTitle: title,
          isBuildEnv: key !== "general",
          sessions: [],
        });
      }
      const group = map.get(key);
      if (group) group.sessions.push(s);
    }
    return Array.from(map.values());
  }, [sessions]);

  // Auto-clamp chat width when window resizes or sidebar toggles
  useEffect(() => {
    const clampWidth = () => {
      const maxW = computeMaxChatWidth(sidebarOpen);
      setChatWidth((prev) => Math.min(maxW, Math.max(MIN_CHAT_WIDTH, prev)));
    };
    clampWidth();
    window.addEventListener("resize", clampWidth);
    return () => window.removeEventListener("resize", clampWidth);
  }, [sidebarOpen]);

  // Drag-resize handler for right chat panel
  useEffect(() => {
    if (!isResizing) return;
    const onMouseMove = (e: MouseEvent) => {
      const maxW = computeMaxChatWidth(sidebarOpen);
      const nextW = Math.min(maxW, Math.max(MIN_CHAT_WIDTH, window.innerWidth - e.clientX));
      setChatWidth(nextW);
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
  }, [isResizing, sidebarOpen]);

  useEffect(() => {
    (async () => {
      try {
        const list = await listSessions();
        setSessions(list);
        if (list.length > 0) {
          await loadSession(list[0].id);
        }
      } catch (err) {
        console.warn("[ChatInterface] Failed to load initial sessions:", err);
      }
    })();
  }, []);

  // Follow new messages until the user scrolls up. Measuring the distance here would be too late:
  // one long message or a comparison card already moves the bottom far away
  useEffect(() => {
    if (followChatRef.current) bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // A chat opens at its latest message
  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    followChatRef.current = true;
    if (container) container.scrollTop = container.scrollHeight;
  }, [activeSessionId]);

  const visibleMessages = useMemo(
    () => messages.slice(-visibleCount),
    [messages, visibleCount]
  );

  // Before the scroll event: the next piece of a streaming answer must not pull the user back down
  const handleMessagesWheel = (e: ReactWheelEvent<HTMLDivElement>) => {
    if (e.deltaY < 0 && e.currentTarget.scrollTop > 0) followChatRef.current = false;
  };

  const handleMessagesScroll = () => {
    const container = messagesContainerRef.current;
    if (!container) return;
    const { scrollTop, scrollHeight, clientHeight } = container;
    const distanceFromBottom = scrollHeight - scrollTop - clientHeight;
    if (scrollTop < lastScrollTopRef.current && distanceFromBottom > 4) followChatRef.current = false;
    else if (distanceFromBottom < 120) followChatRef.current = true;
    lastScrollTopRef.current = scrollTop;
    if (container.scrollTop < 80 && visibleCount < messages.length) {
      pendingScrollRestoreRef.current = {
        scrollHeight: container.scrollHeight,
        scrollTop: container.scrollTop,
      };
      setVisibleCount((v) => Math.min(v + MESSAGE_WINDOW_SIZE, messages.length));
    }
  };

  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    const prev = pendingScrollRestoreRef.current;
    if (container && prev != null) {
      container.scrollTop = prev.scrollTop + (container.scrollHeight - prev.scrollHeight);
      pendingScrollRestoreRef.current = null;
    }
  }, [visibleCount]);

  useEffect(() => {
    if (!lightboxImage) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setLightboxImage(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxImage]);

  const composerPlaceholder =
    attachedImages.length > 0
      ? t("chat.ph_images")
      : attachedElements.length > 0
      ? t("chat.ph_items")
      : buildStageOpen
      ? t("chat.ph_build")
      : t("chat.ph_default");

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    const fit = () => {
      el.style.height = "auto";
      const needed = el.scrollHeight;
      el.style.height = `${Math.min(200, Math.max(40, needed))}px`;
      el.style.overflowY = needed > 200 ? "auto" : "hidden";
    };
    fit();
    // The text (or the placeholder) wraps differently when the chat panel is resized
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fit();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [input, composerPlaceholder]);

  // The overlay can change the active session's build (Equipped button, undo local changes).
  // Follow it, otherwise the chat would keep sending the build as it was before.
  const activeSessionIdRef = useRef<string | null>(null);
  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) => {
      const ev = { data: rawData };
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "client_log" && msg.payload) {
          setClientLog(msg.payload as ClientLogState);
          return;
        }
        if (msg.type !== "build_updated") return;
        const sid = activeSessionIdRef.current;
        const changed = msg.payload?.session_id ?? msg.session_id;
        if (!sid || changed !== sid) return;
        getSession(sid)
          .then((detail) => {
            if (activeSessionIdRef.current !== sid) return;
            setLoadedBuild(detail.loaded_build || null);
            setActiveMemory(detail.character_memory || EMPTY_MEMORY);
          })
          .catch((err) => {
            console.warn("[ChatInterface] Failed to refresh session after build update:", err);
          });
      } catch (err) {
        console.warn("[ChatInterface] Ignored non-JSON overlay SSE event:", err);
      }
    });
    return () => es.close();
  }, []);

  // Current zone at start; later changes arrive as "client_log" events
  useEffect(() => {
    getOverlayState()
      .then((s) => setClientLog(s.client_log))
      .catch((err) => {
        console.warn("[ChatInterface] Failed to load initial overlay state:", err);
      });
  }, []);

  const loadSession = (sid: string) => loadSessionAction(getActionCtx(), sid);

  const handleNewSessionInEnv = (envKey = "general", envTitle = "General") =>
    createNewSessionInEnvAction(getActionCtx(), envKey, envTitle);

  const handleDeleteSession = (e: React.MouseEvent, sid: string) => {
    e.stopPropagation();
    return deleteSessionAction(getActionCtx(), sid);
  };

  const handleSaveMemory = (newTitle: string, newMemory: CharacterMemory) =>
    saveMemoryAction(getActionCtx(), newTitle, newMemory);

  const handleLaunchOverlay = () => launchOverlayAction(getActionCtx());

  // Discard items equipped from the overlay, the chat or the paste dialog
  const [undoingLocal, setUndoingLocal] = useState(false);
  const handleUndoLocalChanges = () => undoLocalChangesAction(getActionCtx());

  const handleSyncLocalPoB = () => syncLocalPoBAction(getActionCtx());

  const handleLoadMobalytics = async (e?: React.FormEvent) => {
    e?.preventDefault();
    await importBuild(mobaUrl);
  };

  const importBuild = (source: string) => importBuildAction(getActionCtx(), source);

  const attachElement = (el: AttachedBuildElement) => {
    setAttachedElements((prev) => {
      if (prev.some((x) => x.kind === el.kind && x.name === el.name)) return prev;
      return [...prev, el];
    });
    textareaRef.current?.focus();
  };

  const attachImageFiles = (files: File[]) => {
    const validFiles = files.filter((f) => f.type.startsWith("image/"));
    if (validFiles.length === 0) return;

    setImageNotice(null);
    const availableSlots = Math.max(0, MAX_ATTACHED_IMAGES - attachedImages.length);
    if (availableSlots === 0) {
      setImageNotice(t("chat.img_max", { max: MAX_ATTACHED_IMAGES }));
      return;
    }
    if (validFiles.length > availableSlots) {
      setImageNotice(t("chat.img_some", { n: availableSlots, max: MAX_ATTACHED_IMAGES }));
    }

    validFiles.slice(0, availableSlots).forEach((file) => {
      const reader = new FileReader();
      reader.onload = () => {
        const dataUrl = String(reader.result || "");
        if (!dataUrl || !dataUrl.startsWith("data:image/")) return;
        if (dataUrl.length > MAX_IMAGE_DATA_URL_CHARS) {
          setImageNotice(t("chat.img_large"));
          return;
        }
        setAttachedImages((prev) =>
          prev.length < MAX_ATTACHED_IMAGES ? [...prev, dataUrl] : prev
        );
      };
      reader.readAsDataURL(file);
    });
    textareaRef.current?.focus();
  };

  const handleDragOver = (e: React.DragEvent) => {
    if (
      e.dataTransfer.types.includes(DRAG_MIME) ||
      e.dataTransfer.types.includes("Files")
    ) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      if (!isDragOver) setIsDragOver(true);
    }
  };

  const handleDragLeave = () => {
    if (isDragOver) setIsDragOver(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    const raw = e.dataTransfer.getData(DRAG_MIME);
    if (raw) {
      try {
        const el = JSON.parse(raw) as AttachedBuildElement;
        attachElement(el);
      } catch (err) {
        console.warn("[ChatInterface] Ignored malformed drag payload:", err);
      }
      return;
    }
    const droppedImages = Array.from(e.dataTransfer.files || []).filter((f) =>
      f.type.startsWith("image/")
    );
    if (droppedImages.length > 0) {
      attachImageFiles(droppedImages);
    }
  };

  // Leaving a chat only drops its stream: the server finishes the answer and saves it
  const detachStream = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
    setMessages((prev) =>
      prev.map((m) => (m.isStreaming ? { ...m, isStreaming: false } : m))
    );
  };

  const handleStop = () => {
    if (turnIdRef.current) void stopChatTurn(turnIdRef.current);
    detachStream();
  };

  // ``onlyElement``: a one-click question about one thing; the draft and its attachments are kept
  const sendMessage = (textOverride?: string, onlyElement?: AttachedBuildElement) =>
    sendMessageAction(getActionCtx(), textOverride, onlyElement);

  const handleItemEquipped = (res: OverlayLocalChangeResponse) => {
    if (activeSessionIdRef.current === res.session_id) setLoadedBuild(res.loaded_build);
  };

  const handleAskAboutItem = (comparison: OverlayComparisonResult) => {
    const { prompt, element } = askAboutComparison(comparison);
    sendMessage(prompt, element);
  };

  // Put the start of a question before whatever is already typed
  const prefillInput = (text: string) => {
    setInput((prev) => (prev.startsWith(text) ? prev : text + prev));
    textareaRef.current?.focus();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  };

  const attachPastedItemText = (rawItemText: string) =>
    attachPastedItemTextAction(getActionCtx(), rawItemText);

  const handleTextareaPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items;
    const imageFiles = items
      ? Array.from(items)
          .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
          .map((it) => it.getAsFile())
          .filter((f): f is File => Boolean(f))
      : [];

    if (imageFiles.length > 0) {
      e.preventDefault();
      attachImageFiles(imageFiles);
      return;
    }

    const pasted = e.clipboardData?.getData("text/plain") || "";
    if (isPoeItemText(pasted)) {
      e.preventDefault();
      attachPastedItemText(pasted);
    }
  };

  const handleInsertItem = (rawItemText: string) => {
    if (isPoeItemText(rawItemText)) {
      attachPastedItemText(rawItemText);
      return;
    }
    setInput((prev) => (prev.trim() ? `${prev.trim()}\n\n${rawItemText}` : rawItemText));
  };

  const zoneChip = clientLog?.zone ? (
    <span
      className="inline-flex min-w-0 items-center gap-1 rounded border border-[#321e20] bg-[#190e10] px-2 py-1 text-[11px] text-[#d6c9bf]"
      title={
        t("zone.tip") +
        (clientLog.character_name ? `\n${t("common.character")}: ${clientLog.character_name}` : "")
      }
    >
      <MapPin className="h-3 w-3 shrink-0 text-[#dfba78]" />
      <span className="max-w-[160px] truncate">{clientLog.zone}</span>
      {clientLog.area_level ? <span className="text-[#dfba78]">L{clientLog.area_level}</span> : null}
      {clientLog.character_level ? (
        <span className="shrink-0 text-[#9c8985]">· Lv {clientLog.character_level}</span>
      ) : null}
    </span>
  ) : null;

  const treeClass = loadedBuild?.class_name || activeMemory.class_name || "";
  const treeAscendancy = loadedBuild?.ascendancy || activeMemory.ascendancy || "";
  const shownKeystones =
    (loadedBuild?.variants?.[activeVariantIdx] || loadedBuild?.variants?.[0])?.passives?.keystones ?? [];
  const pastedElements = [...attachedElements, ...visibleMessages.flatMap((m) => m.attachedElements ?? [])];
  const { locName, locStat } = useLocalizedGameTexts(
    [
      "Ranger",
      "Arcane Archery",
      ...[activeMemory, ...sessions.map((s) => s.character_memory)].map(
        (m) => m?.ascendancy || m?.class_name || ""
      ),
      ...shownKeystones.map((k) => k.name),
      loadedBuild?.main_skill ?? "",
      loadedBuild?.auto_main_skill?.selected ?? "",
      ...(loadedBuild?.local_changes ?? []).flatMap((c) => [c.item, c.replaced ?? ""]),
      ...pastedElements.flatMap((el) => [el.name, ...el.subtitle.split(" • ")]),
    ],
    [
      ...shownKeystones.flatMap((k) => k.stats ?? []),
      ...pastedElements.flatMap((el) => (el.data?.parsed as ParsedPoEItem | undefined)?.mods ?? []),
    ]
  );
  // "Rare • Warmonger Bow": the rarity is a UI word, the base type a game name
  const shownSubtitle = (subtitle: string) =>
    subtitle.split(" • ").map((part) => locName(ts(part))).join(" • ");
  const memSummary = summarizeMemory(activeMemory, t, locName);
  const activeVariant =
    loadedBuild?.variants?.[activeVariantIdx] || loadedBuild?.variants?.[0] || null;
  const isWideChat = chatWidth >= Math.min(540, computeMaxChatWidth(sidebarOpen) - 20);

  const treeKey = `${treeClass}:${treeAscendancy}:${lang}`;
  useEffect(() => {
    const cached = getCachedPassiveTreeLayout(treeClass, treeAscendancy, lang);
    if (cached) {
      setLoadedLayout({ key: treeKey, data: cached });
      return;
    }
    let cancelled = false;
    loadPassiveTreeLayout(treeClass, treeAscendancy, lang)
      .then((data) => {
        if (!cancelled) setLoadedLayout({ key: treeKey, data });
      })
      .catch((err) => {
        console.warn("[ChatInterface] Failed to preload passive tree layout:", err);
      });
    return () => {
      cancelled = true;
    };
  }, [treeClass, treeAscendancy, lang, treeKey]);
  // Never the tree of the class or language shown before
  const treeLayout = loadedLayout?.key === treeKey ? loadedLayout.data : null;

  const passiveLookup = useMemo(
    () => (treeLayout ? buildPassiveNodeLookup(treeLayout) : null),
    [treeLayout]
  );

  const selectedPassiveIds = activeVariant?.passives?.selected_ids ?? NO_PASSIVES;
  const allocatedNodeIdSet = useMemo(
    () => new Set(selectedPassiveIds),
    [selectedPassiveIds]
  );

  const allocatedDistances = useMemo(
    () =>
      passiveLookup && allocatedNodeIdSet.size > 0
        ? computeDistancesFromAllocated(passiveLookup.adj, allocatedNodeIdSet)
        : undefined,
    [passiveLookup, allocatedNodeIdSet]
  );

  const handleHoverPassiveNode = useCallback((hl: PassiveNodeHighlight | null) => {
    setHoveredPassive(hl);
  }, []);

  const handleClickPassiveNode = useCallback((hl: PassiveNodeHighlight) => {
    setPinnedPassive((prev) =>
      prev?.node.id === hl.node.id ? null : { ...hl, pinned: true }
    );
    setHoveredPassive(null);
    setBuildStageOpen(true);
    setWorkspaceTab("tree");
  }, []);

  const handleClearPassiveHighlight = useCallback(() => {
    setPinnedPassive(null);
    setHoveredPassive(null);
  }, []);

  // A highlight belongs to the chat and the build it was made for
  useEffect(() => {
    handleClearPassiveHighlight();
  }, [activeSessionId, treeKey, activeVariantIdx, handleClearPassiveHighlight]);

  // Esc closes one thing at a time, what lies on top first: the picture, the pinned link, the respec result
  const { plan: passivePlan, dismiss: dismissPassivePlan, show: showPassivePlan } = passiveRespec;
  const planCanBeClosed = Boolean(passivePlan) && buildStageOpen && workspaceTab === "tree";
  useEffect(() => {
    if (lightboxImage || (!pinnedPassive && !planCanBeClosed)) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (pinnedPassive) handleClearPassiveHighlight();
      else if (!(e.target as Element | null)?.closest?.("input, textarea, select")) dismissPassivePlan();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightboxImage, pinnedPassive, planCanBeClosed, handleClearPassiveHighlight, dismissPassivePlan]);

  // A hidden build panel stays hidden: the plan is on the tree when it is opened
  const markPlanOnTree = useCallback(
    (plan: PassivePlan) => {
      handleClearPassiveHighlight();
      showPassivePlan(plan);
      setWorkspaceTab("tree");
    },
    [handleClearPassiveHighlight, showPassivePlan]
  );
  const showPlanOnTree = useCallback(
    (plan: PassivePlan) => {
      markPlanOnTree(plan);
      setBuildStageOpen(true);
    },
    [markPlanOnTree]
  );

  const loadedBuildId = /([0-9a-f]{40})\.xml$/.exec(loadedBuild?.pob_xml_path ?? "")?.[1];
  const restoredPlanSessionRef = useRef<string | null>(null);
  // Opening a chat puts its latest plan back on the tree, as long as it is for the loaded build
  useEffect(() => {
    if (!activeSessionId) {
      restoredPlanSessionRef.current = null;
      return;
    }
    if (restoredPlanSessionRef.current === activeSessionId) return;
    restoredPlanSessionRef.current = activeSessionId;
    const last = messages.findLast((m) => m.passivePlan)?.passivePlan;
    if (last?.build_id && last.build_id === loadedBuildId) showPassivePlan(last);
  }, [activeSessionId, messages, loadedBuildId, showPassivePlan]);
  const planIsStale = Boolean(passivePlan?.build_id) && passivePlan?.build_id !== loadedBuildId;

  const activePassiveHighlight = hoveredPassive ?? pinnedPassive;

  function getActionCtx(): ChatActionContext {
    return {
      sessions,
      activeSessionId,
      activeEnvKey,
      activeEnvTitle,
      loadedBuild,
      activeVariantIdx,
      messages,
      input,
      mode,
      sourcesMode,
      isStreaming,
      mobaLoading,
      undoingLocal,
      attachedElements,
      attachedImages,
      abortRef,
      turnIdRef,
      followChatRef,
      activeSessionIdRef,
      textareaRef,
      setSessions,
      setActiveSessionId,
      setActiveEnvKey,
      setActiveEnvTitle,
      setActiveTitle,
      setActiveMemory,
      setLoadedBuild,
      setBuildStageOpen,
      setMobaUrl,
      setMobaLoading,
      setMobaError,
      setOverlayLaunching,
      setOverlayStatus,
      setUndoingLocal,
      setActiveVariantIdx,
      setWorkspaceTab,
      setAttachedElements,
      setAttachedImages,
      setImageNotice,
      setMessages,
      setVisibleCount,
      setInput,
      setIsStreaming,
      detachStream,
      markPlanOnTree,
      shownSubtitle,
      t,
    };
  }

  const handleToggleEnv = (envKey: string) =>
    setCollapsedEnvs((prev) => ({
      ...prev,
      [envKey]: !prev[envKey],
    }));

  return (
    <div className="vaal-bg flex h-screen overflow-hidden">
      {/* Left Environments & Sessions Sidebar */}
      {sidebarOpen && (
        <ChatInterfaceSidebar
          envGroups={envGroups}
          collapsedEnvs={collapsedEnvs}
          activeEnvKey={activeEnvKey}
          activeSessionId={activeSessionId}
          onToggleEnv={handleToggleEnv}
          onNewSession={handleNewSessionInEnv}
          onLoadSession={loadSession}
          onDeleteSession={handleDeleteSession}
          locName={locName}
          t={t}
        />
      )}

      {/* Main Visual Build Workspace (collapsible, chat-first by default) */}
      {buildStageOpen && (
        <ChatInterfaceWorkspace
          mobaUrl={mobaUrl}
          mobaLoading={mobaLoading}
          mobaError={mobaError}
          overlayLaunching={overlayLaunching}
          overlayStatus={overlayStatus}
          memSummary={memSummary}
          updateBadge={updateBadge}
          workspaceTab={workspaceTab}
          activeSessionId={activeSessionId}
          activeVariant={activeVariant}
          activeVariantIdx={activeVariantIdx}
          loadedBuild={loadedBuild}
          showLocalChanges={showLocalChanges}
          undoingLocal={undoingLocal}
          zoneChip={zoneChip}
          passiveRespec={passiveRespec}
          planIsStale={planIsStale}
          treeKey={treeKey}
          treeClass={treeClass}
          treeAscendancy={treeAscendancy}
          selectedPassiveIds={selectedPassiveIds}
          treeLayout={treeLayout}
          activePassiveHighlight={activePassiveHighlight}
          passivePlan={passivePlan}
          onToggleSidebar={() => setSidebarOpen((v) => !v)}
          onMobaUrlChange={setMobaUrl}
          onLoadMobalytics={handleLoadMobalytics}
          onSyncLocalPoB={handleSyncLocalPoB}
          onLaunchOverlay={handleLaunchOverlay}
          onOpenMemory={() => setMemoryModalOpen(true)}
          onOpenSettings={() => setSettingsOpen(true)}
          onHideBuildStage={() => setBuildStageOpen(false)}
          onSelectTab={setWorkspaceTab}
          onSelectVariant={setActiveVariantIdx}
          onSelectElement={attachElement}
          onClearPassiveHighlight={handleClearPassiveHighlight}
          onToggleLocalChanges={() => setShowLocalChanges((v) => !v)}
          onUndoLocalChanges={handleUndoLocalChanges}
          locName={locName}
          locStat={locStat}
          t={t}
          ts={ts}
        />
      )}

      {/* SOLDAN SÜRÜKLENEBİLİR GENİŞLİK AYAR ÇUBUĞU (Sadece Build Paneli Açıkken) */}
      {buildStageOpen && (
        <div
          onMouseDown={() => setIsResizing(true)}
          className={`group relative z-20 w-1.5 shrink-0 cursor-col-resize transition ${
            isResizing ? "bg-[#e2b66d]" : "bg-[#241113] hover:bg-[#8f2929]"
          }`}
          title={t("nav.resize_tip")}
        >
          <div className="pointer-events-none absolute left-1/2 top-1/2 h-12 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#6e3a3e] group-hover:bg-[#e2b66d]" />
        </div>
      )}

      <ChatInterfacePane
        buildStageOpen={buildStageOpen}
        chatWidth={chatWidth}
        isWideChat={isWideChat}
        isDragOver={isDragOver}
        activeEnvKey={activeEnvKey}
        activeEnvTitle={activeEnvTitle}
        zoneChip={zoneChip}
        mobaUrl={mobaUrl}
        mobaLoading={mobaLoading}
        mobaError={mobaError}
        overlayLaunching={overlayLaunching}
        overlayStatus={overlayStatus}
        loadedBuild={loadedBuild}
        memSummary={memSummary}
        updateBadge={updateBadge}
        messagesContainerRef={messagesContainerRef}
        bottomRef={bottomRef}
        totalMessages={messages.length}
        visibleCount={visibleCount}
        visibleMessages={visibleMessages}
        isStreaming={isStreaming}
        passiveLookup={passiveLookup}
        allocatedNodeIdSet={allocatedNodeIdSet}
        allocatedDistances={allocatedDistances}
        pinnedPassive={pinnedPassive}
        isTreeTabOpen={buildStageOpen && workspaceTab === "tree"}
        composer={{
          buildStageOpen,
          loadedBuild,
          undoingLocal,
          isStreaming,
          settingsOpen,
          isDragOver,
          attachedElements,
          attachedImages,
          imageNotice,
          input,
          composerPlaceholder,
          imageInputRef,
          textareaRef,
          onOpenItemModal: () => setItemModalOpen(true),
          onUndoLocalChanges: handleUndoLocalChanges,
          onPrefillInput: prefillInput,
          onOpenUsageSettings: () => {
            setSettingsAtUsage(true);
            setSettingsOpen(true);
          },
          onRemovePastedElement: (cardId) =>
            setAttachedElements((prev) => prev.filter((x) => x.data?.card_id !== cardId)),
          onRemoveBuildElement: (kind, name) =>
            setAttachedElements((prev) =>
              prev.filter((x) => !(x.kind === kind && x.name === name))
            ),
          onOpenLightbox: setLightboxImage,
          onRemoveImage: (idx) => {
            setAttachedImages((prev) => prev.filter((_, i) => i !== idx));
            setImageNotice(null);
          },
          onDismissImageNotice: () => setImageNotice(null),
          onAttachImageFiles: attachImageFiles,
          onInputChange: setInput,
          onKeyDown: handleKeyDown,
          onPaste: handleTextareaPaste,
          onStop: handleStop,
          onSend: () => sendMessage(),
          shownSubtitle,
          locName,
          locStat,
          t,
        }}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        onToggleSidebar={() => setSidebarOpen((v) => !v)}
        onMobaUrlChange={setMobaUrl}
        onLoadMobalytics={handleLoadMobalytics}
        onSyncLocalPoB={handleSyncLocalPoB}
        onLaunchOverlay={handleLaunchOverlay}
        onOpenBuildStage={() => setBuildStageOpen(true)}
        onOpenTreeTab={() => {
          setWorkspaceTab("tree");
          setBuildStageOpen(true);
        }}
        onOpenMemory={() => setMemoryModalOpen(true)}
        onOpenSettings={() => setSettingsOpen(true)}
        onToggleChatWidth={() =>
          setChatWidth(isWideChat ? DEFAULT_CHAT_WIDTH : computeMaxChatWidth(sidebarOpen))
        }
        onMessagesScroll={handleMessagesScroll}
        onMessagesWheel={handleMessagesWheel}
        onOpenItemModal={() => setItemModalOpen(true)}
        onSendMessage={sendMessage}
        onOpenLightbox={setLightboxImage}
        onItemEquipped={handleItemEquipped}
        onAskAboutItem={handleAskAboutItem}
        onHoverPassiveNode={handleHoverPassiveNode}
        onClickPassiveNode={handleClickPassiveNode}
        onShowPlanOnTree={showPlanOnTree}
        onNewSessionInEnv={handleNewSessionInEnv}
        shownSubtitle={shownSubtitle}
        locName={locName}
        locStat={locStat}
        t={t}
        ts={ts}
      />

      <ChatInterfaceModals
        itemModalOpen={itemModalOpen}
        onCloseItemModal={() => setItemModalOpen(false)}
        onInsertItem={handleInsertItem}
        buildSessionId={loadedBuild ? activeSessionId : null}
        onEquipped={handleItemEquipped}
        onAskAI={handleAskAboutItem}
        askAIDisabled={isStreaming}
        settingsOpen={settingsOpen}
        settingsAtUsage={settingsAtUsage}
        onCloseSettings={() => {
          setSettingsOpen(false);
          setSettingsAtUsage(false);
        }}
        memoryModalOpen={memoryModalOpen}
        activeSessionId={activeSessionId}
        activeTitle={activeTitle}
        activeMemory={activeMemory}
        onCloseMemory={() => setMemoryModalOpen(false)}
        onSaveMemory={handleSaveMemory}
        lightboxImage={lightboxImage}
        onCloseLightbox={() => setLightboxImage(null)}
        t={t}
      />
    </div>
  );
}
