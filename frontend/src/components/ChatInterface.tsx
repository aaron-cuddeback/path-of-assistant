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
import {
  BookOpen,
  BookmarkCheck,
  ClipboardPaste,
  ExternalLink,
  Heart,
  ImagePlus,
  Layers,
  Link2,
  Loader2,
  Maximize2,
  MapPin,
  Minimize2,
  Network,
  PanelLeft,
  Plus,
  RefreshCw,
  Send,
  Settings,
  Shield,
  Sparkles,
  Square,
  Swords,
  X,
} from "lucide-react";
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
  openTradeLink,
} from "@/lib/api";
import BuildMemoryModal from "./BuildMemoryModal";
import ChatInterfaceSidebar from "./_ChatInterfaceSidebar";
import ChatInterfaceWorkspace from "./_ChatInterfaceWorkspace";
import ChatItemComparison from "./ChatItemComparison";
import CliQuotaAlert from "./CliQuotaAlert";
import ChatToolbar from "./ChatToolbar";
import ItemPasteModal from "./ItemPasteModal";
import SettingsModal from "./SettingsModal";
import { SUPPORT_URL, checkForUpdates, registerAutoUpdateOnClose } from "@/lib/settings";
import MarkdownRenderer from "./MarkdownRenderer";
import { DRAG_MIME } from "./MobalyticsPanel";
import { PassivePlanSummary } from "./PassiveRespecPanel";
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
  domainBadgeClass,
  formatPastedItemStatBadge,
  isPoeItemText,
  normalizeEnvTitle,
  rarityTheme,
  shownTitle,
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
      } catch {
        // Backend açılış aşamasında olabilir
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
          .catch(() => {});
      } catch {
        // not JSON (keep-alive comment): ignore
      }
    });
    return () => es.close();
  }, []);

  // Current zone at start; later changes arrive as "client_log" events
  useEffect(() => {
    getOverlayState()
      .then((s) => setClientLog(s.client_log))
      .catch(() => {});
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
      } catch {
        // Ignore malformed drag payload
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
      .catch(() => {
        // Non-fatal: PassiveTreeCanvas retries if the user opens the tree tab.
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

      {/* SOHBET PANELİ (Build kapalıyken TAM GENİŞLİKTE önde, açıkken sağda sürüklenebilir!) */}
      <aside
        style={buildStageOpen ? { width: `${chatWidth}px` } : undefined}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`flex flex-col bg-[#090607]/95 transition-colors ${
          buildStageOpen ? "shrink-0" : "min-w-0 flex-1"
        } ${isDragOver ? "ring-2 ring-inset ring-[#e2b66d] bg-[#140a0c]" : ""}`}
      >
        {/* Chat Header */}
        <div className="border-b border-[#2a1618] px-4 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              {!buildStageOpen && (
                <>
                  <button
                    onClick={() => setSidebarOpen((v) => !v)}
                    className="rounded border border-[#3a1e20] bg-[#130a0b] p-1.5 text-[#d1c5be] transition hover:border-[#7a2a2e]"
                    title={t("nav.toggle_sidebar")}
                  >
                    <PanelLeft className="h-4 w-4" />
                  </button>
                  <img
                    src="/logo.png"
                    alt="Path of Assistant"
                    className="h-7 w-7 rounded-sm border border-[#7a5828]/80 object-cover"
                  />
                </>
              )}
              <span className="font-display text-sm font-semibold tracking-wide text-[#f3e9dc]">
                {buildStageOpen ? t("nav.assistant") : "Path of Assistant"}
              </span>
              <span className="truncate rounded border border-[#2c1719] bg-[#140b0c] px-2 py-0.5 text-[11px] text-[#9c8985]">
                {shownTitle(activeEnvTitle, t)}
              </span>
              {!buildStageOpen && zoneChip}
            </div>

            {/* Inline Build Import Bar when visual stage is hidden */}
            {!buildStageOpen && (
              <form
                onSubmit={handleLoadMobalytics}
                className="flex min-w-[220px] max-w-md flex-1 items-center gap-1.5"
              >
                <div className="relative flex-1">
                  <Link2 className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#806866]" />
                  <input
                    value={mobaUrl}
                    onChange={(e) => setMobaUrl(e.target.value)}
                    placeholder={t("nav.import_placeholder")}
                    className="w-full rounded border border-[#3a1e20] bg-[#0e0809] py-1.5 pl-8 pr-2.5 text-xs text-[#f3e9dc] placeholder:text-[#6e5a57] focus:border-[#9a2c2c] focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={mobaLoading || !mobaUrl.trim()}
                  className="inline-flex shrink-0 items-center gap-1 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-2.5 py-1.5 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-40"
                >
                  {mobaLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : t("nav.import_build")}
                </button>
              </form>
            )}

            <div className="flex shrink-0 items-center gap-1.5">
              {!buildStageOpen && (
                <>
                  <button
                    onClick={handleSyncLocalPoB}
                    disabled={mobaLoading}
                    className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
                    title={t("nav.sync_tip")}
                  >
                    <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${mobaLoading ? "animate-spin" : ""}`} />
                    <span className="hidden sm:inline">{t("nav.sync_pob")}</span>
                  </button>
                  <button
                    onClick={handleLaunchOverlay}
                    disabled={overlayLaunching}
                    className="inline-flex items-center gap-1 rounded border border-[#6e3a2b] bg-[#1f1011] px-2.5 py-1 text-xs font-medium text-[#f6d99a] transition hover:border-[#dfba78] disabled:opacity-50"
                    title={t("nav.overlay_tip")}
                  >
                    {overlayLaunching ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-[#dfba78]" />
                    ) : (
                      <Layers className="h-3.5 w-3.5 text-[#dfba78]" />
                    )}
                    <span className="hidden sm:inline">{overlayStatus || t("nav.overlay")}</span>
                  </button>
                  <button
                    onClick={() => setBuildStageOpen(true)}
                    className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78]"
                    title={t("nav.build_panel_tip")}
                  >
                    <Swords className="h-3.5 w-3.5 text-[#dfba78]" />
                    <span className="hidden sm:inline">
                      {t(loadedBuild ? "nav.show_build" : "nav.build_panel")}
                    </span>
                  </button>
                  <button
                    onClick={() => setMemoryModalOpen(true)}
                    className="inline-flex items-center gap-1 rounded border border-[#5c4527]/70 bg-[#18110a] px-2 py-1 text-xs font-medium text-[#dfba78] transition hover:border-[#c89b54]"
                    title={memSummary ? t("memory.tip", { text: memSummary }) : t("nav.build_memory")}
                  >
                    <BookmarkCheck className="h-3.5 w-3.5" />
                    <span className="hidden lg:inline">
                      {t("nav.memory")}{memSummary ? `: ${memSummary}` : ""}
                    </span>
                  </button>
                  <a
                    href={SUPPORT_URL}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-3 py-1 text-xs font-semibold text-[#f2d291] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
                    title={t("common.support_app")}
                  >
                    <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
                    <span>{t("common.support")}</span>
                  </a>
                  <button
                    onClick={() => setSettingsOpen(true)}
                    className="relative inline-flex items-center gap-1 rounded border border-[#3a1e20] bg-[#130a0b] px-2 py-1 text-xs text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#f3e9dc]"
                    title={
                      updateBadge === "update"
                        ? t("nav.update_available_tip")
                        : updateBadge === "restart"
                        ? t("nav.update_restart_tip")
                        : t("nav.settings_tip")
                    }
                    aria-label={t("nav.settings")}
                  >
                    <Settings className="h-3.5 w-3.5" />
                    {updateBadge && (
                      <span className="h-2 w-2 rounded-full bg-[#e8c682] shadow-[0_0_8px_#e8c682]" />
                    )}
                  </button>
                </>
              )}

              {buildStageOpen && (
                <button
                  onClick={() =>
                    setChatWidth(isWideChat ? DEFAULT_CHAT_WIDTH : computeMaxChatWidth(sidebarOpen))
                  }
                  className="rounded border border-[#3a1e20] bg-[#130a0b] p-1 text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#dfba78]"
                  title={t(isWideChat ? "nav.chat_collapse" : "nav.chat_expand")}
                >
                  {isWideChat ? (
                    <Minimize2 className="h-3.5 w-3.5" />
                  ) : (
                    <Maximize2 className="h-3.5 w-3.5" />
                  )}
                </button>
              )}
            </div>
          </div>

          {!buildStageOpen && mobaError && (
            <div className="mt-2 rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1.5 text-xs text-[#f2a7a7]">
              {mobaError}
            </div>
          )}
        </div>

        {/* Message List */}
        <div
          ref={messagesContainerRef}
          onScroll={handleMessagesScroll}
          onWheel={handleMessagesWheel}
          className="flex-1 overflow-y-auto px-4 py-4"
        >
          <div className={`${buildStageOpen ? "" : "mx-auto max-w-3xl"} space-y-5`}>
            {visibleCount < messages.length && (
              <div className="pb-2 text-center text-xs text-[#766b63]">
                {t("chat.loading_older")}
              </div>
            )}
            {messages.length === 0 ? (
              <div className="flex flex-col items-center justify-center px-4 py-14 text-center">
                <img
                  src="/logo.png"
                  alt="Path of Assistant"
                  className="mb-4 h-14 w-14 rounded-md border border-[#7a5828]/80 object-cover shadow-[0_0_30px_rgba(223,186,120,0.2)]"
                />
                <h2 className="font-display text-2xl font-semibold tracking-wide text-[#f6ead9]">
                  Path of Assistant
                </h2>
                <p className="mt-2.5 max-w-md text-sm leading-relaxed text-[#a89892]">
                  {t("chat.welcome")}
                </p>

                <div className="mt-7 flex flex-wrap items-center justify-center gap-2.5">
                  {!loadedBuild && (
                    <button
                      type="button"
                      onClick={handleSyncLocalPoB}
                      disabled={mobaLoading}
                      className="inline-flex items-center gap-2 rounded-md border border-[#7a5828] bg-[#21140b] px-4 py-2 text-xs font-semibold text-[#f3dca4] transition hover:border-[#dfba78] hover:bg-[#2a1a0e] disabled:opacity-50"
                    >
                      <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${mobaLoading ? "animate-spin" : ""}`} />
                      {t("nav.sync_pob")}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setItemModalOpen(true)}
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <ClipboardPaste className="h-3.5 w-3.5 text-[#dfba78]" />
                    {t("chat.paste_item")}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setWorkspaceTab("tree");
                      setBuildStageOpen(true);
                    }}
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <Network className="h-3.5 w-3.5 text-[#dfba78]" />
                    {t("chat.open_tree")}
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      sendMessage(
                        t("chat.sample_path_q", { cls: locName("Ranger"), node: locName("Arcane Archery") })
                      )
                    }
                    className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                  >
                    <Sparkles className="h-3.5 w-3.5 text-[#dfba78]" />
                    {t("chat.sample_path", { cls: locName("Ranger"), node: locName("Arcane Archery") })}
                  </button>
                  {loadedBuild &&
                    [
                      t("chat.q_upgrade"),
                      t("chat.q_resist"),
                      t("chat.q_support"),
                    ].map((q) => (
                      <button
                        key={q}
                        type="button"
                        onClick={() => sendMessage(q)}
                        className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-left text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
                      >
                        <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
                        {q}
                      </button>
                    ))}
                </div>
              </div>
            ) : (
              visibleMessages.map((msg) => (
                <div
                  key={msg.id}
                  className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
                >
                  {msg.role === "user" ? (
                    <div className="max-w-[90%] space-y-2 rounded-lg border border-[#4a1f22] bg-[#160c0d] px-3.5 py-2.5 text-sm leading-relaxed text-[#efe5dc]">
                      {msg.images && msg.images.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {msg.images.map((dataUrl, idx) => (
                            <button
                              key={idx}
                              type="button"
                              onClick={() => setLightboxImage(dataUrl)}
                              className="group relative overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
                              title={t("chat.img_enlarge")}
                            >
                              <img
                                src={dataUrl}
                                alt={t("chat.img_alt", { n: idx + 1 })}
                                className="h-20 w-20 object-cover transition group-hover:scale-105"
                              />
                            </button>
                          ))}
                        </div>
                      )}
                      {msg.attachedElements && msg.attachedElements.some((el) => el.data?.source === "pasted_item") && (
                        <div className="flex flex-wrap gap-1.5">
                          {msg.attachedElements
                            .filter((el) => el.data?.source === "pasted_item")
                            .map((el, idx) => {
                              const parsed = el.data?.parsed as ParsedPoEItem | undefined;
                              const theme = rarityTheme(parsed?.rarity);
                              const statBadge = formatPastedItemStatBadge(parsed);
                              return (
                                <div
                                  key={String(el.data?.card_id || `${el.name}-${idx}`)}
                                  title={(parsed?.mods || []).map(locStat).join("\n") || shownSubtitle(el.subtitle)}
                                  className={`flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs ${theme.border} ${theme.bg}`}
                                >
                                  {parsed?.dps ? (
                                    <Swords className={`h-3.5 w-3.5 shrink-0 ${theme.title}`} />
                                  ) : (
                                    <Shield className={`h-3.5 w-3.5 shrink-0 ${theme.title}`} />
                                  )}
                                  <div className="min-w-0">
                                    <div className={`max-w-[180px] truncate font-semibold leading-tight ${theme.title}`}>
                                      {locName(el.name)}
                                    </div>
                                    <div className="flex items-center gap-1.5 text-[10px] text-[#9e8c88]">
                                      <span className="max-w-[130px] truncate">{shownSubtitle(el.subtitle)}</span>
                                      {statBadge && (
                                        <span className={`rounded border px-1 py-0.2 font-mono text-[10px] ${theme.badge}`}>
                                          {statBadge}
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              );
                            })}
                        </div>
                      )}
                      <div className="whitespace-pre-wrap">{msg.content}</div>
                    </div>
                  ) : (
                    <div className="w-full border-l-2 border-[#9e2b2b] pl-3.5">
                      {msg.statuses && msg.statuses.length > 0 && (
                        <div className="mb-2.5 space-y-1">
                          {msg.statuses.map((st, idx) => {
                            const statuses = msg.statuses;
                            const isLatest = Boolean(msg.isStreaming && statuses && idx === statuses.length - 1);
                            return (
                              <div
                                key={`${st}-${idx}`}
                                className="flex items-center gap-1.5 text-xs text-[#9e8688]"
                              >
                                {isLatest ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
                                ) : (
                                  <BookOpen className="h-3.5 w-3.5 text-[#c89b54]" />
                                )}
                                <span className="truncate">{ts(st)}</span>
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {msg.comparisons?.map((card, idx) => (
                        <ChatItemComparison
                          key={idx}
                          card={card}
                          onEquipped={handleItemEquipped}
                          onAskAI={handleAskAboutItem}
                          askAIDisabled={isStreaming}
                        />
                      ))}

                      {msg.content ? (
                        <MarkdownRenderer
                          content={msg.content}
                          passiveLookup={passiveLookup}
                          allocatedNodeIds={allocatedNodeIdSet}
                          allocatedDistances={allocatedDistances}
                          passivePlan={msg.passivePlan}
                          pinnedPassiveNodeId={pinnedPassive?.node.id ?? null}
                          isTreeTabOpen={buildStageOpen && workspaceTab === "tree"}
                          onHoverPassiveNode={handleHoverPassiveNode}
                          onClickPassiveNode={handleClickPassiveNode}
                        />
                      ) : msg.isStreaming ? (
                        <div className="flex items-center gap-2 text-xs text-[#9e8c88]">
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
                          <span>{t("chat.analyzing")}</span>
                        </div>
                      ) : null}

                      {msg.passivePlan && (
                        <PassivePlanSummary plan={msg.passivePlan} onShow={showPlanOnTree} />
                      )}

                      {msg.error && (
                        <div className="mt-2.5 space-y-2 rounded-md border border-[#8f2929]/70 bg-[#220c0e] px-3.5 py-3 text-xs text-[#f3d4d4]">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="space-y-1">
                              <div className="font-semibold text-[#f8c8c8]">
                                {t("chat.error_title")}
                              </div>
                              <p className="text-[11.5px] leading-relaxed text-[#d9b2b2]">
                                {t("chat.error_body")}
                              </p>
                            </div>
                            <button
                              type="button"
                              onClick={() =>
                                handleNewSessionInEnv(activeEnvKey, activeEnvTitle)
                              }
                              className="inline-flex shrink-0 items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-3 py-1.5 text-[11.5px] font-semibold text-white transition hover:brightness-110"
                            >
                              <Plus className="h-3.5 w-3.5" />
                              {t("chat.start_new")}
                            </button>
                          </div>
                          <div className="border-t border-[#4f1d21] pt-1.5 font-mono text-[10.5px] text-[#c78f8f]">
                            {ts(msg.error)}
                          </div>
                        </div>
                      )}

                      {msg.sources && msg.sources.length > 0 && (
                        <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[#261315] pt-2.5">
                          {msg.sources.map((src) => (
                            <a
                              key={src.url}
                              href={src.url}
                              onClick={(e) => void openTradeLink(e, src.url)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] ${domainBadgeClass(
                                src.domain
                              )}`}
                            >
                              <span className="max-w-[160px] truncate">{src.title}</span>
                              <ExternalLink className="h-2.5 w-2.5 shrink-0" />
                            </a>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
            <div ref={bottomRef} />
          </div>
        </div>

        {/* Composer */}
        <div className="p-3.5 pt-1">
          <div className={buildStageOpen ? "" : "mx-auto max-w-3xl"}>
            <ChatToolbar
              hasBuild={Boolean(loadedBuild)}
              localChanges={loadedBuild?.local_changes?.length ?? 0}
              undoing={undoingLocal}
              onCompareItem={() => setItemModalOpen(true)}
              onUndo={handleUndoLocalChanges}
              onPrefill={prefillInput}
            >
              <CliQuotaAlert
                busy={isStreaming || settingsOpen}
                onOpen={() => {
                  setSettingsAtUsage(true);
                  setSettingsOpen(true);
                }}
              />
            </ChatToolbar>
            <div
              className={`rounded-lg border p-2 transition ${
                isDragOver
                  ? "border-2 border-dashed border-[#dfba78] bg-[#1e1012]"
                  : "border-[#452124] bg-[#0f090a] focus-within:border-[#9a2c2c]"
              }`}
            >
              {isDragOver && (
                <div className="mb-2 rounded border border-[#dfba78]/40 bg-[#23150b] px-2.5 py-1.5 text-center text-xs font-medium text-[#f3dca4]">
                  {t("chat.drop_here")}
                </div>
              )}

              {attachedElements.length > 0 && (
                <div className="mb-2.5 flex flex-wrap gap-2">
                  {attachedElements.map((el, idx) => {
                    const isPastedItem = el.data?.source === "pasted_item";
                    const cardKey = String(el.data?.card_id || `${el.kind}-${el.name}-${idx}`);

                    if (isPastedItem) {
                      const parsed = el.data?.parsed as ParsedPoEItem | undefined;
                      const isParsing = Boolean(el.data?.parsing);
                      const theme = rarityTheme(parsed?.rarity);
                      const statBadge = formatPastedItemStatBadge(parsed);
                      const modPreview = (parsed?.mods || []).slice(0, 6).map(locStat).join("\n");

                      return (
                        <div
                          key={cardKey}
                          title={modPreview || shownSubtitle(el.subtitle)}
                          className={`group relative flex min-w-[190px] max-w-[260px] items-center gap-2.5 rounded-lg border p-2 pr-7 shadow-[0_4px_14px_rgba(0,0,0,0.45)] transition ${theme.border} ${theme.bg}`}
                        >
                          <div
                            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-md border ${theme.badge}`}
                          >
                            {isParsing ? (
                              <Loader2 className="h-4 w-4 animate-spin" />
                            ) : parsed?.dps ? (
                              <Swords className="h-4 w-4" />
                            ) : (
                              <Shield className="h-4 w-4" />
                            )}
                          </div>

                          <div className="min-w-0 flex-1">
                            <div className={`truncate text-xs font-semibold leading-snug ${theme.title}`}>
                              {locName(el.name)}
                            </div>
                            <div className="truncate text-[11px] text-[#9e8c88]">
                              {shownSubtitle(el.subtitle)}
                            </div>
                            {statBadge && (
                              <div className="mt-0.5 flex items-center gap-1.5">
                                <span
                                  className={`inline-block rounded border px-1.5 py-0.5 font-mono text-[10px] leading-none ${theme.badge}`}
                                >
                                  {statBadge}
                                </span>
                                {parsed?.mods && parsed.mods.length > 0 && (
                                  <span className="text-[10px] text-[#7f6d6a]">
                                    {t("chat.mods", { n: parsed.mods.length })}
                                  </span>
                                )}
                              </div>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={() =>
                              setAttachedElements((prev) =>
                                prev.filter((x) => x.data?.card_id !== el.data?.card_id)
                              )
                            }
                            aria-label={t("common.remove", { name: locName(el.name) })}
                            className="absolute right-1.5 top-1.5 rounded-full p-0.5 text-[#9c8985] transition hover:bg-black/40 hover:text-white"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      );
                    }

                    return (
                      <div
                        key={cardKey}
                        className="inline-flex items-center gap-1.5 rounded border border-[#7a5828]/70 bg-[#1a110a] py-1 pl-1.5 pr-2 text-xs text-[#f3dca4]"
                      >
                        {el.icon_url && (
                          <img
                            src={el.icon_url}
                            alt={el.name}
                            className="h-5 w-5 rounded border border-[#3a1c1e] bg-[#080506] object-contain"
                          />
                        )}
                        <span className="max-w-[150px] truncate font-medium">{locName(el.name)}</span>
                        <button
                          type="button"
                          onClick={() =>
                            setAttachedElements((prev) =>
                              prev.filter((x) => !(x.kind === el.kind && x.name === el.name))
                            )
                          }
                          className="text-[#a88e68] hover:text-white"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}

              {attachedImages.length > 0 && (
                <div className="mb-2.5 flex flex-wrap gap-2">
                  {attachedImages.map((dataUrl, idx) => (
                    <div key={idx} className="group relative">
                      <button
                        type="button"
                        onClick={() => setLightboxImage(dataUrl)}
                        className="block overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
                        title={t("chat.img_enlarge")}
                      >
                        <img
                          src={dataUrl}
                          alt={t("chat.img_alt", { n: idx + 1 })}
                          className="h-14 w-14 object-cover"
                        />
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setAttachedImages((prev) => prev.filter((_, i) => i !== idx));
                          setImageNotice(null);
                        }}
                        aria-label={t("chat.img_remove")}
                        className="absolute -right-1.5 -top-1.5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-0.5 text-[#9c8985] transition hover:bg-black/80 hover:text-white"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {imageNotice && (
                <div className="mb-2 flex items-center justify-between rounded border border-[#7a5828]/50 bg-[#20140a] px-2.5 py-1 text-[11px] text-[#e7c587]">
                  <span>{imageNotice}</span>
                  <button
                    type="button"
                    onClick={() => setImageNotice(null)}
                    className="ml-2 text-[#b89760] hover:text-white"
                    aria-label={t("chat.dismiss")}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              )}

              <div className="flex items-end gap-2">
                <input
                  ref={imageInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/gif"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    const selected = Array.from(e.target.files || []);
                    if (selected.length > 0) attachImageFiles(selected);
                    e.target.value = "";
                  }}
                />
                <button
                  type="button"
                  onClick={() => setItemModalOpen(true)}
                  className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929]"
                  title={t("chat.paste_tip")}
                >
                  <ClipboardPaste className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => imageInputRef.current?.click()}
                  disabled={attachedImages.length >= MAX_ATTACHED_IMAGES}
                  className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929] disabled:opacity-40"
                  title={t("chat.img_attach")}
                >
                  <ImagePlus className="h-4 w-4" />
                </button>

                <textarea
                  ref={textareaRef}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKeyDown}
                  onPaste={handleTextareaPaste}
                  rows={1}
                  placeholder={composerPlaceholder}
                  className="min-h-[40px] min-w-0 flex-1 resize-none break-words bg-transparent [scrollbar-color:#4a2225_transparent] [scrollbar-width:thin] px-1.5 py-2.5 text-sm leading-5 text-[#f3e9dc] placeholder:text-[#7f6966] focus:outline-none"
                />

                {isStreaming ? (
                  <button
                    type="button"
                    onClick={handleStop}
                    className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#9e2b2b] bg-[#2c1113] text-[#f5d4d4]"
                    title={t("chat.stop")}
                  >
                    <Square className="h-3.5 w-3.5 fill-current" />
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => sendMessage()}
                    disabled={
                      !input.trim() &&
                      attachedElements.length === 0 &&
                      attachedImages.length === 0
                    }
                    className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] text-white shadow-[0_0_12px_rgba(181,53,53,0.3)] transition hover:brightness-110 disabled:opacity-40"
                    title={t("chat.send")}
                  >
                    <Send className="h-4 w-4" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </aside>

      <ItemPasteModal
        isOpen={itemModalOpen}
        onClose={() => setItemModalOpen(false)}
        onInsert={handleInsertItem}
        buildSessionId={loadedBuild ? activeSessionId : null}
        onEquipped={handleItemEquipped}
        onAskAI={handleAskAboutItem}
        askAIDisabled={isStreaming}
      />

      <SettingsModal
        isOpen={settingsOpen}
        showUsage={settingsAtUsage}
        onClose={() => {
          setSettingsOpen(false);
          setSettingsAtUsage(false);
        }}
      />

      <BuildMemoryModal
        isOpen={memoryModalOpen}
        sessionId={activeSessionId}
        sessionTitle={activeTitle}
        memory={activeMemory}
        onClose={() => setMemoryModalOpen(false)}
        onSave={handleSaveMemory}
      />

      {lightboxImage && (
        <div
          role="dialog"
          aria-modal="true"
          onClick={() => setLightboxImage(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-6 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={() => setLightboxImage(null)}
            aria-label={t("chat.img_close")}
            className="absolute right-5 top-5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-2 text-[#e8dcd5] hover:border-[#dfba78] hover:text-white"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={lightboxImage}
            alt=""
            onClick={(e) => e.stopPropagation()}
            className="max-h-[90vh] max-w-[92vw] rounded-lg border border-[#4a2023] object-contain shadow-2xl"
          />
        </div>
      )}
    </div>
  );
}
